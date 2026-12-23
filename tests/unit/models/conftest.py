"""Shared inputs for the model tests: resolved tables like the ones the missing-values stage writes."""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
from datetime import date
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from fixtures.generate import generate
from fixtures.model_jobs import Job, write_table
from luna_domain.contracts import DataContract, PredictionContract
from luna_models import runner, winlibs

winlibs.prepare()


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: takes more than about 20 seconds")


@pytest.fixture(autouse=True, scope="session")
def _one_process():
    """Most tests run every model in this process: faster, and library functions can be replaced. test_models_runner.py isolates them."""
    runner.ISOLATE = False


@pytest.fixture(scope="session")
def invoices(tmp_path_factory) -> SimpleNamespace:
    """The generated invoices after repeats are merged and conflicting records are held back."""
    folder = tmp_path_factory.mktemp("invoices")
    generate(folder)
    with (folder / "invoices.csv").open(newline="", encoding="utf-8") as handle:
        rows = [r for r in csv.DictReader(handle) if not r["event_id"].startswith("EVT-BAD")]
    events: dict[str, list[dict]] = {}
    for row in rows:
        events.setdefault(row["event_id"], []).append(row)
    kept = [min(g, key=lambda r: r["ingested_at"]) for g in events.values() if len({(r["amount"], r["customer_id"]) for r in g}) == 1]
    assert len(kept) == json.loads((folder / "invoices.expected.json").read_text())["resolved_rows"]
    contract = json.loads((folder / "invoices.contract.json").read_text())
    return SimpleNamespace(folder=folder, rows=kept, contract=contract, columns={c: [r[c] for r in kept] for c in kept[0]})


@pytest.fixture(scope="session")
def invoice_job(invoices, tmp_path_factory):
    def build(extra: tuple[str, ...] = (), **replaced) -> Job:
        folder = tmp_path_factory.mktemp("job")
        prediction = dict(invoices.contract["prediction_contract"])
        prediction["feature_columns"] = [*prediction["feature_columns"], *extra]
        table = write_table(folder / "table.parquet", invoices.columns | replaced)
        return Job(folder, table, PredictionContract(**prediction), DataContract(**invoices.contract["data_contract"]))

    return build


@pytest.fixture(scope="session")
def finished(invoice_job) -> Job:
    """One full train and export on the invoices, shared by read-only tests."""
    return invoice_job().train().export()


@pytest.fixture
def synthetic(tmp_path):
    """A small table with a known signal: size and colour drive the outcome."""

    def build(outcome, task: str = "binary", rows: int = 600, seed: int = 5, **contract) -> Job:
        rng = np.random.default_rng(seed)
        size, colour = rng.normal(50, 12, rows), rng.choice(["red", "Blue", "green"], rows)
        signal = (size - 50) / 12 + 1.5 * (colour == "red") + rng.normal(0, 0.5, rows)
        start = date(2024, 1, 1).toordinal()
        columns = {
            "made": [str(date.fromordinal(start + i * 300 // rows)) for i in range(rows)],
            "size": ["" if rng.random() < 0.05 else f"{v:.2f}" for v in size],
            "colour": colour.tolist(),
            "result": outcome(signal, rng),
        }
        prediction = {"task": task, "prediction_unit": "one item", "target_column": "result", "prediction_time_column": "made",
                      "feature_columns": ["size", "colour"], **contract}
        table = write_table(tmp_path / "table.parquet", columns)
        return Job(tmp_path, table, PredictionContract(**prediction), DataContract())

    return build


@pytest.fixture(scope="session")
def clean_python(tmp_path_factory) -> Path:
    """An interpreter with only numpy and onnxruntime, as a customer would have."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build a clean environment")
    home = tmp_path_factory.mktemp("clean") / "venv"
    subprocess.run([uv, "venv", "-q", "--python", sys.executable, str(home)], check=True)
    python = home / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    subprocess.run([uv, "pip", "install", "-q", "--python", str(python), *(f"{p}=={version(p)}" for p in ("numpy", "onnxruntime"))], check=True)
    if sys.platform == "win32":  # stand in for the redistributable the README asks for
        import sklearn

        library = Path(sklearn.__file__).parent / ".libs" / "msvcp140.dll"
        (home / "Lib" / "site-packages" / "cpp_runtime.pth").write_text(f"import ctypes; ctypes.WinDLL({str(library)!r})\n")
    return python
