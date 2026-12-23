"""Train job: decide eligibility, compare the chosen models on folds, build the good ones and score one holdout.

Outputs model_report.json always, and model.zip (port "model") when a model may be exported.
"""

from __future__ import annotations

import time  # noqa: F401 - one clock for the whole job; tests replace it here
from typing import Any

import numpy as np

from dataflow_model.features import MISSING, parse_fields
from luna_domain.algorithms import BASELINE
from luna_domain.contracts import TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import TrainParams
from luna_domain.jobs import JobContext
from luna_domain.receipts import Check, Decision, JobResult
from luna_domain.views import ModelResult

from . import evaluate, prepare, words
from .candidates import Order, cross_validate
from .leakage import frequent_categories, select_features
from .prepare import Ineligible, Labeled, Split, Table
from .references import example_rows, reference_cases
from .work import Work, inputs_of

TOO_GOOD = 0.995
WORSE_BY, WORSE_POINTS = 1.3, 0.05  # when a group of records counts as a weak spot
EXAMPLE = "shipped example"


def run(ctx: JobContext) -> JobResult:
    if not ctx.policy.allow_training:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow model training.")
    params = TrainParams.model_validate(ctx.params)
    task = ctx.prediction_contract.task if ctx.prediction_contract else TaskType.BINARY
    if task is TaskType.FORECAST:
        from .forecasting import Forecasting as Kind
    elif task in (TaskType.GROUPS, TaskType.UNUSUAL):
        from .grouping import kind_for

        Kind = kind_for(task)
    else:
        Kind = Supervised
    return Kind(ctx, params).run()


