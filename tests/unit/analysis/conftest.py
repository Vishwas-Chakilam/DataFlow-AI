"""Run analysis jobs the way the job runner does, one directory per stage."""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from fixtures.generate import generate
from luna_analysis.rules import RULES
from luna_domain.contracts import Budget, DataContract, FileFormat, Limits, Policy, PredictionContract
from luna_domain.graph import REGISTRY
from luna_domain.jobs import JobContext
from luna_domain.receipts import JobResult
from luna_domain.views import VIEW_MODELS

CLEANING = ("inspect", "standardize", "deduplicate", "missing")


@dataclass
class Stage:
    result: JobResult
    out: Path

    @property
    def table(self) -> pl.DataFrame:
        return pl.read_parquet(self.out / "table.parquet")

    def view(self, kind: str) -> Any:
        output = next(o for o in self.result.outputs if o.kind == kind)
        return VIEW_MODELS[kind].model_validate_json((self.out / output.name).read_text(encoding="utf-8"))


@dataclass
class Runner:
    root: Path
    data: DataContract = field(default_factory=DataContract)
    prediction: PredictionContract | None = None
    policy: Policy = field(default_factory=Policy)
    limits: Limits = field(default_factory=Limits)
    count: int = 0

    def run(self, kind: str, source: Path, file_format: str = "csv", **params) -> Stage:
        self.count += 1
        out = self.root / f"{self.count:02d}-{kind}"
        out.mkdir(parents=True)
        spec = REGISTRY[kind]
        steps: list[float] = []
        ctx = JobContext(
            node_id=kind, inputs={"raw" if kind == "inspect" else "table": [source]},
            params=spec.params_model(**params).model_dump(mode="json"), out_dir=out, data_contract=self.data,
            prediction_contract=self.prediction, policy=self.policy, budget=Budget(), limits=self.limits,
            file_format=FileFormat(file_format), progress=lambda fraction, _code: steps.append(fraction),
        )
        result = importlib.import_module(f"luna_analysis.{kind}").run(ctx)
        self._check(kind, result, out, steps)
        return Stage(result, out)

    def _check(self, kind: str, result: JobResult, out: Path, steps: list[float]) -> None:
        """Promises every stage makes."""
        assert {p.name for p in out.iterdir()} == {o.name for o in result.outputs}, "undeclared or missing files"
        ports = {o.port: o for o in result.outputs if o.port}
        assert set(ports) == set(REGISTRY[kind].outputs)
        ids = [x.rule_id for x in (*result.checks, *result.decisions)]
        assert set(ids) <= set(RULES)
        assert steps == sorted(steps) and steps[-1] == 1.0
        json.loads(result.model_dump_json())

    def chain(self, source: Path, *kinds: str, file_format: str = "csv") -> dict[str, Stage]:
        """Run cleaning stages in order; other kinds read the latest table."""
        stages, table = {}, source
        for kind in kinds:
            stages[kind] = self.run(kind, table, file_format)
            if kind in CLEANING:
                table = stages[kind].out / "table.parquet"
        return stages


@pytest.fixture
def runner(tmp_path: Path) -> Runner:
    return Runner(tmp_path / "stages")


@pytest.fixture
def csv_file(tmp_path: Path) -> Callable[[str | bytes], Path]:
    def write(content: str | bytes, name: str = "input.csv") -> Path:
        path = tmp_path / name
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path
    return write


@pytest.fixture(scope="session")
def fixtures_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("generated")
    generate(out)
    return out


@pytest.fixture(scope="session")
def contracts(fixtures_dir: Path) -> tuple[DataContract, PredictionContract]:
    declared = json.loads((fixtures_dir / "invoices.contract.json").read_text(encoding="utf-8"))
    return DataContract(**declared["data_contract"]), PredictionContract(**declared["prediction_contract"])


ALL = ("inspect", "profile", "standardize", "deduplicate", "missing", "explore", "segment")


@pytest.fixture(scope="session")
def invoices(fixtures_dir, contracts, tmp_path_factory) -> dict[str, Stage]:
    runner = Runner(tmp_path_factory.mktemp("invoices"), data=contracts[0], prediction=contracts[1])
    return runner.chain(fixtures_dir / "invoices.csv", *ALL)


@pytest.fixture(scope="session")
def field_notes(fixtures_dir, tmp_path_factory) -> dict[str, Stage]:
    return Runner(tmp_path_factory.mktemp("field_notes")).chain(fixtures_dir / "field_notes.csv", *ALL)
