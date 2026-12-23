import ast
import json
import re
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pytest

import luna_models
from fixtures.generate import CANARY, FEATURES
from luna_domain import fields
from luna_domain.contracts import Budget, Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import StageStatus
from luna_domain.views import ModelView
from luna_models import evaluate, prepare, recipes, train
from luna_models.rules import RULES

POST_OUTCOME = {"closed_date", "days_late"}


def labels(signal, _rng):
    return ["+late" if v > 0.8 else "ok" for v in signal]


def spec_of(job, name: str = "feature_spec") -> dict:
    with zipfile.ZipFile(job.model) as archive:
        first = json.loads(archive.read("index.json"))["models"][0]
        return json.loads(archive.read(f"{first}/{name}.json"))


def test_invoices_give_a_qualified_model(finished):
    view = ModelView.model_validate(finished.report)
    assert view.outcome == "qualified"
    assert finished.result.status is StageStatus.PASS
    assert view.holdout_metrics["pr_auc"] > view.baseline_holdout_metrics["pr_auc"] + 0.1
    low, high = view.holdout_interval
    assert low < view.holdout_metrics["pr_auc"] < high
    assert total_rows(finished.report) == 2391
    assert (view.unlabeled_rows, view.gap_rows, view.unusable_rows) == (78, 385, 0)
    assert [c.recipe for c in view.candidates if c.status == "selected"] == [finished.result.metrics["recipe"]]
    assert sum(view.confusion.values()) == view.holdout_rows
    assert set(view.membership_fingerprints) == {"train", "holdout", "left_out"}


def test_undeclared_columns_are_explained_and_never_used(finished):
    spec = spec_of(finished)
    assert {c["name"] for c in spec["columns"]} == set(FEATURES)
    excluded = {d["subject"]: d for d in finished.report["features_excluded"]}
    assert all(excluded[c]["rule_id"] == "LEAK-001" for c in POST_OUTCOME)
    assert excluded["days_late"]["facts"]["separation"] == 1.0
    assert excluded["customer_id"]["rule_id"] == "FEAT-004"
    assert not any(f["op"] == "number" and f["column"] == "issue_date" for f in spec["features"])


def test_reports_hold_no_cell_values(finished, invoices):
    text = json.dumps(finished.report) + finished.result.model_dump_json()
    assert CANARY not in text
    for column in ("invoice_id", "contact_email", "po_number"):
        assert not any(v and v in text for v in set(invoices.columns[column]))


def test_wrongly_declared_outcome_fields_are_caught(invoice_job):
    job = invoice_job(extra=("days_late", "closed_date", "invoice_id", "currency")).train({"candidates": ["linear"]})
    excluded = {d["subject"]: d["rule_id"] for d in job.report["features_excluded"]}
    assert excluded["days_late"] == "LEAK-002"
    assert excluded["closed_date"] in ("LEAK-002", "LEAK-003")
    assert excluded["invoice_id"] == "FEAT-001"
    assert excluded["currency"] == "FEAT-002"
    assert "due_date" in job.report["features_used"]  # later than the issue date, but known when issued
    assert {c["name"] for c in spec_of(job)["columns"]} == set(FEATURES)


def test_two_dates_that_reveal_the_outcome_together(invoice_job, invoices):
    """Blur the closing date's own signal: only its distance from the due date gives the outcome away."""
    rng = np.random.default_rng(0)
    due, paid = [], []
    for i, late in enumerate(invoices.columns["late_payment"]):
        start = date(2024, 7, 1).toordinal() + i % 500
        term = int(rng.integers(10, 400))
        due.append(str(date.fromordinal(start + term)))
        paid.append(str(date.fromordinal(start + term + int(rng.integers(1, 30) if late == "yes" else -rng.integers(0, 9)))))
    job = invoice_job(extra=("closed_date",), due_date=due, closed_date=paid,
                      issue_date=[str(date.fromordinal(date(2024, 7, 1).toordinal() + i % 500)) for i in range(len(due))]).train({"candidates": ["linear"]})
    leak = [d for d in job.report["features_excluded"] if d["rule_id"] == "LEAK-002"]
    assert len(leak) == 1
    assert "compared_with" in leak[0]["facts"]


@pytest.mark.parametrize(("target", "rule"), [
    (lambda rows: ["yes"] * len(rows), "ELIG-003"),
    (lambda rows: ["yes" if i % 2 else "no" for i in range(120)] + [""] * (len(rows) - 120), "ELIG-002"),
    (lambda rows: ["yes" if i % 100 == 0 else "no" for i in range(len(rows))], "ELIG-004"),
])
def test_unsuitable_outcomes_are_explained_not_failed(invoice_job, invoices, target, rule):
    job = invoice_job(late_payment=target(invoices.rows)).train()
    assert job.report["outcome"] == "ineligible"
    assert job.report["outcome_reason"]
    assert rule in job.rules()
    assert job.result.status is StageStatus.WARN
    assert not job.model.exists()


def test_missing_contract_and_missing_column(invoice_job):
    job = invoice_job()
    job.prediction = None
    assert job.train().report["outcome"] == "ineligible"
    with pytest.raises(LunaError) as error:
        invoice_job(extra=("not_there",)).train()
    assert error.value.code is ErrorCode.COLUMN_NOT_FOUND


