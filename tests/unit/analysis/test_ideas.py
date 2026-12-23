"""Suggestions come from the real columns only."""

import csv
import json
from datetime import date, timedelta

import numpy as np
import pytest

from fixtures.generate import generate
from luna_analysis import ideas
from luna_domain.contracts import Budget, DataContract, FileFormat, Limits, Policy, TaskType
from luna_domain.jobs import JobContext
from luna_domain.views import ModelIdeas


@pytest.fixture
def suggest(tmp_path):
    def run(source, data: DataContract | None = None) -> ModelIdeas:
        out = tmp_path / f"out{len(list(tmp_path.iterdir()))}"
        out.mkdir()
        return ideas.run(JobContext("ideas", {"raw": [source]}, {}, out, data or DataContract(), None, Policy(), Budget(), Limits(), FileFormat.CSV))
    return run


@pytest.fixture
def table(tmp_path):
    def write(columns: dict[str, list], name: str = "data.csv"):
        path = tmp_path / name
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            writer.writerows(zip(*columns.values(), strict=True))
        return path
    return write


def customers(n: int, seed: int = 0) -> dict[str, list]:
    rng = np.random.default_rng(seed)
    return {
        "customer_id": [f"C{100000 + i}" for i in range(n)], "email": [f"p{i}@example.com" for i in range(n)],
        "joined": [str(date(2021, 1, 1) + timedelta(days=int(d))) for d in rng.integers(0, 1400, n)],
        "plan": rng.choice(["Basic", "Plus", "Pro"], n).tolist(), "monthly_spend": [f"{v:.2f}" for v in rng.gamma(3, 20, n)],
        "support_calls": rng.poisson(9, n).tolist(), "churned": rng.choice(["yes", "no"], n, p=[0.3, 0.7]).tolist(), "refunded": rng.choice(["yes", "no"], n).tolist(),
        "notes": ["called about the bill and asked for more details " + str(i) for i in range(n)],
    }


def test_customer_table(suggest, table):
    found = suggest(table(customers(1200)))
    assert found.nothing_fits is None
    by = {(i.task, i.target): i for i in found.ideas}
    churn = by[TaskType.BINARY, "churned"]
    assert churn.title == "Predict which customers get churned"
    assert churn.answers == ["yes", "no"]
    assert churn.contract.positive_label == "yes"
    assert churn.contract.prediction_time_column == "joined"
    assert set(churn.fields_used) == {"joined", "plan", "monthly_spend", "support_calls"}
    reasons = {d.subject: d.rule_id for d in churn.fields_left_out}
    assert reasons == {"customer_id": "IDEA-001", "email": "IDEA-001", "notes": "IDEA-001", "refunded": "IDEA-003"}
    assert by[TaskType.MULTICLASS, "plan"].title == "Predict the plan of each customer"
    assert by[TaskType.REGRESSION, "monthly_spend"].readiness == "ready"
    assert by[TaskType.FORECAST, "monthly_spend"].contract.period == "month"
    assert by[TaskType.FORECAST, None].title == "Forecast the number of customers per month"
    assert {TaskType.GROUPS, TaskType.UNUSUAL} <= {i.task for i in found.ideas}
    assert "neural" in churn.algorithms
    text = found.model_dump_json()
    assert "example.com" not in text
    assert "called about" not in text
    assert len({i.id for i in found.ideas}) == len(found.ideas)


def test_too_little_data_says_what_is_missing(suggest, table):
    columns = customers(120)
    del columns["joined"]
    found = suggest(table(columns))
    assert "not enough of it yet" in found.nothing_fits
    churn = next(i for i in found.ideas if i.target == "churned")
    assert churn.readiness == "not_ready"
    assert any("At least 200 are needed" in c for c in churn.concerns)


def test_nothing_to_predict(suggest, table):
    found = suggest(table({"id": [f"X{i}" for i in range(300)], "comment": [f"some long free text number {i} about it" for i in range(300)], "source": ["web"] * 300}))
    assert found.ideas == []
    assert "No column can serve as a goal" in found.nothing_fits


def test_rare_answers_and_no_date_are_pointed_out(suggest, table):
    rng = np.random.default_rng(1)
    found = suggest(table({"size": rng.normal(size=2000).round(3).tolist(), "fraud": ["yes" if i % 40 == 0 else "no" for i in range(2000)]}))
    idea = next(i for i in found.ideas if i.target == "fraud")
    assert idea.readiness == "caution"
    assert any("rare" in c for c in idea.concerns)
    assert any("no usable date" in c for c in idea.concerns)


def test_the_generated_invoices(suggest, tmp_path):
    generate(tmp_path / "f")
    found = suggest(tmp_path / "f" / "invoices.csv", DataContract(**json.loads((tmp_path / "f" / "invoices.contract.json").read_text())["data_contract"]))
    late = next(i for i in found.ideas if i.target == "late_payment")
    assert late.readiness == "ready", late.concerns
    assert not {"days_late", "closed_date", "late_payment"} & set(late.fields_used)
    assert late.contract.group_column == "customer_id"
