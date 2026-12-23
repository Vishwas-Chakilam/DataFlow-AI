"""Forecast a total, average or count per day, week or month. Always tested on periods later than the ones it learned from."""

from __future__ import annotations

import pickle  # noqa: S403 - written here, never read here
import time
from typing import Any

import numpy as np
from scipy.optimize import minimize
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import Ridge

from dataflow_model.features import SPEC_VERSION
from dataflow_model.forecast import (
    CHANNELS,
    SEASON,
    WINDOW,
    Series,
    ahead_of,
    following,
    look_ahead,
    phase,
    read_series,
    smooth,
    window_inputs,
)
from dataflow_model.model import ForecastModel
from luna_domain import fields
from luna_domain.algorithms import BASELINE
from luna_domain.contracts import Sensitivity
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import ArtifactKind, Check, Decision, OutputFile
from luna_domain.views import ForecastPoint, ModelResult

from . import recipes, runner, words
from .candidates import PICKLE_PROTOCOL, plain
from .prepare import Ineligible, Table
from .train import EXAMPLE
from .work import Work, to_json

MIN_PERIODS = 24
MIN_LEARN = 12  # windows a learned model needs at the very least
RANGE = (10, 90)  # the likely range covers about 8 of 10 periods
HISTORY_SHOWN = 400


def _positions(count: int, spec: dict[str, Any]) -> np.ndarray:
    return np.arange(spec["window"], count)