class Supervised(Work):
    """Yes or no, one of several categories, or a number."""

    def __init__(self, ctx: JobContext, params: TrainParams):
        task = ctx.prediction_contract.task if ctx.prediction_contract else TaskType.BINARY
        self.metric_name, self.metric_key, self.higher = evaluate.METRIC[task], evaluate.KEY[task], task is not TaskType.REGRESSION
        super().__init__(ctx, params)
        if task is TaskType.BINARY and self.contract:
            self.view.positive_label = self.contract.positive_label
        elif task is TaskType.REGRESSION:
            self.view.metric_unit = ctx.data_contract.units.get(self.contract.target_column)

    def train(self) -> None:
        ctx, view, contract, params = self.ctx, self.view, self.contract, self.params
        ctx.progress(0.02, "reading_table")
        table = Table(ctx.input("table"))
        clock, group = contract.prediction_time_column, contract.group_column
        table.require([c for c in (contract.target_column, clock, group, *contract.feature_columns) if c])
        data = prepare.load_labels(table, contract, params.seed, ctx.policy)
        self.decisions += data.decisions
        view.unlabeled_rows, view.unresolved_rows = data.unlabeled, data.unresolved
        prepare.require_labels(data, contract, ctx.policy)

        ctx.progress(0.08, "fixing_holdout")
        times = prepare.prediction_times(table.raw(clock, data.rows), ctx.data_contract.date_order.get(clock)) if clock else np.full(len(data.y), np.nan)
        self.groups = prepare.group_keys(table.raw(group, data.rows), data.ids) if group else None
        split = prepare.split_holdout(params.split, data.y, times, self.groups, contract, ctx.policy, params.holdout_fraction, params.seed)
        self._count_rows(table.height, data, split)
        try:
            prepare.require_support(split, params.split, data.y, contract, ctx.policy)
            prepare.make_folds(split, params.split, data.y, times, self.groups, contract, params.folds, params.seed)
        finally:  # an ineligible run still shows how its rows were divided
            self._describe_split(data, split)

        ctx.progress(0.15, "checking_fields")
        chosen = select_features(table, data.rows[split.train], data.y[split.train], ctx.data_contract, contract, ctx.policy, self.task)
        view.features_used, view.features_excluded = chosen.used, chosen.excluded
        self.decisions += chosen.excluded + chosen.notes
        self.warnings += chosen.warnings
        if not chosen.features:
            raise Ineligible("ELIG-006", "None of the declared fields can be used safely.", excluded_fields=len(chosen.excluded))
        self.spec = self.base_spec({"columns": chosen.spec_columns, "features": chosen.features}, {})
        raw = {c["name"]: table.raw(c["name"], data.rows[split.train]) for c in self.spec["columns"]}
        self.inputs, self.y, self.data = inputs_of(raw, self.spec), data.y[split.train], data
        self._learn_categories()

        position = {row: i for i, row in enumerate(split.train)}
        folds = [([position[r] for r in a], [position[r] for r in b]) for a, b in split.folds]
        checked = self.check_all(lambda recipe, seconds: self._check(recipe, folds, seconds))
        order = self.choose()
        if not order:
            view.models = self.leftovers([])
            if not ctx.policy.allow_baseline_export:
                view.outcome_reason += " The records kept for the final test were not opened."
                return
        held_raw = {c["name"]: table.raw(c["name"], data.rows[split.holdout]) for c in self.spec["columns"]}
        self.held_parsed, self.held_y = parse_fields(held_raw, self.spec), data.y[split.holdout]
        self.held, self.held_groups = inputs_of(held_raw, self.spec), self.groups[split.holdout] if self.groups is not None else None
        self.cases = [(EXAMPLE, example_rows(self.spec, parse_fields(raw, self.spec))), *reference_cases(self.spec, held_raw, params.seed)]
        if order:
            if len(order) > 1:
                view.limitations.append("Every model that passed was scored on the same held-out records, after the recommendation was fixed.")
            self._finish(order, checked)
        if view.outcome != "qualified" and ctx.policy.allow_baseline_export:
            self._offer_baseline()

    # --- rows ---------------------------------------------------------------------------

    def _count_rows(self, total: int, data: Labeled, split: Split) -> None:
        """Every input row must be accounted for exactly once."""
        view = self.view
        view.train_rows, view.holdout_rows, view.gap_rows = len(split.train), len(split.holdout), len(split.gap)
        view.unusable_rows = len(split.untimed) + data.not_sampled + data.too_rare
        counted = view.train_rows + view.holdout_rows + view.gap_rows + view.unusable_rows + view.unlabeled_rows + view.unresolved_rows
        if counted != total:
            raise LunaError(ErrorCode.ROW_CONSERVATION_FAILED, f"Training accounted for {counted:,} of {total:,} input rows.")
        self.checks.append(Check(
            rule_id="SPLIT-007", label="Every input row is accounted for", passed=True,
            detail=f"{view.train_rows:,} training, {view.holdout_rows:,} holdout, {view.gap_rows:,} in the gap, "
                   f"{view.unlabeled_rows:,} without an outcome, {view.unresolved_rows:,} not settled, {view.unusable_rows:,} otherwise unusable",
        ))

    def _describe_split(self, data: Labeled, split: Split) -> None:
        view, y = self.view, data.y
        self.decisions += split.decisions
        view.split_description, view.limitations = split.description, list(split.limitations)
        if data.unresolved:
            view.limitations.append(f"{data.unresolved:,} rows with an unsettled outcome were left out. If they differ from settled rows, scores may not apply to them.")
        if data.too_rare:
            view.limitations.append(f"{data.too_rare:,} rows belong to rare categories that the model never answers with.")
        if self.task is TaskType.BINARY and len(split.train) and len(split.holdout):
            view.prevalence_train, view.prevalence_holdout = float(y[split.train].mean()), float(y[split.holdout].mean())
            shift = view.prevalence_holdout - view.prevalence_train
            if abs(shift) >= 0.1:
                view.limitations.append(
                    f"The positive rate is {view.prevalence_train:.0%} in training and {view.prevalence_holdout:.0%} in the holdout. "
                    "The outcome is changing, so check scores again on newer data."
                )
        view.membership_fingerprints = {
            "train": prepare.fingerprint(data.ids[split.train]), "holdout": prepare.fingerprint(data.ids[split.holdout]),
            "left_out": prepare.fingerprint(data.ids[np.concatenate([split.gap, split.untimed])]),
        }
        apart = not np.intersect1d(data.ids[split.train], data.ids[split.holdout]).size
        self.checks.append(Check(rule_id="SPLIT-001", label="Training and holdout rows are separate", passed=apart,
                                 detail=f"{len(split.train):,} training rows, {len(split.holdout):,} holdout rows"))

    def _learn_categories(self) -> None:
        for feature in self.spec["features"]:
            values = self.inputs[feature["input"]]
            if values.dtype == object:
                feature["categories"] = frequent_categories(values[:, 0], self.min_count)
                feature["unknown_categories"] = "match no category"

    # --- models ---------------------------------------------------------------------------

    def _check(self, recipe: str, folds: list, seconds: float) -> dict[str, Any]:
        arguments = (recipe, self.inputs, self.y, folds, self.task, self.params.seed, self.min_count, seconds)
        if recipe == BASELINE:  # it costs almost nothing and is always needed for comparison
            return cross_validate(*arguments)
        return self.call(cross_validate, *arguments, seconds=seconds * 1.2 + 15)  # a little longer than it gives itself

    def _output(self, threshold: float | None) -> dict[str, Any]:
        contract = self.contract
        if self.task is TaskType.BINARY:
            return {"type": "probability", "threshold": threshold,
                    "labels": {"positive": contract.positive_label, "negative": self.data.negative_label or f"not {contract.positive_label}"}}
        if self.task is TaskType.MULTICLASS:
            return {"type": "categories", "labels": self.data.classes}
        return {"type": "value", "unit": self.view.metric_unit}

    def _order(self, recipe: str, threshold: float | None) -> Order:
        return Order(recipe, self.task, self.inputs, self.y, self.params.seed, self.min_count, self.spec | {"output": self._output(threshold)},
                     self.held, self.held_y, [(name, inputs_of(columns, self.spec)) for name, columns in self.cases])

    def _finish(self, order: list[str], checked: dict[str, dict[str, Any]]) -> None:
        view, thresholds = self.view, dict.fromkeys(order)
        if self.task is TaskType.BINARY:
            for recipe in order:
                predictions = checked[recipe]["predictions"]
                scored = ~np.isnan(predictions)
                thresholds[recipe] = evaluate.choose_threshold(self.y[scored], predictions[scored], self.contract)
        built = self.build_all(order, lambda recipe: self._order(recipe, thresholds[recipe]))
        order = self.settle(order, built)
        if not order:
            view.models = self.leftovers([])
            return
        self.ctx.progress(0.94, "scoring_holdout")
        results = [self._judge(recipe, built[recipe], thresholds[recipe]) for recipe in order]
        top = results[0]
        self._report(top, thresholds[top.recipe])
        if top.status != "ready":  # the others must not be picked by how they did on the holdout
            for other in results[1:]:
                other.status, other.why = "not_better", "The recommended model did not hold up on held-out records, so none of this run's models is offered."
        view.models = [*results, *self.leftovers([r.recipe for r in results])]
        for model in results:
            if model.status == "ready":
                self.offer(model, built[model.recipe], self.cases)

    def _baseline_answer(self) -> np.ndarray:
        n = len(self.held_y)
        if self.task is TaskType.MULTICLASS:
            return np.tile(np.bincount(self.y.astype(int), minlength=len(self.data.classes)) / len(self.y), (n, 1))
        return np.full(n, self.y.mean() if self.task is TaskType.BINARY else np.median(self.y))

    def _judge(self, recipe: str, built: dict[str, Any], threshold: float | None) -> ModelResult:
        y, predicted, constant, task, contract = self.held_y, built["held"], self._baseline_answer(), self.task, self.contract
        metrics = evaluate.holdout_metrics(y, predicted, task, threshold, contract)
        base = evaluate.holdout_metrics(y, constant, task, evaluate.cost_threshold(contract), contract)
        interval, least = evaluate.bootstrap(y, predicted, constant, self.held_groups, task, self.params.seed)
        # Small samples often beat the baseline by luck, so the whole 95% interval must, and a ranking must beat shuffled outcomes.
        chance = evaluate.chance_score(y, predicted, self.params.seed) if task is TaskType.BINARY else None
        better = least > 0 and (chance is None or metrics[self.metric_key] > chance)
        if task is TaskType.BINARY:
            headline, comparison = words.yes_no(contract.positive_label, metrics, float(y.mean()))
        elif task is TaskType.MULTICLASS:
            headline, comparison = words.categories(metrics["accuracy"], base["accuracy"], self.data.classes[int(constant[0].argmax())])
        else:
            headline, comparison = words.number(metrics["mae"], base["mae"], self.view.metric_unit)
        effects = {c: v for c, v in built["effects"].items() if v > 0}
        total = sum(effects.values())
        subgroups = self._subgroups(predicted)
        model = self.result(
            recipe, "ready" if better else "not_better", headline, comparison=comparison, seconds=built["seconds"],
            drivers=[{"column": c, "share": v / total} for c, v in sorted(effects.items(), key=lambda e: (-e[1], e[0]))[:10]],
            score=metrics[self.metric_key], baseline_score=base[self.metric_key], interval=interval, metrics=metrics, threshold=threshold, subgroups=subgroups,
            weak_spots=self._weak_spots(predicted, threshold),
        )
        if task is TaskType.BINARY:
            model.confusion = evaluate.confusion(y, predicted >= threshold)
            model.calibration = evaluate.calibration_bins(y, predicted, self.ctx.policy.min_group_size)
        elif task is TaskType.MULTICLASS:
            model.classes = evaluate.class_results(y, predicted, self.data.classes)
            model.weak_spots += [f"Often misses “{c.label}”: it finds {words.often(c.found)}." for c in model.classes if c.n >= 10 and c.found < 0.5][:3]
        else:
            model.residual_quantiles = {f"p{q:02d}": float(v) for q, v in zip((5, 25, 50, 75, 95), np.percentile(y - predicted, (5, 25, 50, 75, 95)), strict=True)}
        first = next(c for c in self.view.candidates if c.status == "selected")
        model.recommended = recipe == first.recipe and better
        if recipe == first.recipe:
            model.why = self.why if better else "It looked good on past records but did not clearly beat guessing on held-out ones."
        elif better:
            model.why = f"It works too. {self.plain(first.recipe)} was preferred before the final check, because it did as well on past records or is simpler."
        else:
            model.why = "It did not clearly beat guessing on held-out records."
        self.decisions.append(Decision(
            rule_id="TRAIN-005", subject=model.technical_name, outcome="qualified" if better else "not qualified",
            reason=f"{model.technical_name} scored {self.metric_name} {model.score:.3g} on the holdout; the baseline scored {model.baseline_score:.3g}.",
            facts={"holdout": round(model.score, 4), "baseline": round(model.baseline_score, 4), "smallest_likely_gain": round(least, 4), "rows": len(y),
                   **({"best_by_chance": round(chance, 4)} if chance is not None else {})},
        ))
        return model

    def _known(self) -> dict[str, list[str]]:
        return {f["column"]: [MISSING, *f["categories"]] for f in self.spec["features"] if f["op"] == "category"}

    def _subgroups(self, predicted: np.ndarray) -> list:
        known = self._known()
        found, self.withheld = evaluate.subgroup_results({c: self.held_parsed[c].values for c in known}, known, self.held_y, predicted, self.task, self.ctx.policy.min_group_size)
        return found

    def _weak_spots(self, predicted: np.ndarray, threshold: float | None) -> list[str]:
        """Groups of held-out records where the model is clearly wrong more often than overall."""
        y, number = self.held_y, self.task is TaskType.REGRESSION
        if number:
            wrong = np.abs(y - predicted)
        else:
            wrong = ((predicted >= threshold) != (y == 1) if self.task is TaskType.BINARY else ~evaluate.right(y, predicted)).astype(float)
        overall, spots = float(wrong.mean()), []
        for column, names in self._known().items():
            values = self.held_parsed[column].values
            for name in names:
                rows = values == name
                if rows.sum() < max(30, self.ctx.policy.min_group_size):
                    continue
                here, noise = float(wrong[rows].mean()), float(wrong[rows].std() / np.sqrt(rows.sum()))
                if here < WORSE_BY * overall or here - 2 * noise < overall or (not number and here - overall < WORSE_POINTS):
                    continue
                group = f"{column} is missing" if name == MISSING else f"{column} is “{name}”"
                spots.append((here / max(overall, 1e-12), f"Less reliable when {group}: " + (
                    f"typically off by {words.amount(here, self.view.metric_unit)}, against {words.amount(overall, self.view.metric_unit)} overall." if number
                    else f"wrong {words.often(here, overall)}, against {words.often(overall, here)} overall.")))
        return [text for _, text in sorted(spots, key=lambda s: -s[0])[:3]]

    def _report(self, top: ModelResult, threshold: float | None) -> None:
        """The recommended model's evidence also fills the run's own report."""
        view, contract, y = self.view, self.contract, self.held_y
        view.holdout_metrics, view.baseline_holdout_metrics, view.holdout_interval = top.metrics, self._base(), top.interval
        view.confusion, view.calibration, view.residual_quantiles, view.subgroups = top.confusion, top.calibration, top.residual_quantiles, top.subgroups
        if self.withheld:
            view.limitations.append(f"Small or rare groups not shown: {self.withheld}.")
        if self.task is TaskType.BINARY:
            view.threshold = threshold
            view.threshold_rule = (f"Lowest cost on validation rows, counting a missed “{contract.positive_label}” as {contract.cost_false_negative:g} "
                                   f"and a false alarm as {contract.cost_false_positive:g}.")
            self.decisions.append(Decision(rule_id="TRAIN-006", subject="run", outcome="threshold set", reason=view.threshold_rule, facts={"threshold": round(threshold, 4)}))
        if len(y) < 200 or (self.task is TaskType.BINARY and min(y.sum(), len(y) - y.sum()) < 50):
            view.limitations.append("The holdout is small, so its score is uncertain.")
        better, name = top.status == "ready", view.metric
        view.outcome = "qualified" if better else "not_qualified"
        view.outcome_reason = (
            f"{top.name} gave clearly better answers than having no model, on {len(y):,} records it had never seen." if better
            else f"On {len(y):,} records it had never seen, the best model was not clearly better than having none, so it is not offered."
        )
        self.checks.append(Check(rule_id="TRAIN-005", label="Clearly beats the baseline on the holdout", passed=better, detail=f"{name} {top.score:.3g} against {top.baseline_score:.3g}"))
        if self.task is TaskType.BINARY and top.score >= TOO_GOOD:
            reason = "The score is almost perfect. Check that every declared field is really known at prediction time."
            self.decisions.append(Decision(rule_id="LEAK-004", subject="run", outcome="check fields", reason=reason, facts={"score": round(top.score, 4)}))
            view.limitations.append(reason)
            self.warnings.append(reason)

    def _base(self) -> dict[str, float]:
        return evaluate.holdout_metrics(self.held_y, self._baseline_answer(), self.task, evaluate.cost_threshold(self.contract), self.contract)

    def _offer_baseline(self) -> None:
        """Describes the constant that ships, not a rejected model."""
        threshold = evaluate.cost_threshold(self.contract) if self.task is TaskType.BINARY else None
        built = self.build_all([BASELINE], lambda recipe: self._order(recipe, threshold)).get(BASELINE)
        if built is None:
            return
        metrics = self._base()
        model = self.result(BASELINE, "ready", "It gives the same answer for every record.", metrics=metrics, threshold=threshold,
                            score=metrics[self.metric_key], baseline_score=metrics[self.metric_key], why="Your organization's policy allows downloading the simple comparison.")
        self.offer(model, built, self.cases)
        self.decisions.append(Decision(rule_id="EXPORT-002", subject="run", outcome="baseline exported",
                                       reason="Policy allows a baseline download. It ignores every field and is labelled as a baseline."))