@pytest.mark.parametrize("seed", range(4))
def test_no_signal_is_never_qualified(synthetic, seed):
    job = synthetic(lambda s, rng: rng.choice(["+late", "ok"], len(s)).tolist(), positive_label="+late", seed=seed).train({"candidates": ["linear"]})
    assert job.report["outcome"] == "not_qualified"
    assert not job.model.exists()


def test_missing_the_margin_leaves_the_holdout_closed(synthetic):
    job = synthetic(lambda s, rng: ["+late" if v > 0.8 else "ok" for v in s + rng.normal(0, 2, len(s))], positive_label="+late")
    job.train({"candidates": ["linear"], "promotion_margin": 0.5})
    assert job.report["outcome"] == "not_qualified"
    assert job.report["holdout_metrics"] == {}
    assert "not opened" in job.report["outcome_reason"]
    assert "TRAIN-004" in job.rules()
    assert not job.model.exists()


def total_rows(report: dict) -> int:
    return sum(report[f"{part}_rows"] for part in ("train", "holdout", "unlabeled", "unresolved", "gap", "unusable"))


@pytest.mark.parametrize("split", ["time", "group", "random"])
def test_every_row_is_accounted_for(invoice_job, invoices, split):
    issued = ["" if i % 40 == 0 else v for i, v in enumerate(invoices.columns["issue_date"])]
    report = invoice_job(issue_date=issued).train({"split": split, "candidates": ["linear"]}).report
    assert total_rows(report) == len(invoices.rows)
    assert (report["gap_rows"] > 0) == (report["unusable_rows"] > 0) == (split == "time")


def test_rows_are_accounted_for_when_the_split_is_too_small(invoice_job, invoices):
    issued = [fields.parse_date(v, "day_first")[0] for v in invoices.columns["issue_date"]]
    late = ["yes" if day < date(2024, 9, 1) else "no" for day in issued]  # so the holdout has no late rows
    report = invoice_job(late_payment=late).train().report
    assert report["outcome"] == "ineligible"
    assert report["holdout_rows"] > 0
    assert total_rows(report) == len(invoices.rows)


def test_unsettled_outcomes_are_never_a_no(invoice_job, invoices):
    status = ["Pending " if i % 6 == 0 else "disputed" if i % 50 == 1 else v for i, v in enumerate(invoices.columns["late_payment"])]
    waiting = sum(v in ("Pending ", "disputed") for v in status)
    job = invoice_job(late_payment=status).train({"candidates": ["linear"]})
    assert job.report["outcome"] == "ineligible"
    assert "ELIG-007" in job.rules()
    assert "ending" not in job.result.model_dump_json() + json.dumps(job.report)

    job.prediction = job.prediction.model_copy(update={"negative_labels": ["No"]})
    job.train({"candidates": ["linear"]})
    assert job.report["outcome"] == "qualified"
    assert job.report["unresolved_rows"] == waiting
    assert "LABEL-002" in job.rules()
    assert any("unsettled outcome" in item for item in job.report["limitations"])
    assert total_rows(job.report) == len(invoices.rows)
    assert spec_of(job)["output"]["labels"] == {"positive": "yes", "negative": "no"}


def test_a_horizon_longer_than_the_history_is_ineligible(invoice_job, invoices):
    job = invoice_job()
    job.prediction = job.prediction.model_copy(update={"horizon_days": 400})
    job.train()
    assert job.report["outcome"] == "ineligible"
    assert "400 days for outcomes to become known" in job.report["outcome_reason"]
    assert job.report["gap_rows"] > 0
    assert total_rows(job.report) == len(invoices.rows)
    assert {"SPLIT-001", "SPLIT-002", "LABEL-001"} <= set(job.rules())
    assert job.report["split_description"]
    assert not job.model.exists()


def test_excluded_fields_are_explained_when_none_are_left(invoice_job):
    job = invoice_job()
    job.prediction = job.prediction.model_copy(update={"feature_columns": ["days_late"]})
    job.train()
    assert "ELIG-006" in job.rules()
    assert {d["subject"]: d["rule_id"] for d in job.report["features_excluded"]}["days_late"] == "LEAK-002"


def test_mostly_unsettled_outcomes_are_counted_when_too_few_are_known(invoice_job, invoices):
    status = [v if i % 20 == 0 else "pending" for i, v in enumerate(invoices.columns["late_payment"])]
    job = invoice_job(late_payment=status)
    job.prediction = job.prediction.model_copy(update={"negative_labels": ["no"]})
    job.train()
    assert {"ELIG-002", "LABEL-002"} <= set(job.rules())
    assert job.report["unresolved_rows"] == status.count("pending")
    assert "not settled" in job.report["outcome_reason"]


