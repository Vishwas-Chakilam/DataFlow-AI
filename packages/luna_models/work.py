"""What every goal shares: time and memory shares, the report, and the files handed to the export job.

model.zip holds one folder per model that may be downloaded: the pickle, the portable ONNX copy when
there is one, its feature spec, the evidence for its documents and reference predictions that the
export job must reproduce in a separate process.
"""

from __future__ import annotations

import json
import platform
import time
from collections.abc import Callable
from importlib.metadata import version
from typing import Any

import numpy as np
from threadpoolctl import threadpool_limits

from dataflow_model.features import SPEC_VERSION, build_inputs, parse_fields
from luna_domain import algorithms, fields
from luna_domain.contracts import PredictionContract, Sensitivity
from luna_domain.graph import TrainParams
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, OutputFile, StageStatus
from luna_domain.views import CandidateResult, ModelResult, ModelView

from . import evaluate, recipes, runner, words
from .archive import write_zip
from .candidates import Order, build
from .prepare import Ineligible

CHECK_SHARE = 0.65  # of the time allowed is for comparing models; the rest builds and scores the good ones
FILES = ("model.pkl", "model.onnx")
LOOKUP = "neighbors"


class Work:
    metric_name, metric_key, higher = "", "", True

    def __init__(self, ctx: JobContext, params: TrainParams):
        self.ctx, self.params = ctx, params
        self.started = time.monotonic()
        self.decisions: list[Decision] = []
        self.warnings: list[str] = []
        self.checks: list[Check] = []
        self.files: dict[str, bytes] = {}
        self.extra_outputs: list[OutputFile] = []
        self.unfit: dict[str, str] = {}  # models ruled out for a reason other than their score
        self.why = ""
        self.min_count = ctx.policy.min_group_size
        self.contract: PredictionContract = ctx.prediction_contract  # type: ignore[assignment]  # run() checks for None
        self.view = ModelView(
            outcome="ineligible", outcome_reason="", seed=params.seed, promotion_margin=params.promotion_margin,
            environment={
                "python": platform.python_version(), "field_rules": fields.FIELD_RULES_VERSION, "feature_rules": SPEC_VERSION,
                "opset": str(recipes.OPSET),
                **{p: version(p) for p in ("scikit-learn", "numpy", "pandas", "polars", "skl2onnx", "onnx", "onnxruntime")},
            },
        )
        if self.contract is None:
            return
        contract = self.contract
        self.task = contract.task
        self.wanted = [r for r in algorithms.algorithms_for(contract.task) if r in params.candidates]
        if "neural" in self.wanted:
            self.view.environment["torch"] = version("torch")
        self.view = self.view.model_copy(update={
            "title": words.default_title(contract), "task": contract.task, "prediction_unit": contract.prediction_unit, "target": contract.target_column,
            "metric": self.metric_name, "metric_direction": "higher" if self.higher else "lower",
        })

    def run(self) -> JobResult:
        try:
            if self.contract is None:
                raise Ineligible("ELIG-001", "No prediction objective was declared, so there is nothing to train.")
            if not self.wanted:
                raise Ineligible("ELIG-008", "None of the chosen models can be used for this goal.")
            with threadpool_limits(1):  # sums split over threads differ in the last digit, and so would the model file
                self.train()
        except Ineligible as stop:
            self.decisions.append(stop.decision)
            self.view.outcome, self.view.outcome_reason = "ineligible", stop.decision.reason
        return self._result()

    def train(self) -> None:
        raise NotImplementedError

    # --- running one model at a time -----------------------------------------------------

    def allowance(self, models_left: int, share: float = CHECK_SHARE) -> float:
        """Seconds the next model may take: its fair share, and half as much again if that is left."""
        left = self.ctx.budget.max_seconds * share - (time.monotonic() - self.started)
        return left if models_left <= 1 else min(left, 1.5 * left / models_left)

    def call(self, work: Callable[..., Any], *arguments: Any, seconds: float) -> Any:
        return runner.call(work, *arguments, seconds=max(seconds, 1), memory_mb=self.ctx.context.get("memory_mb") or self.ctx.budget.max_memory_mb)

    def technical(self, recipe: str) -> str:
        return algorithms.technical_name(recipe, self.task)

    def plain(self, recipe: str) -> str:
        return algorithms.plain_name(recipe, self.task)

    def check_all(self, check: Callable[[str, float], dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Score the baseline and every wanted model on the same folds. A model that fails is reported and set aside."""
        found: dict[str, dict[str, Any]] = {}
        everyone = [algorithms.BASELINE, *self.wanted]
        for i, recipe in enumerate(everyone):
            self.ctx.progress(0.2 + 0.4 * i / len(everyone), f"training_{recipe}")
            if i > self.ctx.budget.max_trials:
                self._record(recipe, "skipped", [], 0, f"The run allows {self.ctx.budget.max_trials} candidate trial(s).")
                continue
            seconds = self.allowance(len(everyone) - i)
            slow = f"It would not finish within the {self.ctx.budget.max_seconds}-second budget."
            if recipe != algorithms.BASELINE and seconds <= 0:
                self._record(recipe, "skipped", [], 0, slow)
                continue
            began = time.monotonic()
            try:
                result = check(recipe, max(seconds, 1) if recipe != algorithms.BASELINE else float("inf"))
            except runner.Stopped as stop:
                self._record(recipe, "failed", [], time.monotonic() - began, str(stop))
                continue
            except (ValueError, ArithmeticError, np.linalg.LinAlgError):  # only the baseline runs in this process
                self._record(recipe, "failed", [], time.monotonic() - began, "This model could not be fitted to the data.")
                continue
            if result["status"] == "skipped":
                self._record(recipe, "skipped", [], result["seconds"], slow)
                continue
            self._record(recipe, "evaluated", result["scores"], result["seconds"], None)
            found[recipe] = result
        return found

    def _record(self, recipe: str, status: str, scores: list[float], seconds: float, note: str | None) -> None:
        name = self.technical(recipe)
        self.view.candidates.append(CandidateResult(
            name=name, recipe=recipe, fold_scores=scores, mean=float(np.mean(scores)) if scores else 0.0,
            std=float(np.std(scores, ddof=1)) if len(scores) > 1 else 0.0, fit_seconds=round(seconds, 3), status=status, note=note,
        ))
        if note:
            self.decisions.append(Decision(rule_id="TRAIN-001" if status == "skipped" else "TRAIN-002", subject=name, outcome=status, reason=note))

    def choose(self) -> list[str]:
        """Models that beat the baseline on the folds, the recommended one first. Decided before the holdout is opened."""
        view, margin = self.view, self.params.promotion_margin
        by_recipe = {c.recipe: c for c in view.candidates if c.status == "evaluated"}
        baseline = by_recipe.pop(algorithms.BASELINE, None)
        if baseline is None:
            raise Ineligible("ELIG-005", "The baseline could not be scored, so no model can be compared with it.")

        def gain(a: float, b: float) -> float:
            return evaluate.gain(a, b, self.higher)

        gains = {r: gain(c.mean, baseline.mean) for r, c in by_recipe.items()}
        good = [r for r in self.wanted if gains.get(r, -1) >= margin and gains[r] > 0 and r not in self.unfit]
        shown = {f"{r}_gain": round(g, 4) for r, g in gains.items()} | {"margin": margin}
        if not good:
            view.outcome = "not_qualified"
            view.outcome_reason = "No model was clearly better than having none when tried on past records." if by_recipe else "No model finished training, so none is offered."
            self.decisions.append(Decision(rule_id="TRAIN-004", subject="run", outcome="not qualified", reason=view.outcome_reason, facts=shown))
            return []
        best = max(good, key=lambda r: gains[r])
        for pick in good:  # simplest first
            fold_gain = [gain(b, p) for b, p in zip(by_recipe[best].fold_scores, by_recipe[pick].fold_scores, strict=True)]
            error = float(np.std(fold_gain, ddof=1) / np.sqrt(len(fold_gain))) if len(fold_gain) > 1 else 0.0
            extra = gain(by_recipe[best].mean, by_recipe[pick].mean)
            if pick == best or extra <= max(margin, error):
                break
        if len(good) == 1:
            reason = f"{self.plain(pick)} is the only model that beat the baseline by the required margin."
        elif pick == best:
            reason = f"{self.plain(pick)} did best on past records, by more than chance explains over any simpler model." if good.index(pick) else f"{self.plain(pick)} did best on past records and is the simplest that works."
        else:
            reason = f"{self.plain(best)} scored slightly higher, but not by more than chance explains, so the simpler {self.plain(pick).lower()} is preferred."
            shown |= {"best_over_chosen": round(extra, 4), "standard_error": round(error, 4)}
        self.why = reason
        self.decisions.append(Decision(rule_id="TRAIN-003", subject=self.technical(pick), outcome="selected", reason=reason, facts=shown))
        next(c for c in view.candidates if c.recipe == pick).status = "selected"
        return [pick, *sorted((r for r in good if r != pick), key=lambda r: -gains[r])]

    def baseline_mean(self) -> float:
        return next((c.mean for c in self.view.candidates if c.recipe == algorithms.BASELINE), 0.0)

    def result(self, recipe: str, status: str, headline: str, **more: Any) -> ModelResult:
        found = next((c for c in self.view.candidates if c.recipe == recipe), None)
        about = algorithms.CATALOG.get(recipe)
        return ModelResult(
            recipe=recipe, name=self.plain(recipe), technical_name=self.technical(recipe), how_it_works=about.how if about else "Returns the same answer for every record.",
            status=status, headline=headline, avoid_when=[*([about.limits] if about else []), *words.ALWAYS],
            fold_mean=found.mean if found and found.fold_scores else None, fold_std=found.std if found and found.fold_scores else None,
            fit_seconds=round((found.fit_seconds if found else 0) + more.pop("seconds", 0), 3), **more,
        )

    def leftovers(self, handled: list[str]) -> list[ModelResult]:
        """Models that failed, were skipped or did not beat the baseline on the folds."""
        rest = []
        for c in self.view.candidates:
            if c.recipe in handled or c.recipe == algorithms.BASELINE:
                continue
            if c.status in ("failed", "skipped"):
                rest.append(self.result(c.recipe, c.status, "It did not finish." if c.status == "failed" else "It was not tried.", note=c.note))
            else:
                rest.append(self.result(c.recipe, "not_better", words.unproven(self.task), why=self.unfit.get(c.recipe) or "It did not beat the simple comparison clearly enough on past records, so it was not built."))
        return rest

    def build_all(self, order: list[str], prepare: Callable[[str], Order], seconds_share: float = 0.97) -> dict[str, dict[str, Any]]:
        """Fit the good models on all training rows. One that fails is reported and never affects the others."""
        built: dict[str, dict[str, Any]] = {}
        for i, recipe in enumerate(order):
            self.ctx.progress(0.62 + 0.3 * i / len(order), f"finishing_{recipe}")
            seconds = self.allowance(len(order) - i, seconds_share)
            try:
                if seconds <= 0:
                    raise runner.Stopped(f"There was no time left in the {self.ctx.budget.max_seconds}-second budget to build it.")
                built[recipe] = self.call(build, prepare(recipe), seconds=seconds)
            except runner.Stopped as stop:
                self.failed_late(recipe, str(stop))
        return built

    def settle(self, order: list[str], built: dict[str, Any]) -> list[str]:
        """Models that could be built. If the recommended one could not, the next best on the folds takes its place."""
        left = [r for r in order if r in built]
        if not left:
            self.view.outcome, self.view.outcome_reason = "not_qualified", "None of the good models could be built, so nothing is offered."
        elif left[0] != order[0]:
            next(c for c in self.view.candidates if c.recipe == left[0]).status = "selected"
            self.why = f"{self.plain(order[0])} did better on past records but could not be built, so {self.plain(left[0]).lower()} takes its place."
            self.decisions.append(Decision(rule_id="TRAIN-003", subject=self.technical(left[0]), outcome="selected", reason=self.why))
        return left

    def failed_late(self, recipe: str, note: str) -> None:
        candidate = next((c for c in self.view.candidates if c.recipe == recipe), None)
        if candidate:
            candidate.status, candidate.note = "failed", note
        self.decisions.append(Decision(rule_id="TRAIN-002", subject=self.technical(recipe), outcome="failed", reason=note))
        self.warnings.append(f"{self.plain(recipe)}: {note}")

    # --- files ------------------------------------------------------------------------------

    def offer(self, model: ModelResult, built: dict[str, Any], cases: list[tuple[str, dict]]) -> None:
        """Hand one finished model to the export job. The first case is the example that ships with it."""
        folder, onnx = model.recipe, "model.onnx" in built["files"]
        model.has_onnx, model.holds_records = onnx, model.recipe == LOOKUP or model.holds_records
        model.file_name = f"model-{folder.replace('_', '-')}.zip"
        if built["onnx_problem"]:
            self.decisions.append(Decision(rule_id="EXPORT-001", subject=model.technical_name, outcome="no portable copy", reason=built["onnx_problem"]))
            model.note = built["onnx_problem"]
        named = [{"name": name, "columns": columns, **answer} for (name, columns), answer in zip(cases, built["answers"], strict=True)]
        run = self.view.model_dump(mode="json", exclude={"models", "history", "candidates"})
        candidates = [c.model_dump(mode="json", exclude={"fit_seconds"}) for c in self.view.candidates]  # timings would make identical models differ
        card = {"run": run | {"candidates": candidates}, "model": model.model_dump(mode="json", exclude={"fit_seconds"}), "used_rows": built["used_rows"]}
        self.files |= {f"{folder}/{name}": body for name, body in built["files"].items()}
        self.files |= {f"{folder}/feature_spec.json": to_json(built["spec"]), f"{folder}/metadata.json": to_json(card),
                       f"{folder}/reference.json": to_json({"cases": named})}

    def base_spec(self, features: dict[str, Any], output: dict[str, Any]) -> dict[str, Any]:
        contract = self.contract
        return {
            "spec_version": SPEC_VERSION, "field_rules": fields.FIELD_RULES_VERSION, "title": self.view.title, "task": contract.task.value,
            "prediction_unit": contract.prediction_unit, "target": contract.target_column,
            "prediction_time_column": contract.prediction_time_column, "horizon_days": contract.horizon_days, **features, "output": output,
        }

    def _result(self) -> JobResult:
        view, out = self.view, self.ctx.out_dir
        out.mkdir(parents=True, exist_ok=True)
        outputs = [OutputFile(name="model_report.json", kind=ArtifactKind.MODEL_REPORT, media_type="application/json", sensitivity=Sensitivity.AGGREGATE), *self.extra_outputs]
        offered = [m for m in view.models if m.status == "ready"]
        if self.files:
            order = [m.recipe for m in view.models if f"{m.recipe}/model.pkl" in self.files] or [algorithms.BASELINE]
            (out / "model.zip").write_bytes(write_zip(self.files | {"index.json": to_json({"models": order})}))
            outputs.append(OutputFile(name="model.zip", kind=ArtifactKind.MODEL, media_type="application/zip",
                                      sensitivity=Sensitivity.RESTRICTED, port="model"))  # holds held-out rows for the parity check
        (out / "model_report.json").write_text(view.model_dump_json(indent=2), encoding="utf-8")
        selected = next((c for c in view.candidates if c.status == "selected"), None)
        baseline = next((c for c in view.candidates if c.recipe == algorithms.BASELINE), None)
        clean = view.outcome == "qualified" and self.files and not self.warnings
        self.ctx.progress(1.0, "done")
        return JobResult(
            status=StageStatus.PASS if clean else StageStatus.WARN, outputs=outputs, checks=self.checks,
            warnings=self.warnings if view.outcome == "qualified" else [view.outcome_reason, *self.warnings], decisions=self.decisions,
            metrics={
                "outcome": view.outcome, "metric": view.metric, "recipe": selected.recipe if selected else None,
                "models_ready": len(offered), "models_tried": len(view.models),
                "cv_score": selected.mean if selected else None, "cv_baseline": baseline.mean if baseline and baseline.fold_scores else None,
                "holdout_score": next(iter(view.holdout_metrics.values()), None),
                "holdout_baseline": next(iter(view.baseline_holdout_metrics.values()), None),
                "train_rows": view.train_rows, "holdout_rows": view.holdout_rows, "unlabeled_rows": view.unlabeled_rows,
                "unresolved_rows": view.unresolved_rows, "gap_rows": view.gap_rows, "unusable_rows": view.unusable_rows,
                "features_used": len(view.features_used), "features_excluded": len(view.features_excluded),
            },
        )


def inputs_of(columns: dict[str, list[str | None]], spec: dict[str, Any]) -> recipes.Inputs:
    return build_inputs(parse_fields(columns, spec), spec)


def to_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()
