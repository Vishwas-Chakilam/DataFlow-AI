"""Run train and export on a small table the way the worker does."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import polars as pl

from luna_domain import fields
from luna_domain.contracts import Budget, DataContract, Limits, Policy, PredictionContract
from luna_domain.jobs import JobContext
from luna_models import winlibs

winlibs.prepare()

from luna_models import export, train  # noqa: E402


def write_table(path: Path, columns: dict[str, list[str | None]]) -> Path:
    table: dict[str, list] = {"_luna_row": list(range(1, len(next(iter(columns.values()))) + 1))}
    for name, raw in columns.items():
        table |= {name: raw, f"{name}__raw": raw, f"{name}__status": [fields.null_status(t) or "ok" for t in raw]}
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(table).write_parquet(path)
    return path


@dataclass
class Job:
    """Runs train and export the way the worker does."""

    folder: Path
    table: Path
    prediction: PredictionContract | None
    data: DataContract

    def context(self, node: str, inputs: dict, params: dict, **options) -> JobContext:
        budget = options.pop("budget", None) or Budget()
        policy = options.pop("policy", None) or Policy()
        return JobContext(node, inputs, params, self.folder / node, self.data, self.prediction, policy, budget, Limits(), **options)

    def train(self, params: dict | None = None, **options):
        self.result = train.run(self.context("train", {"table": [self.table]}, params or {}, **options))
        self.report = json.loads((self.folder / "train" / "model_report.json").read_text(encoding="utf-8"))
        return self

    @property
    def model(self) -> Path:
        return self.folder / "train" / "model.zip"

    def export(self, model: Path | None = None, node: str = "export", **options):
        self.exported = export.run(self.context(node, {"model": [model or self.model]}, options.pop("params", {}), **options))
        self.bundles = {b.stem.removeprefix("model-").replace("-", "_"): b for b in (self.folder / node).glob("model-*.zip")}
        recommended = next((m["recipe"] for m in self.report["models"] if m["recommended"]), None)
        self.bundle = self.bundles.get(recommended) or next(iter(self.bundles.values()), None)
        return self

    def rules(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for decision in self.result.decisions:
            found.setdefault(decision.rule_id, []).append(decision.subject)
        return found
