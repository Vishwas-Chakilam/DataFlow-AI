import csv
import hashlib
import json
import os
import pickle
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import onnx
import pytest

from fixtures.generate import CANARY
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.views import ParityView
from luna_models.archive import read_zip, write_zip
from luna_models.export import MODEL_FILES

BUNDLE_FILES = {
    "model.pkl", "model.onnx", "feature_spec.json", "predict.py", "score.py", "requirements.txt", "requirements-onnx.txt", "REASONS.md",
    "README.md", "example_input.csv", "expected_output.csv", "manifest.json", "LICENSES/THIRD_PARTY.md",
    *(f"dataflow_model/{m}.py" for m in ("__init__", "answers", "cli", "features", "fields", "forecast", "model", "network", "portable")),
}


def contents(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def score(python: Path, folder: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run([str(python), "score.py", *map(str, args)], cwd=folder, capture_output=True, text=True, encoding="utf-8")


@pytest.fixture(scope="module")
def unpacked(finished, tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("bundle")
    with zipfile.ZipFile(finished.bundle) as archive:
        archive.extractall(folder)
    return folder


def test_parity_covers_held_out_unknown_and_empty_rows(finished):
    parity = ParityView.model_validate_json((finished.folder / "export" / "parity.json").read_text())
    assert parity.passed
    assert {c.name for c in parity.cases} == {"held-out rows", "one field missing per row", "unknown categories", "empty rows", "shipped example"}
    assert all(c.decisions_equal and c.max_abs_difference <= 1e-4 for c in parity.cases)


def test_bundle_is_complete_checksummed_and_private(finished, invoices):
    files = contents(finished.bundle)
    assert set(files) == BUNDLE_FILES
    manifest = json.loads(files["manifest.json"])
    assert {n: hashlib.sha256(b).hexdigest() for n, b in files.items() if n != "manifest.json"} == {n: f["sha256"] for n, f in manifest["files"].items()}
    everything = b"\n".join(files.values()).decode("utf-8", "replace")
    assert CANARY not in everything
    assert "luna" not in everything.lower()  # an internal name
    for document in ("README.md", "REASONS.md", "manifest.json", "score.py", "predict.py"):
        assert "DataFlowAI" in files[document].decode()
    for secret in (str(finished.folder), Path.home().name, "Downloads", "customer_name"):
        assert secret not in everything
    for column in ("event_id", "invoice_id", "customer_id", "contact_email"):
        assert not any(v and v in everything for v in set(invoices.columns[column]))
    names = [c["name"] for c in json.loads(files["feature_spec.json"])["columns"]]
    real = {tuple(r[n] for n in names) for r in invoices.rows}
    example = {tuple(row) for row in list(csv.reader(files["example_input.csv"].decode().splitlines()))[1:]}
    assert not example & real


@pytest.mark.parametrize("recipe", ["linear", "forest"])
def test_a_separate_process_builds_the_same_bundle(synthetic, tmp_path, recipe):
    """Also with another hash seed and thread count, which once changed the last digits of the model."""
    job = synthetic(lambda s, _: ["yes" if v > 0.8 else "no" for v in s], positive_label="yes").train({"candidates": [recipe]}).export()
    code = (
        "import sys; from pathlib import Path; from luna_domain.contracts import *; from luna_domain.jobs import JobContext; from luna_models import export, train\n"
        "table, out, pc = sys.argv[1:4]; out = Path(out); rest = (DataContract(), PredictionContract.model_validate_json(pc), Policy(), Budget(), Limits())\n"
        "train.run(JobContext('train', {'table': [Path(table)]}, {'candidates': [sys.argv[4]]}, out / 'train', *rest))\n"
        "export.run(JobContext('export', {'model': [out / 'train' / 'model.zip']}, {}, out / 'export', *rest))\n"
    )
    packages, other = Path(__file__).parents[3] / "packages", tmp_path / "other"
    subprocess.run([sys.executable, "-c", code, str(job.table), str(other), job.prediction.model_dump_json(), recipe],
                   env=os.environ | {"PYTHONPATH": str(packages), "PYTHONHASHSEED": "99", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}, check=True, capture_output=True)
    assert json.loads(contents(job.bundle)["manifest.json"])["recipe"] == recipe
    versions = [o.domain for o in onnx.load_from_string(contents(job.bundle)["model.onnx"]).opset_import]
    assert versions == sorted(versions)  # the converter's own order depends on the hash seed
    for name in ("train/model.zip", f"export/{job.bundle.name}"):
        assert (other / name).read_bytes() == (job.folder / name).read_bytes()


def test_a_changed_model_fails_parity(finished, tmp_path):
    files = read_zip(finished.model, MODEL_FILES)
    first = json.loads(files["index.json"])["models"][0]
    files = {n: b for n, b in files.items() if n.startswith(f"{first}/")} | {"index.json": json.dumps({"models": [first]}).encode()}
    model = pickle.loads(files[f"{first}/model.pkl"])  # our own fresh file, to damage it
    last = model.pipeline.steps[-1][1]
    if hasattr(last, "coef_"):
        last.coef_ = last.coef_ * 1.05 + 0.01
    else:
        last.estimators_ = last.estimators_[: len(last.estimators_) // 2]
    for label, body in (("changed", pickle.dumps(model)), ("broken", files[f"{first}/model.pkl"][:-40])):
        path = tmp_path / f"{label}.zip"
        path.write_bytes(write_zip(files | {f"{first}/model.pkl": body}))
        with pytest.raises(LunaError) as error:
            finished.export(model=path, node=label)
        assert error.value.code is ErrorCode.PARITY_FAILED
        assert [p.name for p in (finished.folder / label).iterdir()] in ([], ["parity.json"])
    assert not ParityView.model_validate_json((finished.folder / "changed" / "parity.json").read_text()).passed


def test_a_damaged_portable_copy_is_dropped_but_the_python_file_stays(finished, tmp_path):
    files = read_zip(finished.model, MODEL_FILES)
    first = json.loads(files["index.json"])["models"][0]
    path = tmp_path / "model.zip"
    path.write_bytes(write_zip(files | {f"{first}/model.onnx": files[f"{first}/model.onnx"][:-40]}))
    bundles = dict(finished.export(model=path, node="portable").bundles)
    finished.export()
    assert "model.onnx" not in contents(bundles[first])
    assert "model.pkl" in contents(bundles[first])


@pytest.mark.parametrize("name", ["../evil.py", "/abs.py", "model.pkl", "linear/../../evil.pkl", "linear/evil.pkl"])
def test_unexpected_archive_members_are_refused(tmp_path, name):
    path = tmp_path / "model.zip"
    path.write_bytes(write_zip({"index.json": b"{}", name: b"x"}))
    with pytest.raises(LunaError) as error:
        read_zip(path, MODEL_FILES)
    assert error.value.code is ErrorCode.STRUCTURE_INVALID


def test_bundle_checks_itself_in_a_clean_environment(unpacked, clean_python):
    done = score(clean_python, unpacked, "--check")
    # onnxruntime writes a note about the graphics hardware of some machines
    said = [line for line in done.stderr.splitlines() if "[W:onnxruntime" not in line]
    assert (done.returncode, said) == (0, []), done.stderr
    assert "Check passed: 7 rows" in done.stdout
    expected = unpacked / "expected_output.csv"
    original = expected.read_text()
    expected.write_text(original.replace("\n1,0.", "\n1,0.9", 1))
    assert score(clean_python, unpacked, "--check").returncode == 1
    expected.write_text(original)


def test_scoring_new_rows(unpacked, clean_python, invoices, tmp_path):
    source, target = invoices.folder / "invoices_new.csv", tmp_path / "out.csv"
    done = score(clean_python, unpacked, source, "-o", target)
    assert done.returncode == 0, done.stderr
    rows = list(csv.DictReader(target.open(encoding="utf-8")))
    assert list(rows[0]) == ["row", "probability", "prediction", "notes"]
    assert [r["row"] for r in rows] == [str(i) for i in range(1, 13)]
    assert "region: unknown category" in rows[0]["notes"]
    assert "amount: missing" in rows[1]["notes"]
    assert rows[2]["notes"].count("missing") == 8
    assert {r["prediction"] for r in rows} <= {"yes", "no"}
    assert "Antarctica" not in target.read_text(encoding="utf-8")


def test_scorer_explains_bad_input(unpacked, clean_python, tmp_path):
    bad = tmp_path / "bad.csv"
    for text, message in (("region,amount\nNorth,5\n", "missing these columns: industry"), ("", "empty"), ("a,b\n1,2,3\n", "missing these columns")):
        bad.write_text(text)
        done = score(clean_python, unpacked, bad, "-o", tmp_path / "never.csv")
        assert done.returncode == 2
        assert message in done.stderr
        assert "Traceback" not in done.stderr
    assert not (tmp_path / "never.csv").exists()


def test_labels_cannot_run_as_spreadsheet_formulas(synthetic, clean_python, tmp_path):
    job = synthetic(lambda s, _: ["=late" if v > 0.8 else "ok" for v in s], positive_label="=late")
    job.train({"candidates": ["linear"]}).export(context={"score_python": str(clean_python)})
    folder = tmp_path / "bundle"
    with zipfile.ZipFile(job.bundle) as archive:
        archive.extractall(folder)
    (tmp_path / "in.csv").write_text("size,colour,made\n95,red,2024-05-01\n")
    assert score(clean_python, folder, tmp_path / "in.csv", "-o", tmp_path / "out.csv").returncode == 0
    assert next(csv.DictReader((tmp_path / "out.csv").open()))["prediction"] == "'=late"


def test_regression_end_to_end(synthetic, clean_python, tmp_path):
    job = synthetic(lambda s, _: [f"{40_000 + 9_000 * v:,.2f}" for v in s], task="regression")
    job.train().export(context={"score_python": str(clean_python)})
    view = job.report
    assert (view["outcome"], view["metric"], view["metric_direction"]) == ("qualified", "MAE", "lower")
    assert view["holdout_metrics"]["mae"] < 0.8 * view["baseline_holdout_metrics"]["mae"]
    assert view["threshold"] is None
    assert view["residual_quantiles"]["p05"] < 0 < view["residual_quantiles"]["p95"]
    folder = tmp_path / "bundle"
    with zipfile.ZipFile(job.bundle) as archive:
        archive.extractall(folder)
    assert score(clean_python, folder, "--check").returncode == 0
    spec = json.loads((folder / "feature_spec.json").read_text())
    assert spec["tolerance"] == pytest.approx(1e-4 * spec["output"]["scale"])
    predictions = [float(r["predicted_value"]) for r in csv.DictReader((folder / "expected_output.csv").open())]
    assert 10_000 < np.median(predictions) < 90_000


@pytest.mark.slow
@pytest.mark.parametrize("recipe", ["forest", "neural"])
def test_the_readme_works_in_a_clean_environment(synthetic, tmp_path, recipe):
    """Installs exactly what the download asks for, then runs the README's own commands and notebook lines."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build a clean environment")
    job = synthetic(lambda s, _: ["007" if v > 0.8 else "8" for v in s], positive_label="007").train({"candidates": [recipe]}).export()
    folder, home = tmp_path / "download", tmp_path / "venv"
    with zipfile.ZipFile(job.bundle) as archive:
        archive.extractall(folder)
    python = home / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    for command in ([uv, "venv", "-q", "--python", sys.executable, home], [uv, "pip", "install", "-q", "--python", python, "-r", folder / "requirements.txt"]):
        subprocess.run([str(c) for c in command], check=True)
    assert subprocess.run([str(python), "-c", "import torch"], capture_output=True).returncode != 0

    shutil.copy(folder / "example_input.csv", folder / "input.csv")
    check = subprocess.run([str(python), "predict.py", "--check"], cwd=folder, capture_output=True, text=True)
    assert "Check passed" in check.stdout, check.stderr
    subprocess.run([str(python), "predict.py", "input.csv", "-o", "predictions.csv"], cwd=folder, check=True, capture_output=True)
    from_file = [r["prediction"] for r in csv.DictReader((folder / "predictions.csv").open(encoding="utf-8"))]
    assert set(from_file) <= {"007", "8"}

    readme = (folder / "README.md").read_text(encoding="utf-8")
    lines = readme.split("## 3. Use it in a notebook")[1].split("```python\n")[1].split("```")[0].replace("path/to/this/folder", folder.as_posix())
    done = subprocess.run([str(python), "-c", lines + "\nprint(list(model.predict(table)))"], cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(from_file)
