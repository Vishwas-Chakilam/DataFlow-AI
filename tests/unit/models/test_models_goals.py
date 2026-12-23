"""Real training for every goal and every model on generated records, then the finished download is checked."""

import csv
import io
import json
import zipfile
from datetime import date, timedelta

import numpy as np
import pytest

from fixtures.model_jobs import Job, write_table
from luna_domain.algorithms import CATALOG, algorithms_for
from luna_domain.contracts import DataContract, Policy, PredictionContract, TaskType
from luna_domain.receipts import StageStatus
from luna_domain.views import ModelView

FAST = [k for k in CATALOG if k != "neural"]


def contents(path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def everything_works(job: Job, wanted: list[str]) -> ModelView:
    """Every wanted model is ready, packaged, checked and explained."""
    view = ModelView.model_validate(job.report)
    assert view.outcome == "qualified", view.outcome_reason
    assert {m.recipe: m.status for m in view.models} == dict.fromkeys(wanted, "ready"), [(m.recipe, m.status, m.note, m.headline) for m in view.models]
    assert [m.recommended for m in view.models].count(True) == 1
    assert view.models[0].recommended
    assert set(job.export().bundles) == set(wanted), job.exported.warnings
    for model in view.models:
        files = contents(job.bundles[model.recipe])
        assert ("model.onnx" in files) == model.has_onnx
        assert model.headline in files["REASONS.md"].decode().replace("\\", "")
        assert "Opening a pickle runs code" in files["README.md"].decode()
        assert "luna" not in b"\n".join(files.values()).decode("utf-8", "replace").lower()
    return view


@pytest.fixture(scope="module")
def machines() -> dict[str, list[str]]:
    """Machine records with a repair outcome, a fault type and a cost that really depend on the readings."""
    rng = np.random.default_rng(3)
    n = 1500
    hours, heat = rng.gamma(4, 500, n), rng.normal(60, 10, n)
    site = rng.choice(["North", "South", "East"], n)
    strain = (hours - 2000) / 1000 + (heat - 60) / 10 * (site == "North") * 2 + rng.normal(0, 0.4, n)
    kind = np.where(strain > 1, "Motor", np.where(heat > 62, "Cooling", "No fault"))
    kind[:15] = "Lightning"  # too rare to learn
    return {
        "checked": [str(date(2024, 1, 1) + timedelta(days=i // 4)) for i in range(n)], "hours": [f"{v:.0f}" for v in hours],
        "heat": ["" if i % 50 == 0 else f"{v:.1f}" for i, v in enumerate(heat)], "site": site.tolist(),
        "repair": ["yes" if v > 0.7 else "no" for v in strain], "fault": kind.tolist(), "cost": [f"{max(200 + 90 * v, 5):,.2f}" for v in strain],
    }


GOALS = {
    TaskType.BINARY: {"target_column": "repair", "positive_label": "yes"}, TaskType.MULTICLASS: {"target_column": "fault"},
    TaskType.REGRESSION: {"target_column": "cost"},
}


def outcome_job(folder, machines, task, **more) -> Job:
    contract = PredictionContract(task=task, prediction_unit="one machine check", feature_columns=["hours", "heat", "site"], **{"prediction_time_column": "checked"} | GOALS[task] | more)
    return Job(folder, write_table(folder / "table.parquet", machines), contract, DataContract())


@pytest.mark.parametrize("task", GOALS)
def test_every_model_for_an_outcome(tmp_path, machines, task):
    wanted = [r for r in algorithms_for(task) if r in FAST]
    job = outcome_job(tmp_path, machines, task).train({"candidates": wanted})
    view = everything_works(job, wanted)
    for model in view.models:  # records at equal distance may be looked up differently, and then only the Python file is offered
        assert model.has_onnx or (model.recipe == "neighbors" and "only the Python file" in model.note)
        assert abs(sum(d.share for d in model.drivers) - 1) < 1e-6
        assert (model.score > model.baseline_score) if view.metric_direction == "higher" else (model.score < model.baseline_score)
        assert model.holds_records == (model.recipe == "neighbors")
    sensitivity = {o.name: o.sensitivity for o in job.exported.outputs}
    assert sensitivity["model-neighbors.zip"] == "restricted"
    assert sensitivity["model-linear.zip"] == "internal"
    if task is TaskType.MULTICLASS:
        assert "LABEL-003" in job.rules()
        assert {c.label for c in view.models[0].classes} == {"Motor", "Cooling", "No fault"}
        assert "Lightning" not in json.dumps(job.report)
        assert view.train_rows + view.holdout_rows + view.gap_rows + view.unusable_rows + view.unlabeled_rows == 1500


def test_without_a_date_records_are_held_out_at_random(tmp_path, machines):
    job = outcome_job(tmp_path, machines, TaskType.BINARY, prediction_time_column=None).train({"candidates": ["linear", "boosting"], "split": "random"})
    view = everything_works(job, ["linear", "boosting"])
    assert any("not later than training rows" in item for item in view.limitations)


@pytest.fixture(scope="module")
def shops() -> dict[str, list[str]]:
    """Three clear kinds of shop."""
    rng = np.random.default_rng(1)
    kind = rng.choice(3, 900, p=[0.5, 0.3, 0.2])
    size, visits = np.array([50, 200, 600])[kind] + rng.normal(0, 15, 900), np.array([900, 100, 400])[kind] + rng.normal(0, 30, 900)
    area = np.array(["City", "Village", "Mall"])[kind]
    return {"shop": [f"S{i}" for i in range(900)], "size": [f"{v:.1f}" for v in size], "visits": [f"{v:.0f}" for v in visits],
            "area": np.where(rng.random(900) < 0.1, "Other", area).tolist()}


def plain_job(folder, columns, task, fields) -> Job:
    return Job(folder, write_table(folder / "table.parquet", columns), PredictionContract(task=task, prediction_unit="one record", feature_columns=fields), DataContract())


@pytest.mark.parametrize("fields", [["size", "visits", "area"], ["size", "visits"]], ids=["mixed", "numbers"])
def test_every_model_for_groups(tmp_path, shops, fields):
    wanted = algorithms_for(TaskType.GROUPS)
    view = everything_works(plain_job(tmp_path, shops, TaskType.GROUPS, fields).train({"candidates": wanted}), wanted)
    for model in view.models:
        assert [g.size for g in model.groups] == sorted((g.size for g in model.groups), reverse=True)
        assert sum(g.size for g in model.groups) == 900
        assert model.metrics["steadiness"] > 0.9
        assert any("visits is lower" in h for g in model.groups for h in g.highlights)
        assert any("size is higher" in h for g in model.groups for h in g.highlights)


def test_unrelated_columns_have_no_groups(tmp_path):
    rng = np.random.default_rng(4)
    columns = {name: [f"{v:.2f}" for v in rng.normal(size=600)] for name in "abc"}
    job = plain_job(tmp_path, columns, TaskType.GROUPS, ["a", "b", "c"]).train({"candidates": algorithms_for(TaskType.GROUPS)})
    assert job.report["outcome"] == "not_qualified"
    assert not job.model.exists()


def test_models_for_unusual_records(tmp_path, shops):
    wanted = ["isolation", "neighbors"]
    view = everything_works(plain_job(tmp_path, shops, TaskType.UNUSUAL, ["size", "visits", "area"]).train({"candidates": wanted}), wanted)
    for model in view.models:
        assert model.metrics["found"] > 0.3
        assert model.metrics["flagged"] < 0.08


def sales(days: int, per_day: int = 12, noise: float = 2, start: date = date(2023, 1, 2)) -> dict[str, list[str]]:
    rng = np.random.default_rng(8)
    when, amount = [], []
    for d in range(days):
        level = 100 + 0.1 * d + (40 if (start + timedelta(days=d)).weekday() >= 5 else 0) + rng.normal(0, noise)
        when += [str(start + timedelta(days=d))] * per_day
        amount += [f"{max(v, 0.1):.2f}" for v in rng.normal(level / per_day, 0.5, per_day)]
    return {"sold": when, "amount": amount}


def forecast_job(folder, columns, period="day", ahead=14, aggregate="sum", **data) -> Job:
    contract = PredictionContract(task=TaskType.FORECAST, prediction_unit="one sale", prediction_time_column="sold", period=period, periods_ahead=ahead, aggregate=aggregate,
                                  target_column=None if aggregate == "count" else "amount")
    return Job(folder, write_table(folder / "table.parquet", columns), contract, DataContract(**data))


def test_every_forecast_model(tmp_path):
    wanted = [r for r in algorithms_for(TaskType.FORECAST) if r in FAST]
    job = forecast_job(tmp_path, sales(300), units={"amount": "EUR"}).train({"candidates": wanted})
    view = ModelView.model_validate(job.report)
    assert view.outcome == "qualified", view.outcome_reason
    ready = [m.recipe for m in view.models if m.status == "ready"]
    assert {"linear", "smoothing"} <= set(ready), [(m.recipe, m.score, m.baseline_score, m.why) for m in view.models]
    assert set(job.export().bundles) == set(ready), job.exported.warnings
    top = view.models[0]
    assert top.forecast[0].start == str(date(2023, 1, 2) + timedelta(days=300))
    assert len(top.forecast) == len(top.backtest) == 14
    weekend = [p.value for p in top.forecast if date.fromisoformat(p.start).weekday() >= 5]
    weekday = [p.value for p in top.forecast if date.fromisoformat(p.start).weekday() < 5]
    assert min(weekend) > max(weekday)
    assert "EUR" in top.headline
    assert len(view.history) == 300


def test_every_forecast_model_can_be_packaged(tmp_path):
    """Trees cannot follow a trend, so here the level is steady and only the weekday matters."""
    columns = sales(400)
    rng = np.random.default_rng(0)
    columns["amount"] = [f"{(14 if date.fromisoformat(d).weekday() >= 5 else 9) + rng.normal(0, 2):.2f}" for d in columns["sold"]]
    columns["amount"] = [a if i % 97 else "" for i, a in enumerate(columns["amount"])]
    wanted = [r for r in algorithms_for(TaskType.FORECAST) if r in FAST]
    job = forecast_job(tmp_path, columns, ahead=28).train({"candidates": wanted, "promotion_margin": 0.0})
    ready = [m["recipe"] for m in job.report["models"] if m["status"] == "ready"]
    assert set(ready) == set(wanted), [(m["recipe"], m["score"], m["baseline_score"], m["note"]) for m in job.report["models"]]
    assert set(job.export().bundles) == set(ready), job.exported.warnings


def test_thin_periods_need_row_level_access(tmp_path):
    job = forecast_job(tmp_path, sales(400, per_day=2, noise=8), ahead=28).train({"candidates": ["linear"]}).export()
    assert job.report["history"] == []
    assert {o.name: o.sensitivity for o in job.result.outputs}["history.json"] == "restricted"
    assert next(o for o in job.exported.outputs if o.kind == "bundle").sensitivity == "restricted"


def test_a_random_walk_or_a_short_history_is_not_sold_as_a_forecast(tmp_path):
    short = forecast_job(tmp_path / "short", sales(20)).train({"candidates": ["linear"]})
    assert short.report["outcome"] == "ineligible"
    noise = sales(200)
    noise["amount"] = [f"{v:.2f}" for v in np.random.default_rng(1).exponential(5, len(noise["sold"]))]
    noise["sold"] = [d for d in noise["sold"]]
    job = forecast_job(tmp_path / "noise", noise, aggregate="count").train({"candidates": ["linear"]})
    assert job.report["outcome"] == "ineligible"  # the same number of records every day
    assert not job.model.exists()


def test_counts_and_months(tmp_path):
    rng = np.random.default_rng(2)
    when = []
    for month in range(60):
        busy = 60 + 25 * np.sin(2 * np.pi * month / 12) + rng.normal(0, 2)
        when += [str(date(2019 + month // 12, month % 12 + 1, int(d))) for d in rng.integers(1, 29, int(busy))]
    job = forecast_job(tmp_path, {"sold": when, "amount": ["1"] * len(when)}, period="month", ahead=6, aggregate="count").train({"candidates": ["linear", "smoothing"], "folds": 3})
    assert ModelView.model_validate(job.report).title == "Forecast the number of records per month"
    assert job.report["models"], job.report["outcome_reason"]


def test_a_policy_and_a_failing_model_never_lose_the_others(tmp_path, machines, monkeypatch):
    from luna_models import recipes

    real = recipes.fit

    def flaky(recipe, *rest):
        if recipe == "forest":
            raise RuntimeError("quoted cell value")
        return real(recipe, *rest)

    monkeypatch.setattr(recipes, "fit", flaky)
    job = outcome_job(tmp_path, machines, TaskType.BINARY).train({"candidates": ["linear", "forest", "boosting"]}, policy=Policy())
    states = {m["recipe"]: m["status"] for m in job.report["models"]}
    assert states == {"linear": "ready", "boosting": "ready", "forest": "failed"}
    assert "quoted cell value" not in json.dumps(job.report) + job.result.model_dump_json()
    assert job.result.status in (StageStatus.PASS, StageStatus.WARN)


def test_answers_are_safe_in_a_spreadsheet(tmp_path, shops):
    job = plain_job(tmp_path, shops, TaskType.GROUPS, ["size", "visits"]).train({"candidates": ["kmeans"]}).export()
    lines = list(csv.reader(io.StringIO(contents(job.bundle)["expected_output.csv"].decode())))
    assert lines[0] == ["row", "group_number", "group"]


@pytest.mark.slow
@pytest.mark.parametrize("task", [*GOALS, TaskType.UNUSUAL, TaskType.FORECAST])
def test_the_neural_network_for_every_goal(tmp_path, machines, shops, task):
    """Trained with PyTorch, checked and packaged without it."""
    if task in GOALS:
        job = outcome_job(tmp_path, machines, task)
    elif task is TaskType.UNUSUAL:
        job = plain_job(tmp_path, shops, task, ["size", "visits", "area"])
    else:
        job = forecast_job(tmp_path, sales(300))
    view = everything_works(job.train({"candidates": ["neural"]}), ["neural"])
    assert view.models[0].has_onnx
    assert "torch" not in contents(job.bundles["neural"])["requirements.txt"].decode()
