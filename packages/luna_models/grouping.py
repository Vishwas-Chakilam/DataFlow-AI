"""Goals without an outcome: records that are alike, and records that stand out.

There is no true answer to compare with, so each method has to pass a test that chance would fail.
Groups must come out the same on other records and be clearer than in shuffled data. Methods for
unusual records must find odd ones that were planted on purpose.
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np
from sklearn.metrics import adjusted_rand_score, silhouette_samples

from dataflow_model.features import MISSING, Field, parse_fields
from luna_domain.algorithms import BASELINE
from luna_domain.contracts import TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import Check, Decision
from luna_domain.views import GroupResult, ModelResult

from . import prepare, recipes, words
from .candidates import Order
from .leakage import frequent_categories, select_features
from .prepare import Ineligible, Table
from .references import example_rows, reference_cases
from .train import EXAMPLE
from .work import Work, inputs_of

MIN_ROWS, MIN_FIELDS = 200, 2
MAX_GROUPS = 8
JUDGE_ROWS = 3_000  # clearness compares every record with every other one
HALVES = 5
MIN_STEADY, MIN_CLEARER = 0.6, 0.05
FLAG_SHARE = 0.02  # about 1 in 50 ordinary records is called unusual
MIN_FOUND = 0.1


def kind_for(task: TaskType) -> type[Work]:
    return Grouping if task is TaskType.GROUPS else Unusual


class _NoOutcome(Work):
    def train(self) -> None:
        ctx, view, contract, params = self.ctx, self.view, self.contract, self.params
        ctx.progress(0.02, "reading_table")
        table = Table(ctx.input("table"))
        table.require(contract.feature_columns)
        if table.height < MIN_ROWS:
            raise Ineligible("ELIG-002", f"There are only {table.height} records; at least {MIN_ROWS} are needed.", rows=table.height, required=MIN_ROWS)
        order = np.random.default_rng(params.seed).permutation(table.height)
        used = order[: prepare.MAX_LABELED_ROWS]
        held = int(len(used) * params.holdout_fraction)
        hold_rows, train_rows = np.sort(used[:held]), np.sort(used[held:])
        view.train_rows, view.holdout_rows, view.unusable_rows = len(train_rows), len(hold_rows), table.height - len(used)
        view.split_description = f"{params.holdout_fraction:.0%} of the records, picked at random, were set aside for one final test."
        self.checks.append(Check(rule_id="SPLIT-007", label="Every input row is accounted for", passed=True,
                                 detail=f"{len(train_rows):,} training, {len(hold_rows):,} holdout, {view.unusable_rows:,} not used because of the size limit"))
        if view.train_rows + view.holdout_rows + view.unusable_rows != table.height:
            raise LunaError(ErrorCode.ROW_CONSERVATION_FAILED, "Training did not account for every input row.")
        ids = table.row_ids()
        view.membership_fingerprints = {"train": prepare.fingerprint(ids[train_rows]), "holdout": prepare.fingerprint(ids[hold_rows])}

        ctx.progress(0.12, "checking_fields")
        chosen = select_features(table, train_rows, None, ctx.data_contract, contract, ctx.policy, self.task)
        view.features_used, view.features_excluded = chosen.used, chosen.excluded
        self.decisions += chosen.excluded + chosen.notes
        self.warnings += chosen.warnings
        features = [f for f in chosen.features if self.wants(f)]
        if len({f["column"] for f in features}) < MIN_FIELDS:
            raise Ineligible("ELIG-006", f"At least {MIN_FIELDS} usable fields are needed to compare records.", usable_fields=len(features))
        self.spec = self.base_spec({"columns": chosen.spec_columns, "features": features}, {})
        raw = {c["name"]: table.raw(c["name"], train_rows) for c in self.spec["columns"]}
        held_raw = {c["name"]: table.raw(c["name"], hold_rows) for c in self.spec["columns"]}
        self.parsed = parse_fields(raw, self.spec)
        for feature in features:
            values = self.parsed[feature["column"]].values
            if feature["op"] == "category":
                feature["categories"], feature["unknown_categories"] = frequent_categories(values, self.min_count), "match no category"
            elif feature["op"] == "number":
                self.settle_number(feature, values)
        self.inputs, self.held = inputs_of(raw, self.spec), inputs_of(held_raw, self.spec)
        self.cases = [(EXAMPLE, example_rows(self.spec, self.parsed)), *reference_cases(self.spec, held_raw, params.seed)]
        checked = self.check_all(self.check)
        order_ = self.choose()
        if order_:
            built = self.build_all(order_, lambda recipe: self.order(recipe, checked[recipe]))
            order_ = self.settle(order_, built)
        if not order_:
            view.models = self.leftovers([])
            return
        ctx.progress(0.94, "scoring_holdout")
        results = [self.judge(recipe, built[recipe], checked[recipe]) for recipe in order_]
        first = results[0]
        better = first.status == "ready"
        first.recommended, first.why = better, self.why if better else "It looked good at first but did not pass the test on records set aside."
        for other in results[1:]:
            if not better:
                other.status = "not_better"
                other.why = "The recommended model did not hold up on records set aside, so none of this run's models is offered."
            else:
                other.why = f"It works too. {first.name} was preferred before the final test." if other.status == "ready" else "It did not pass the test on records set aside."
        view.models = [*results, *self.leftovers(order_)]
        view.outcome = "qualified" if better else "not_qualified"
        view.outcome_reason = first.headline
        view.holdout_metrics = first.metrics
        view.baseline_holdout_metrics = {self.metric_key: first.baseline_score}
        self.checks.append(Check(rule_id="TRAIN-005", label="Clearly beats chance on records set aside", passed=better, detail=f"{self.metric_name} {first.score:.3g} against {first.baseline_score:.3g}"))
        for model in results:
            if model.status == "ready":
                self.offer(model, built[model.recipe], self.cases)

    def wants(self, feature: dict[str, Any]) -> bool:
        return True

    def settle_number(self, feature: dict[str, Any], values: np.ndarray) -> None:
        pass

    def make_order(self, recipe: str, output: dict[str, Any], count: int = 0, everyone: bool = False) -> Order:
        held = {n: np.concatenate([self.inputs[n], self.held[n]]) for n in self.held} if everyone else self.held
        return Order(recipe, self.task, self.inputs, None, self.params.seed, self.min_count, self.spec | {"output": output}, held,
                     cases=[(name, inputs_of(columns, self.spec)) for name, columns in self.cases], count=count)


def shuffled(inputs: recipes.Inputs, seed: int) -> recipes.Inputs:
    """The same columns with every link between them broken."""
    rng = np.random.default_rng(seed)
    return {n: v[rng.permutation(len(v))] for n, v in inputs.items()}


# --- groups --------------------------------------------------------------------------------


def clearness(fitted: recipes.Fitted, inputs: recipes.Inputs, seed: int) -> np.ndarray:
    """Per record, from -1 to 1: how much closer it is to its own group than to the next one."""
    rows = len(next(iter(inputs.values())))
    pick = np.sort(np.random.default_rng(seed).permutation(rows)[:JUDGE_ROWS])
    part = recipes.take(inputs, pick)
    labels = fitted.raw(part)
    if len(np.unique(labels)) < 2:
        return np.zeros(len(pick))
    return silhouette_samples(fitted.pipeline.steps[0][1].transform(recipes.to_frame(part)), labels)


def check_groups(recipe: str, inputs: recipes.Inputs, seed: int, min_count: int, smallest: int, seconds: float) -> dict[str, Any]:
    """Pick the number of groups, then learn them again from half of the records several times."""
    began = time.monotonic()
    if recipe == BASELINE:
        recipe, inputs = "kmeans", shuffled(inputs, seed)
    best: tuple[float, int, recipes.Fitted] | None = None
    for count in range(2, MAX_GROUPS + 1):
        spent = time.monotonic() - began
        if spent + spent / max(count - 2, 1) > seconds:
            if best is None:
                return {"status": "skipped", "seconds": spent}
            break
        fitted = recipes.fit_groups(recipe, inputs, count, seed, min_count)
        if np.bincount(fitted.raw(inputs), minlength=count).min() < smallest:
            continue
        score = float(clearness(fitted, inputs, seed).mean())
        if best is None or score > best[0] + 0.01:  # more groups only when they are clearer
            best = (score, count, fitted)
    if best is None:
        return {"status": "evaluated", "scores": [0.0] * HALVES, "steadiness": 0.0, "count": 0, "seconds": time.monotonic() - began}
    _, count, whole = best
    rows, scores, steady = len(next(iter(inputs.values()))), [], []
    judged = recipes.take(inputs, np.sort(np.random.default_rng(seed).permutation(rows)[:20_000]))
    reference = whole.raw(judged)
    for turn in range(HALVES):
        order = np.random.default_rng(seed + turn + 1).permutation(rows)
        again = recipes.fit_groups(recipe, recipes.take(inputs, np.sort(order[: rows // 2])), count, seed + turn + 1, min_count)
        scores.append(float(clearness(again, recipes.take(inputs, np.sort(order[rows // 2 :])), seed).mean()))
        steady.append(adjusted_rand_score(reference, again.raw(judged)))
    return {"status": "evaluated", "scores": scores, "steadiness": float(np.mean(steady)), "count": count, "seconds": time.monotonic() - began}


class Grouping(_NoOutcome):
    metric_name, metric_key, higher = "separation", "separation", True

    def wants(self, feature: dict[str, Any]) -> bool:
        return feature["op"] in ("number", "category")

    def settle_number(self, feature: dict[str, Any], values: np.ndarray) -> None:
        low, high = np.nanpercentile(values, [1, 99])  # one extreme value must not form its own group
        feature["limits"] = [float(low), float(high)]

    def check(self, recipe: str, seconds: float) -> dict[str, Any]:
        smallest = max(self.min_count, int(0.02 * self.view.train_rows))
        arguments = (recipe, self.inputs, self.params.seed, self.min_count, smallest)
        if recipe == BASELINE:
            return check_groups(*arguments, float("inf"))
        found = self.call(check_groups, *arguments, seconds, seconds=seconds * 1.2 + 15)
        if found["status"] == "evaluated" and found["steadiness"] < MIN_STEADY:
            self.unfit[recipe] = "The groups changed too much when they were learned from other records."
            self.decisions.append(Decision(rule_id="GROUP-001", subject=self.technical(recipe), outcome="not steady", reason=self.unfit[recipe], facts={"steadiness": round(found["steadiness"], 3)}))
        elif found["status"] == "evaluated":
            clearer = float(np.mean(found["scores"])) - self.baseline_mean()
            if clearer < MIN_CLEARER:
                self.unfit[recipe] = "The groups are hardly clearer than in shuffled data."
        return found

    def order(self, recipe: str, checked: dict[str, Any]) -> Order:
        labels = [f"Group {i + 1}" for i in range(checked["count"])]
        return self.make_order(recipe, {"type": "group", "labels": labels}, checked["count"], everyone=True)

    def judge(self, recipe: str, built: dict[str, Any], checked: dict[str, Any]) -> ModelResult:
        """The records set aside are placed in the groups and judged there."""
        numbers, train = np.asarray(built["held"]).reshape(-1).astype(int), self.view.train_rows
        seed = self.params.seed
        again = recipes.fit_groups(recipe, self.inputs, checked["count"], seed, self.min_count)
        each = clearness(again, self.held, seed)
        chance = float(clearness(recipes.fit_groups("kmeans", shuffled(self.inputs, seed), checked["count"], seed, self.min_count), shuffled(self.held, seed), seed).mean())
        score, draws = float(each.mean()), np.random.default_rng(seed)
        interval = [float(v) for v in np.percentile([each[draws.integers(0, len(each), len(each))].mean() for _ in range(500)], [2.5, 97.5])]
        better = interval[0] - chance >= MIN_CLEARER
        self.decisions.append(Decision(rule_id="GROUP-002", subject=self.technical(recipe), outcome="clear groups" if better else "not clear", facts={
            "separation": round(score, 3), "shuffled_data": round(chance, 3), "steadiness": round(checked["steadiness"], 3), "groups": checked["count"]},
            reason="Records set aside fall into the same groups, more clearly than in shuffled data." if better else "Records set aside do not fall into clear groups."))
        sizes = np.bincount(numbers, minlength=checked["count"])
        return self.result(
            recipe, "ready" if better else "not_better",
            f"Found {checked['count']} groups. Learning them again from other records gives {round(checked['steadiness'] * 100)}% agreement.",
            comparison="In shuffled data, where no real groups exist, the split is less clear.", seconds=built["seconds"],
            score=score, baseline_score=chance, interval=interval, metrics={"separation": score, "steadiness": checked["steadiness"]},
            weak_spots=[f"{(each < 0).mean():.0%} of the records sit between two groups, so their group is uncertain."] if (each < 0).mean() >= 0.05 else [],
            groups=[GroupResult(label=f"Group {g + 1}", size=int(n), share=float(n / len(numbers)), highlights=self._highlights(numbers[:train] == g)) for g, n in enumerate(sizes)],
        )

    def _highlights(self, member: np.ndarray) -> list[str]:
        """Up to three fields where this group differs most from all records."""
        notes: list[tuple[float, str]] = []
        for feature in self.spec["features"]:
            column, item = feature["column"], self.parsed[feature["column"]]
            if member.sum() < self.min_count:
                continue
            if feature["op"] == "number":
                spread = float(np.nanpercentile(item.values, 75) - np.nanpercentile(item.values, 25)) or float(np.nanstd(item.values)) or 1.0
                here, overall = float(np.nanmedian(item.values[member])) if np.isfinite(item.values[member]).any() else np.nan, float(np.nanmedian(item.values))
                distance = abs(here - overall) / spread
                if np.isfinite(distance) and distance >= 0.3:
                    unit = self.ctx.data_contract.units.get(column)
                    notes.append((distance, f"{column} is {'higher' if here > overall else 'lower'}: typically {words.amount(here, unit)}, against {words.amount(overall, unit)} overall"))
            else:
                notes += self._common(column, item, feature["categories"], member)
        return [text for _, text in sorted(notes, key=lambda n: -n[0])[:3]] or ["Close to the overall average"]

    def _common(self, column: str, item: Field, names: list[str], member: np.ndarray) -> list[tuple[float, str]]:
        shares = [(float((item.values[member] == n).mean()), float((item.values == n).mean()), n) for n in names if n != MISSING]
        if not shares:
            return []
        here, overall, name = max(shares, key=lambda s: s[0] - s[1])
        return [(2 * (here - overall), f"{column} is “{name}” for {here:.0%}, against {overall:.0%} overall")] if here - overall >= 0.15 else []


# --- unusual records -------------------------------------------------------------------------


def plant(inputs: recipes.Inputs, learned: recipes.Inputs, seed: int) -> tuple[recipes.Inputs, np.ndarray]:
    """Odd records made on purpose: half with values mixed from different records, half with one or two extreme numbers."""
    rng = np.random.default_rng(seed)
    rows = len(next(iter(inputs.values())))
    numbers = [n for n, v in inputs.items() if v.dtype != object and np.nanstd(learned[n]) > 0 and len(np.unique(learned[n][~np.isnan(learned[n])])) > 2]
    extreme = np.arange(rows) % 2 == 1 if numbers else np.zeros(rows, dtype=bool)
    mixed = shuffled(inputs, seed)
    odd = {n: np.where(extreme[:, None], v, mixed[n]) for n, v in inputs.items()}
    for row in np.flatnonzero(extreme):
        for name in rng.choice(numbers, size=min(len(numbers), int(rng.integers(1, 3))), replace=False):
            low, high = np.nanmin(learned[name]), np.nanmax(learned[name])
            odd[name][row, 0] = (high + (high - low) * rng.uniform(0.5, 2)) if rng.random() < 0.5 else (low - (high - low) * rng.uniform(0.5, 2))
    return odd, extreme


def check_unusual(recipe: str, inputs: recipes.Inputs, folds: list, seed: int, min_count: int, seconds: float) -> dict[str, Any]:
    began, scores, cuts = time.monotonic(), [], []
    for i, (learn, check) in enumerate(folds):
        spent = time.monotonic() - began
        if spent + (spent / i if i else 0) * (len(folds) - i) > seconds:
            return {"status": "skipped", "seconds": spent}
        learned, normal = recipes.take(inputs, learn), recipes.take(inputs, check)
        fitted = recipes.fit_unusual(recipe, learned, seed, min_count)
        odd, _ = plant(normal, learned, seed + i)
        cut = float(np.quantile(_strangeness(fitted.raw(normal), recipe), 1 - FLAG_SHARE))
        scores.append(float((_strangeness(fitted.raw(odd), recipe) > cut).mean()))
        cuts.append(cut)
    return {"status": "evaluated", "scores": scores, "threshold": float(np.median(cuts)), "seconds": time.monotonic() - began}


def _strangeness(raw: np.ndarray, recipe: str) -> np.ndarray:
    return raw.reshape(-1).astype(np.float64) * _sign(recipe)


def _sign(recipe: str) -> int:
    return 1 if recipe == "neural" else -1


class Unusual(_NoOutcome):
    metric_name, metric_key, higher = "planted odd records found", "found", True

    def check(self, recipe: str, seconds: float) -> dict[str, Any]:
        if recipe == BASELINE:
            return {"status": "evaluated", "scores": [FLAG_SHARE] * self.params.folds, "seconds": 0.0}
        part = np.random.default_rng(self.params.seed).permutation(self.view.train_rows) % self.params.folds
        folds = [(np.flatnonzero(part != i), np.flatnonzero(part == i)) for i in range(self.params.folds)]
        found = self.call(check_unusual, recipe, self.inputs, folds, self.params.seed, self.min_count, seconds, seconds=seconds * 1.2 + 15)
        if found["status"] == "evaluated" and np.mean(found["scores"]) < MIN_FOUND:
            self.unfit[recipe] = "It found too few of the odd records that were planted."
        return found

    def order(self, recipe: str, checked: dict[str, Any]) -> Order:
        order = self.make_order(recipe, {"type": "unusual", "threshold": checked["threshold"], "sign": _sign(recipe)})
        odd, self.extreme = plant(self.held, self.inputs, self.params.seed + 99)
        order.held = {n: np.concatenate([v, odd[n]]) for n, v in self.held.items()}
        return order

    def judge(self, recipe: str, built: dict[str, Any], checked: dict[str, Any]) -> ModelResult:
        flagged = _strangeness(built["held"], recipe) >= checked["threshold"]
        rows = self.view.holdout_rows
        alarms, hits = flagged[:rows], flagged[rows:]
        metrics = {"found": float(hits.mean()), "flagged": float(alarms.mean()), "mixed_found": float(hits[~self.extreme].mean())}
        if self.extreme.any():
            metrics["extreme_found"] = float(hits[self.extreme].mean())
        noise = float(np.sqrt(hits.var() / rows + alarms.var() / rows))
        better = metrics["found"] - metrics["flagged"] - 2 * noise >= MIN_FOUND
        weak = []
        if metrics["mixed_found"] < 0.3:
            weak.append(f"It rarely notices an odd combination of ordinary values: it finds {words.often(metrics['mixed_found'])}.")
        if metrics.get("extreme_found", 1) < 0.5:
            weak.append(f"It often misses extreme values: it finds {words.often(metrics['extreme_found'])}.")
        self.decisions.append(Decision(rule_id="UNUSUAL-001", subject=self.technical(recipe), outcome="useful" if better else "not useful", facts={k: round(v, 3) for k, v in metrics.items()},
                                       reason=f"It found {metrics['found']:.0%} of the planted odd records and flagged {metrics['flagged']:.1%} of ordinary ones."))
        return self.result(
            recipe, "ready" if better else "not_better",
            f"We planted odd records on purpose: it finds them {words.often(metrics['found'], metrics['flagged'])}, and also flags {metrics['flagged']:.1%} of ordinary records.",
            comparison=f"Picking the same number of records at random would find them {words.often(metrics['flagged'], metrics['found'])}.", seconds=built["seconds"],
            score=metrics["found"], baseline_score=metrics["flagged"], interval=[max(metrics["found"] - 2 * noise, 0), min(metrics["found"] + 2 * noise, 1)],
            metrics=metrics, threshold=checked["threshold"], weak_spots=[*weak, "Unusual does not mean wrong. A person should look at what it flags."],
        )