def fit_forecaster(spec: dict[str, Any], values: np.ndarray, starts: np.ndarray, seed: int) -> tuple[dict[str, Any], Any]:
    """The finished spec and, for learned methods, the model that predicts one period from the ones before it."""
    method, scale = spec["method"], float(values.std()) or 1.0
    spec = spec | {"scale": scale}
    if method == "repeat":
        return spec, None
    if method == "smoothing":
        return spec | {"smoothing": _fit_smoothing(values / scale, spec["season"])}, None
    at = _positions(len(values), spec)
    if len(at) < MIN_LEARN:
        raise ValueError("too short")
    inputs, level = window_inputs(values, phase(starts, spec["period"]), at, spec)
    target = (values[at] - level) / scale
    if method == "neural":
        from .networks import train_recurrent

        return spec, train_recurrent(inputs, target, spec["window"], CHANNELS, seed)
    model = {
        "linear": lambda: Ridge(alpha=3.0),
        "forest": lambda: RandomForestRegressor(n_estimators=200, min_samples_leaf=3, max_features=0.5, random_state=seed, n_jobs=2),
        "boosting": lambda: HistGradientBoostingRegressor(max_iter=100, learning_rate=0.06, max_leaf_nodes=8, min_samples_leaf=max(3, min(20, len(at) // 10)),
                                                          l2_regularization=1.0, early_stopping=False, random_state=seed),
    }[method]().fit(inputs, target)
    if hasattr(model, "n_jobs"):
        model.n_jobs = 1
    return spec, model


def _fit_smoothing(values: np.ndarray, season: int) -> dict[str, float]:
    names = ("level", "trend", "season", "damping")
    skip = season if len(values) >= 2 * season else 1

    def loss(p: np.ndarray) -> float:
        fits, _ = smooth(values, season, dict(zip(names, p, strict=True)), 0)
        return float(np.mean((values - fits)[skip:] ** 2))

    tries = [minimize(loss, start, method="L-BFGS-B", bounds=[(0.01, 0.99), (0.0, 0.5), (0.0, 0.9), (0.8, 0.98)]) for start in ((0.3, 0.05, 0.1, 0.95), (0.7, 0.01, 0.3, 0.9))]
    return {n: float(v) for n, v in zip(names, min(tries, key=lambda t: t.fun).x, strict=True)}


def _step(model: Any) -> Any:
    return None if model is None else model.predict


def check_forecast(spec: dict[str, Any], values: np.ndarray, starts: np.ndarray, origins: list[int], ahead: int, seed: int, seconds: float) -> dict[str, Any]:
    """At each origin, learn from everything before it and forecast what came next."""
    began, scores, errors = time.monotonic(), [], []
    for i, origin in enumerate(origins):
        spent = time.monotonic() - began
        if spent + (spent / i if i else 0) * (len(origins) - i) > seconds:
            return {"status": "skipped", "seconds": spent}
        done, model = fit_forecaster(spec, values[:origin], starts[:origin], seed)
        error = values[origin : origin + ahead] - look_ahead(done, values[:origin], starts[:origin], ahead, _step(model))
        scores.append(float(np.abs(error).mean()))
        errors.append(error)
    return {"status": "evaluated", "scores": scores, "errors": np.concatenate(errors), "seconds": time.monotonic() - began}


def build_forecast(spec: dict[str, Any], values: np.ndarray, starts: np.ndarray, held: int, seed: int, cases: list[tuple[str, dict | None]]) -> dict[str, Any]:
    """Forecast the held-out periods from the ones before them, then learn again from everything for the download."""
    began, cut = time.monotonic(), len(values) - held
    tested, model = fit_forecaster(spec, values[:cut], starts[:cut], seed)
    backtest = look_ahead(tested, values[:cut], starts[:cut], held, _step(model))
    final, model = fit_forecaster(spec, values, starts, seed)
    onnx, problem = None, None
    if model is not None:
        width = spec["window"] * CHANNELS + 3
        try:
            onnx, final["onnx_output"] = recipes.convert_window(model, width)
            sample, _ = window_inputs(values, phase(starts, spec["period"]), _positions(len(values), spec)[-200:], final)
            got = recipes.session(onnx).run([final["onnx_output"]], {"x": sample})[0].reshape(-1)
            if float(np.abs(got - np.asarray(model.predict(sample)).reshape(-1)).max()) > 1e-4:
                onnx, problem = None, "The portable copy did not give the same answers, so only the Python file is offered."
        except Exception:  # converters raise many types, and their messages may quote data
            onnx, problem = None, "This model could not be turned into the portable format, so only the Python file is offered."
    final, answers = plain(final), []
    for _, columns in cases:
        found = ahead_of(final, columns, None, _step(model))
        answers.append({"numbers": [r["forecast"] for r in found], "labels": [r["period_start"] for r in found]})
    return {
        "backtest": backtest, "ahead": ahead_of(final, None, None, _step(model)), "spec": final, "onnx_problem": problem, "used_rows": len(values), "answers": answers,
        "files": {"model.pkl": pickle.dumps(ForecastModel(final, model), PICKLE_PROTOCOL)} | ({"model.onnx": onnx} if onnx else {}),
        "seconds": time.monotonic() - began,
    }


class Forecasting(Work):
    metric_name, metric_key, higher = "MAE", "mae", False

    def train(self) -> None:
        ctx, view, contract, params = self.ctx, self.view, self.contract, self.params
        ctx.progress(0.02, "reading_table")
        table = Table(ctx.input("table"))
        clock, target = contract.prediction_time_column, contract.target_column
        table.require([c for c in (clock, target) if c])
        view.period, view.aggregate = contract.period, contract.aggregate
        view.metric_unit = ctx.data_contract.units.get(target) if target else None
        order = ctx.data_contract.date_order.get(clock)
        try:
            series = read_series(table.raw(clock), table.raw(target) if target and contract.aggregate != "count" else None, contract.period, contract.aggregate, order)
        except ValueError as problem:  # our own message, without data
            raise Ineligible("ELIG-002", str(problem)) from None
        self._count(series, table.height)
        count, ahead = len(series.values), contract.periods_ahead
        name = contract.period
        if count < MIN_PERIODS:
            raise Ineligible("ELIG-002", f"The records cover only {count} {name}s; at least {MIN_PERIODS} are needed.", periods=count, required=MIN_PERIODS)
        if series.values.std() == 0:
            raise Ineligible("ELIG-003", f"Every {name} has the same value, so there is nothing to learn.")
        values, starts = series.values, series.starts
        held = min(ahead, max(count // 5, 1))
        if held < ahead:
            view.limitations.append(f"The history is short, so forecasts were tested {held} {name}s ahead, not the full {ahead}.")
        season, window = SEASON[name], WINDOW[name]
        folds, step = params.folds, held
        while folds > 3 and count - held - folds * step < max(window + MIN_LEARN, count // 3):
            folds -= 1
        if count - held - folds * step < window + MIN_LEARN:
            step = max((count - held - window - MIN_LEARN) // folds, 1)
        origins = [count - held - i * step for i in range(folds, 0, -1)]
        origins = [o - max(held - step, 0) for o in origins]  # a tested stretch never touches the final test
        if origins[0] < window + 2:
            raise Ineligible("ELIG-005", f"The history is too short to test a forecast {ahead} {name}s ahead. Choose fewer {name}s ahead or a shorter period.", periods=count)
        if origins[0] < 2 * season:
            season = 1
            view.limitations.append(f"The history is too short to learn a yearly pattern from {name}s." if name != "day" else "The history is too short to learn a weekly pattern.")
        view.train_rows, view.holdout_rows = count - held, held
        view.split_description = f"{count} {name}s, tested in time order: {folds} past stretches of {held} {name}s, then the newest {held} {name}s once."
        self.decisions.append(Decision(rule_id="SERIES-002", subject="run", outcome="tested in time order", reason=view.split_description, facts={"periods": count, "season": season}))
        view.limitations += [
            "It uses past values only. It cannot know about promotions, price changes or other events ahead.",
            f"The offered model learned from all {name}s, including the ones used for testing, so that it starts from the newest one.",
        ]
        self.decisions.append(Decision(rule_id="SERIES-003", subject="run", outcome="learned again from all periods", reason=view.limitations[-1]))
        never_negative = bool((values >= 0).all())
        thin = int(((series.records > 0) & (series.records < self.min_count)).sum())
        base = {
            "spec_version": SPEC_VERSION, "field_rules": fields.FIELD_RULES_VERSION, "title": view.title, "task": "forecast", "prediction_unit": f"one {name}",
            "target": target, "date_column": clock, "date_order": order, "period": name, "aggregate": contract.aggregate, "periods_ahead": ahead, "window": window,
            "season": season, "never_negative": never_negative, "unit": view.metric_unit, "scale": 1.0, "range": [0.0, 0.0],
            "columns": [{"name": clock, "kind": "date", "date_order": order}, *([{"name": target, "kind": "number", "unit": view.metric_unit}] if contract.aggregate != "count" and target else [])],
            "history": {"starts": [str(s) for s in starts], "values": [float(v) for v in values]},
        }
        if contract.aggregate == "count":
            base["target"] = None
        view.features_used = [c["name"] for c in base["columns"]]

        def spec(recipe: str) -> dict[str, Any]:
            return base | {"method": "repeat" if recipe == BASELINE else recipe}

        def check(recipe: str, seconds: float) -> dict[str, Any]:
            arguments = (spec(recipe), values, starts, origins, held, params.seed, seconds)
            return check_forecast(*arguments) if recipe == BASELINE else self.call(check_forecast, *arguments, seconds=seconds * 1.2 + 15)

        checked = self.check_all(check)
        order_ = self.choose()
        self._publish_history(series, thin)
        cases: list[tuple[str, dict | None]] = [(EXAMPLE, self._example(base, values)), ("history it learned from", None)]
        built: dict[str, dict[str, Any]] = {}
        for i, recipe in enumerate(order_):
            ctx.progress(0.62 + 0.3 * i / len(order_), f"finishing_{recipe}")
            low, high = np.percentile(checked[recipe]["errors"], RANGE)
            ready = spec(recipe) | {"range": [float(min(low, 0)), float(max(high, 0))]}
            seconds = self.allowance(len(order_) - i, 0.97)
            try:
                built[recipe] = self.call(build_forecast, ready, values, starts, held, params.seed, cases, seconds=seconds)
            except runner.Stopped as stop:
                self.failed_late(recipe, str(stop))
        order_ = self.settle(order_, built) if order_ else []
        if not order_:
            view.models = self.leftovers([])
            return
        ctx.progress(0.94, "scoring_holdout")
        actual, before = values[-held:], spec(BASELINE)
        repeated = look_ahead(before, values[:-held], starts[:-held], held, None)
        results = [self._judge(r, built[r], actual, repeated, starts[-held:], thin) for r in order_]
        first = results[0]
        better = first.status == "ready"
        first.recommended, first.why = better, self.why if better else "It looked good on earlier periods but not on the newest ones."
        for other in results[1:]:
            if not better:
                other.status, other.why = "not_better", "The recommended model did not hold up on the newest periods, so none of this run's models is offered."
            else:
                other.why = f"It works too. {first.name} was preferred before the final test." if other.status == "ready" else "It was not more accurate than repeating the past on the newest periods."
        view.models = [*results, *self.leftovers(order_)]
        view.outcome, view.outcome_reason = "qualified" if better else "not_qualified", first.headline if better else "The forecast was not more accurate than repeating the past on the newest periods."
        view.holdout_metrics, view.baseline_holdout_metrics = first.metrics, {"mae": first.baseline_score}
        self.checks.append(Check(rule_id="TRAIN-005", label="More accurate than repeating the past", passed=better, detail=f"MAE {first.score:.3g} against {first.baseline_score:.3g}"))
        for model in results:
            if model.status == "ready":
                self.offer(model, built[model.recipe], cases)

    def _count(self, series: Series, total: int) -> None:
        used = int(series.records.sum())
        partial = total - used - series.dropped - series.far
        if partial < 0 or (partial > 0) != (series.partial > 0):
            raise LunaError(ErrorCode.ROW_CONSERVATION_FAILED, "The forecast did not account for every record.")
        detail = f"{used:,} records in {len(series.values):,} periods, {series.dropped:,} without a readable date or value, {series.far:,} dated far from all others, {partial:,} in unfinished periods"
        self.checks.append(Check(rule_id="SERIES-001", label="Every record is accounted for", passed=True, detail=detail))
        self.decisions.append(Decision(rule_id="SERIES-001", subject="run", outcome="records counted", reason=detail, facts={"used": used, "unreadable": series.dropped, "far_away": series.far, "unfinished": partial}))
        if series.dropped + series.far:
            self.view.limitations.append(f"{series.dropped + series.far:,} records were left out: {series.dropped:,} without a readable date or value, {series.far:,} dated far away from all others.")

    def _publish_history(self, series: Series, thin: int) -> None:
        """Past values are totals. When a period rests on very few records its total could reveal one, so it needs row-level access."""
        points = [ForecastPoint(start=str(s), value=float(v)) for s, v in list(zip(series.starts, series.values, strict=True))[-HISTORY_SHOWN:]]
        if not thin:
            self.view.history = points
            return
        self.ctx.out_dir.mkdir(parents=True, exist_ok=True)
        (self.ctx.out_dir / "history.json").write_bytes(to_json([p.model_dump(mode="json", exclude_none=True) for p in points]))
        self.extra_outputs.append(OutputFile(name="history.json", kind=ArtifactKind.HISTORY, media_type="application/json", sensitivity=Sensitivity.RESTRICTED))
        self.view.limitations.append(f"{thin} periods rest on fewer than {self.min_count} records, so past values and the download need row-level access.")

    def _example(self, spec: dict[str, Any], values: np.ndarray) -> dict[str, list[str | None]]:
        """Invented records, one per period, around a rounded typical value."""
        length = max(2 * spec["season"], spec["window"] + 2, 6)
        first = np.datetime64("2023-01-02")
        days = [str(first), *map(str, following(first if spec["period"] != "month" else np.datetime64("2023-01-01"), spec["period"], length - 1))]
        out: dict[str, list[str | None]] = {spec["date_column"]: list(days)}
        if spec["target"]:
            typical = float(f"{np.median(values):.1g}") or 1.0
            out[spec["target"]] = [f"{typical * (1 + 0.1 * (i % 5)):.6g}" for i in range(length)]
        return out

    def _judge(self, recipe: str, built: dict[str, Any], actual: np.ndarray, repeated: np.ndarray, starts: np.ndarray, thin: int) -> ModelResult:
        view, unit = self.view, self.view.metric_unit
        error, base = float(np.abs(actual - built["backtest"]).mean()), float(np.abs(actual - repeated).mean())
        better = error < base * (1 - self.params.promotion_margin)
        usual, name = float(np.abs(actual).mean()), view.period
        size = f", about {error / usual:.0%} of a usual {name}" if usual else ""
        low, high = built["spec"]["range"]
        floor = 0.0 if built["spec"]["never_negative"] else -np.inf
        inside = float(((actual >= built["backtest"] + low) & (actual <= built["backtest"] + high)).mean())
        return self.result(
            recipe, "ready" if better else "not_better", f"Typically off by {words.amount(error, unit)} per {name}{size}.",
            comparison=f"Repeating {'the same ' + name + ' one season earlier' if built['spec']['season'] > 1 else 'the last ' + name} would typically be off by {words.amount(base, unit)}.",
            seconds=built["seconds"], score=error, baseline_score=base, metrics={"mae": error, "inside_range": inside},
            residual_quantiles={"p10": low, "p90": high}, holds_records=thin > 0,
            weak_spots=[f"Its likely range held {words.often(inside)} in the final test, less often than intended."] if inside < 0.6 else [],
            backtest=[ForecastPoint(start=str(s), value=float(v), low=max(float(v) + low, floor), high=max(float(v) + high, floor)) for s, v in zip(starts, built["backtest"], strict=True)],
            forecast=[ForecastPoint(start=r["period_start"], value=r["forecast"], low=r["low"], high=r["high"]) for r in built["ahead"]],
        )