def test_report_and_card_agree_when_a_baseline_replaces_a_rejected_model(synthetic, monkeypatch):
    monkeypatch.setattr(evaluate, "chance_score", lambda *_: 1.0)  # passes validation, fails the holdout
    policy = Policy(allow_baseline_export=True)
    job = synthetic(labels, positive_label="+late", cost_false_negative=3).train({"candidates": ["linear"]}, policy=policy)
    assert job.report["outcome"] == "not_qualified"
    assert job.result.metrics["recipe"] == "linear"
    assert job.result.metrics["holdout_score"] == job.report["holdout_metrics"]["pr_auc"]
    model = spec_of(job, "metadata")["model"]
    assert (model["recipe"], model["threshold"]) == ("baseline", 0.25)
    assert model["metrics"] == job.report["baseline_holdout_metrics"]


def test_a_lost_row_stops_the_job(invoice_job, monkeypatch):
    real = prepare.split_holdout

    def lossy(*args):
        split = real(*args)
        split.train = split.train[1:]
        return split

    monkeypatch.setattr(prepare, "split_holdout", lossy)
    with pytest.raises(LunaError) as error:
        invoice_job().train()
    assert error.value.code is ErrorCode.ROW_CONSERVATION_FAILED


def test_sampled_out_rows_are_accounted_for(invoice_job, invoices, monkeypatch):
    monkeypatch.setattr(prepare, "MAX_LABELED_ROWS", 2000)
    report = invoice_job().train({"candidates": ["linear"]}).report
    assert report["unusable_rows"] == len(invoices.rows) - 78 - 2000
    assert total_rows(report) == len(invoices.rows)


def test_baseline_is_exported_only_when_policy_allows(synthetic):
    policy = Policy(allow_baseline_export=True)
    job = synthetic(lambda s, rng: rng.choice(["+late", "ok"], len(s)).tolist(), positive_label="+late").train({"candidates": ["linear"]}, policy=policy).export(policy=policy)
    assert job.report["outcome"] == "not_qualified"
    with zipfile.ZipFile(job.bundle) as archive:
        assert "This is a baseline" in archive.read("REASONS.md").decode()
    with pytest.raises(LunaError) as error:
        job.export(node="denied")
    assert error.value.code is ErrorCode.POLICY_DENIED


def test_trial_and_time_budgets(synthetic, monkeypatch):
    job = synthetic(labels, positive_label="+late").train(budget=Budget(max_trials=1))
    assert {c["recipe"]: c["status"] for c in job.report["candidates"]} == {"baseline": "evaluated", "linear": "selected", "forest": "skipped"}
    ticks = iter(range(0, 10**6, 20))
    monkeypatch.setattr(train.time, "monotonic", lambda: float(next(ticks)))
    job.train(budget=Budget(max_seconds=30))
    assert job.report["outcome"] == "not_qualified"
    assert [c["status"] for c in job.report["candidates"]] == ["evaluated", "skipped", "skipped"]


def test_a_failed_conversion_still_offers_the_python_file(synthetic, monkeypatch):
    def broken(*_):
        raise RuntimeError("quoted cell value")

    monkeypatch.setattr(recipes, "convert", broken)
    job = synthetic(labels, positive_label="+late").train()
    ready = [m for m in job.report["models"] if m["status"] == "ready"]
    assert {m["recipe"] for m in ready} == {"linear", "forest"}
    assert not any(m["has_onnx"] for m in ready)
    assert len(job.rules()["EXPORT-001"]) == 2
    assert "quoted cell value" not in job.result.model_dump_json()
    job.export()
    with zipfile.ZipFile(job.bundle) as archive:
        assert "model.pkl" in archive.namelist()
        assert not {"model.onnx", "score.py", "requirements-onnx.txt"} & set(archive.namelist())
        assert "There is no `model.onnx`" in archive.read("README.md").decode()


def test_ambiguous_dates_count_as_missing_and_are_reported(invoice_job):
    job = invoice_job()
    job.data = job.data.model_copy(update={"date_order": {"issue_date": "day_first"}})
    job.train({"candidates": ["linear"]})
    assert "due_date" in job.rules()["FEAT-006"]
    assert job.result.status is StageStatus.WARN


def test_every_rule_is_explained_and_used():
    source = "\n".join(p.read_text(encoding="utf-8") for p in Path(luna_models.__file__).parent.glob("*.py") if p.name != "rules.py")
    assert set(re.findall(r'"([A-Z]+-\d{3})"', source)) == set(RULES)


def test_pickles_are_written_and_opened_in_one_place_each():
    """Two training modules write them, verify_runner.py lets the shipped predict.py open them in a sandboxed process, and nothing else touches them."""
    root = Path(luna_models.__file__).parents[2]
    users, readers = set(), set()
    for path in [p for folder in ("packages", "apps/api", "apps/worker") for p in (root / folder).rglob("*.py")]:
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if {n.split(".")[0] for n in names} & {"pickle", "joblib", "cloudpickle", "dill", "shelve"}:
                users.add(path.name)
            if isinstance(node, ast.Attribute) and node.attr in ("load", "loads", "Unpickler") and isinstance(node.value, ast.Name) and node.value.id == "pickle":
                readers.add(path.name)
        assert "allow_pickle" not in text
    assert users == {"candidates.py", "forecasting.py", "predict.py"}
    assert readers == {"predict.py"}
