"""Findings and explorer answers: right numbers, plain words, and nothing that shows a small group."""

from __future__ import annotations

import json
import math
import re
from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from luna_analysis import ask, query
from luna_analysis.common import Table
from luna_analysis.drawing import Drawing
from luna_analysis.measure import Board, label_of, lower, show
from luna_domain.asked import digest
from luna_domain.contracts import Budget, ColumnMeaning, DataContract, Limits, Policy, PredictionContract
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY
from luna_domain.jobs import JobContext
from luna_domain.questions import Question
from luna_domain.views import AboutView, ChartSpec, InsightsView

JARGON = re.compile(r"\b(null|median|quartile|spearman|cardinality|histogram|outlier|variance|correlation|percentile|distribution|imput\w+|NaN)\b", re.IGNORECASE)


def sales(days: int = 240) -> str:
    """Two rows a day. North sells most; the discount pushes the quantity up."""
    lines = ["order_id,order_date,region,amount_usd,quantity,discount_rate,customer_email"]
    for i in range(days * 2):
        day = date(2025, 1, 1) + timedelta(days=i // 2)
        region = ("North", "North", "South", "East")[i % 4]
        discount = i % 10
        amount = 100 + (50 if region == "North" else 0) + (i * 37) % 23
        lines.append(f"O{i:05d},{day},{region},{amount},{5 + discount * 2 + i % 3},{discount},p{i}@example.com")
    return "\n".join(lines) + "\n"


@pytest.fixture
def table(runner, csv_file):
    def make(content: str, **contract):
        runner.data = DataContract(**contract)
        stages = runner.chain(csv_file(content), "inspect", "standardize", "deduplicate", "missing")
        return stages["missing"].out / "table.parquet"
    return make


def answer(path, tmp_path, question: dict | None, *, data: DataContract | None = None, prediction=None, context: dict | None = None, **policy):
    """`question` is a question as people and programs send it, or the drawing it stands for."""
    drawing = Drawing.model_validate(question) if question and "measures" not in question else None
    asked = Question.model_validate(question).model_dump(mode="json") if question and not drawing else None
    ctx = JobContext(
        node_id="ask", inputs={"table": [path]}, params=REGISTRY["explore"].params_model().model_dump(mode="json"), out_dir=tmp_path,
        data_contract=data or DataContract(), prediction_contract=prediction, policy=Policy(**policy), budget=Budget(), limits=Limits(),
        context={"question": asked, **(context or {})})
    body = ask.drawn(Board(ctx, Table(ctx)), drawing).model_dump(mode="json") if drawing else ask.run(ctx)
    json.dumps(body, allow_nan=False)
    return ChartSpec.model_validate(body) if question else InsightsView.model_validate(body)


def refused(path, tmp_path, question: dict, **kw) -> str:
    with pytest.raises(LunaError) as caught:
        answer(path, tmp_path, question, **kw)
    assert caught.value.code in (ErrorCode.VALIDATION_FAILED, ErrorCode.COLUMN_NOT_FOUND, ErrorCode.INSUFFICIENT_EVIDENCE)
    return caught.value.message


# --- numbers and words


@pytest.mark.parametrize(("value", "text"), [
    (0, "0"), (5, "5"), (1234, "1,234"), (23.44, "23.4"), (0.01234, "0.0123"), (-5, "−5"), (999_600, "1 million"), (1_240_000, "1.24 million"),
    (5.86e9, "5.86 billion"), (-2.5e12, "−2.5 trillion"), (4.2e16, "42,000 trillion"), (1e30, "1.00e+30"), (150.0, "150"), (150.26, "150.3"),
])
def test_numbers_read_as_people_say_them(value, text):
    assert show(value) == text


def test_labels_only_change_spelling():
    assert [label_of(n) for n in ("amount_usd", "customerRegion", "qty", "PO_number", "paymentTermsDays", "days")] == [
        "Amount", "Customer region", "Quantity", "PO number", "Payment terms", "Days"]
    assert lower("PO number") == "PO number" and lower("Customer region") == "customer region"


def test_totals_over_time_match_the_rows(table, tmp_path):
    path = table(sales(230))
    chart = answer(path, tmp_path, {"how": "sum", "measure": "amount_usd", "over_time": True})
    expected: dict[str, float] = {}
    for line in sales(230).splitlines()[1:]:
        _, day, _, amount, *_ = line.split(",")
        expected[day[:7] + "-01"] = expected.get(day[:7] + "-01", 0) + float(amount)
    assert {r.x: r.y for r in chart.rows} == expected
    assert chart.kind == "line" and chart.y.unit == "USD" and chart.y.label == "Total amount"
    assert chart.rows[-1].note == "partial" and "part of a month" in (chart.caveat or "")  # the data ends on 18 August


def test_groups_add_up_and_name_the_leader(table, tmp_path):
    path = table(sales())
    chart = answer(path, tmp_path, {"how": "sum", "measure": "amount_usd", "split": "region"})
    assert chart.rows[0].x == "North" and sum(r.n for r in chart.rows) == 480
    assert chart.title.startswith("North has the highest total amount: ") and "% of the total" in chart.title


def test_two_numbers_that_move_together_read_as_a_sentence(table, tmp_path):
    path = table(sales())
    chart = answer(path, tmp_path, {"how": "median", "measure": "quantity", "split": "discount_rate"})
    assert chart.title == "When discount rate is higher, quantity tends to be higher too"
    assert "does not show that one causes the other" in (chart.detail or "")
    assert "Spearman" in (chart.method or "") and not JARGON.search(chart.title + (chart.detail or "") + (chart.caveat or ""))


def test_lines_compare_groups_over_time(table, tmp_path):
    path = table(sales())
    chart = answer(path, tmp_path, {"how": "sum", "measure": "amount_usd", "split": "region", "over_time": True, "period": "month"})
    assert {r.series for r in chart.rows} == {"North", "South", "East"}
    assert chart.title.startswith("North has the highest total amount in 8 of 8 months")


def test_findings_are_plain_ranked_and_repeatable(table, tmp_path):
    path = table(sales())
    view = answer(path, tmp_path, None)
    assert 3 <= len(view.charts) <= 8
    assert [c.score for c in view.charts] == sorted((c.score for c in view.charts), reverse=True)
    for chart in view.charts:
        assert not JARGON.search(" ".join(filter(None, (chart.title, chart.detail, chart.caveat, chart.question, chart.y.label))))
        assert chart.method and chart.denominator
        if chart.ask is None:
            assert chart.topic == "relationship" and "about the same number of records" in chart.method  # no question can say such ranges
            continue
        again = answer(path, tmp_path, chart.ask)
        assert again.model_copy(update={"score": chart.score}) == chart  # a dashboard tile shows the same figures


# --- what the data is about


def test_about_says_what_is_known_and_what_is_a_guess(table, tmp_path):
    path = table(sales())
    about = answer(path, tmp_path, None).about
    assert about.row_meaning == "one order" and about.row_guessed and "order_id" in about.row_why
    assert (about.time_start, about.time_label) == ("2025-01-01", "Order date")
    meanings = {m.column: m for m in about.meanings}
    assert meanings["amount_usd"].use == "add_up" and meanings["amount_usd"].unit == "USD" and meanings["amount_usd"].guessed
    assert meanings["discount_rate"].use == "average" and meanings["discount_rate"].guessed
    assert meanings["customer_email"].use == "hidden"
    assert {a.column for a in about.amounts if a.total is not None} == {"amount_usd", "quantity"}
    assert about.charts and about.complete_share == 1


def test_a_correction_replaces_the_guess(table, tmp_path):
    path = table(sales())
    said = DataContract(row_meaning="one web order", units={"quantity": "boxes"}, meanings={
        "amount_usd": ColumnMeaning(label="Net sales"), "quantity": ColumnMeaning(use="average"), "discount_rate": ColumnMeaning(use="ignore")})
    view = answer(path, tmp_path, None, data=said)
    assert view.about.row_meaning == "one web order" and not view.about.row_guessed
    meanings = {m.column: m for m in view.about.meanings}
    assert meanings["quantity"].use == "average" and not meanings["quantity"].guessed
    assert any("net sales" in c.title for c in view.charts)
    assert not any("discount_rate" in c.source_columns for c in view.charts)
    assert "Adding up" in refused(path, tmp_path, {"how": "sum", "measure": "quantity", "split": "region"}, data=said)
    # privacy is not a matter of meaning
    open_up = DataContract(meanings={"customer_email": ColumnMeaning(use="group", label="Buyer")})
    assert "private" in refused(path, tmp_path, {"how": "count", "split": "customer_email"}, data=open_up)


def test_change_since_the_previous_run(table, tmp_path):
    before = answer(table(sales(120)), tmp_path, None).about
    path = table(sales(240))
    view = answer(path, tmp_path, None, context={"previous": before.model_dump(mode="json")})
    change = next(c for c in view.charts if c.topic == "change")
    assert "higher than in the previous run" in change.title and "different dates" in (change.caveat or "")
    assert [r.x for r in change.rows] == ["Previous run", "This run"] and change.ask is None
    assert change.rows[0].y == next(a.total for a in before.amounts if a.column == change.source_columns[0])


# --- privacy


def test_small_groups_are_folded_and_never_alone(table, tmp_path):
    body = "team,cost\n" + "A,10\n" * 60 + "B,20\n" * 12 + "C,30\n" * 4  # C has 4 records, so hiding it alone would show it
    chart = answer(table(body), tmp_path, {"how": "sum", "measure": "cost", "split": "team"})
    assert [(r.x, r.y, r.n, r.note) for r in chart.rows] == [("A", 600, 60, None), ("All others (2)", 360, 16, "rest")]
    assert '"C"' not in chart.model_dump_json()


def test_filters_cannot_single_out_a_small_group(table, tmp_path):
    path = table("team,cost\n" + "A,10\n" * 60 + "B,20\n" * 40 + "C,30\n" * 4)
    for keep in (True, False):
        for name in ("C", "Nobody"):  # the same words whether the value exists or not
            filters = [{"column": "team", "compare": "is_one_of", "values": [name, "A"]}] if keep else [{"column": "team", "compare": "is_not", "values": [v]} for v in (name, "A")]
            message = refused(path, tmp_path, {"how": "count", "split": "team", "filters": filters})
            assert message == f"“{name}” has fewer than 10 records here, so it cannot be used as a filter."
    without = {"how": "count", "split": "team", "filters": [{"column": "team", "compare": "is_one_of", "values": ["a", "b"]}]}
    assert "leaves out fewer than 10 records" in refused(path, tmp_path, without)  # the total minus this would show C


@pytest.mark.parametrize("how", [{"over_time": True}, {"over_time": True, "period": "week"}, {"over_time": True, "period": "month"}, {"split": "region"}],
                         ids=["auto", "week", "month", "groups"])
def test_moving_a_date_never_isolates_a_few_records(table, tmp_path, how):
    path = table(sales())  # two records a day
    for limit in ("at_least", "at_most"):
        counts = {answer(path, tmp_path, {"how": "count", **how, "filters": [{"column": "order_date", "compare": limit, "values": [f"2025-0{m}-{d:02d}"]}]}).denominator for m in (3, 4) for d in range(1, 31, 4)}
        steps = {abs(a - b) for a in counts for b in counts} - {0}
        assert steps and min(steps) >= 10


def test_a_date_limit_never_changes_the_value_of_a_period(table, tmp_path):
    path = table(sales())
    full = {r.x: r.y for r in answer(path, tmp_path, {"how": "sum", "measure": "amount_usd", "over_time": True, "period": "week"}).rows}
    part = answer(path, tmp_path, {"how": "sum", "measure": "amount_usd", "over_time": True, "period": "week", "filters": [{"column": "order_date", "compare": "between", "values": ["2025-03-06", "2025-05-14"]}]})
    assert len(part.rows) < len(full) and all(full[r.x] == r.y for r in part.rows)
    assert "order date is between" in (part.scope or "")


def test_scarce_periods_are_hidden_without_their_count(table, tmp_path):
    body = "visit_date,cost\n" + "".join(f"2025-{m:02d}-{d:02d},5\n" for m in (1, 2, 4, 5) for d in range(1, 29)) + "2025-03-05,999\n" * 3
    chart = answer(table(body), tmp_path, {"how": "sum", "measure": "cost", "over_time": True, "period": "month"})
    march = next(r for r in chart.rows if r.x == "2025-03-01")
    assert march.y is None and march.n == 0 and chart.suppressed_groups == 1
    assert "999" not in chart.model_dump_json() and chart.denominator == 112


def test_outcomes_and_late_fields_stay_with_the_model(table, tmp_path):
    body = "id,issued_date,cost,closed_reason,churned\n" + "".join(f"K{i},2025-01-{i % 28 + 1:02d},{i},{'x' if i % 2 else 'yy'},{'yes' if i % 3 else 'no'}\n" for i in range(300))
    contract = PredictionContract(prediction_unit="one account", target_column="churned", positive_label="yes", prediction_time_column="issued_date", feature_columns=["cost"])
    path = table(body)
    assert "outcome being predicted" in refused(path, tmp_path, {"how": "count", "split": "churned"}, prediction=contract)
    assert "filled in after" in refused(path, tmp_path, {"how": "count", "split": "closed_reason"}, prediction=contract)


# --- awkward data


@pytest.mark.parametrize("body", [
    "id,amount\nA1,5\n",                                                    # one row
    "id,region,amount\n" + ",,\n" * 40 + "A1,,\n",                          # all blank but one ID
    "region,amount\n" + "North,5\n" * 60,                                   # one category, one value
    "amount\n" + "".join(f"{i}\n" for i in range(60)),                      # one column, no dates
    "k,note\n" + "".join(f"{i},free text number {i} here\n" for i in range(60)),
], ids=["one-row", "blank", "one-category", "one-column", "text"])
def test_awkward_tables_give_an_honest_view(table, tmp_path, body):
    view = answer(table(body), tmp_path, None)
    assert view.about is not None and 0 <= view.about.complete_share <= 1
    for chart in view.charts:
        assert chart.rows and all(r.y is None or math.isfinite(r.y) for r in chart.rows)


def test_huge_and_negative_amounts(table, tmp_path):
    body = "region,profit\n" + "".join(f"{'North' if i % 2 else 'South'},{(-1) ** (i % 2) * (10 ** 14 + i)}\n" for i in range(80))
    chart = answer(table(body), tmp_path, {"how": "sum", "measure": "profit", "split": "region"})
    assert "% of the total" not in chart.title and "trillion" in chart.title and chart.rows[-1].y < 0
    enormous = "region,profit\n" + "".join(f"{'North' if i % 2 else 'South'},{'9' * 300}\n" for i in range(60)) + "".join(f"North,{i}\n" for i in range(20))
    for body in (enormous, enormous.replace("9" * 300, "1" + "0" * 308)):
        answer(table(body), tmp_path, None)  # a sum past the largest number is left out, never written as infinity


def test_a_change_across_zero_has_no_percentage(table, tmp_path):
    months = "".join(f"2025-{m:02d}-{d:02d},{(m - 6) * 100 + d}\n" for m in range(1, 13) for d in range(1, 29))
    chart = answer(table("sold_date,profit\n" + months), tmp_path, {"how": "sum", "measure": "profit", "over_time": True})
    assert " rose from about −" in chart.title and "%" not in chart.title


def test_too_little_to_answer_is_said_plainly(table, tmp_path):
    path = table("region,amount\n" + "North,5\n" * 60)
    assert "Too few records" in refused(path, tmp_path, {"how": "count", "split": "region"})
    assert "no usable date" in refused(path, tmp_path, {"how": "count", "over_time": True})
    assert "not in this data" in refused(path, tmp_path, {"how": "sum", "measure": "salary", "split": "region"})
    path = table("day,amount\n" + "".join(f"{y}-01-0{d},5\n" for y in range(1990, 2025) for d in (1, 2, 3)))
    assert "points" in refused(path, tmp_path, {"how": "count", "over_time": True, "period": "day"})


def test_questions_that_make_no_sense_are_refused_before_any_work():
    for bad in ({"how": "count"}, {"how": "sum", "split": "a"}, {"how": "count", "measure": "a", "split": "b"}, {"how": "spread", "measure": "a", "split": "b"},
                {"how": "average", "measure": "a", "split": "a"}, {"how": "sum", "measure": "a"}):
        with pytest.raises(ValidationError):
            Drawing.model_validate(bad)


COUNT = [{"operation": "count"}]


def test_a_question_no_chart_can_answer_is_refused_with_the_reason(table, tmp_path):
    path = table(sales())
    for question, words in (
        ({"measures": COUNT}, "Choose groups"), ({"measures": COUNT * 2, "group_by": [{"column": "region"}]}, "one figure"),
        ({"measures": [{"operation": "p90", "column": "quantity"}], "group_by": [{"column": "region"}]}, "one figure"),
        ({"measures": COUNT, "group_by": [{"column": "quantity"}]}, "too many different values"), ({"measures": COUNT, "group_by": [{"column": "region", "period": "month"}]}, "periods"),
        ({"measures": COUNT, "group_by": [{"column": "region"}], "order": "smallest"}, "largest first"), ({"measures": COUNT, "group_by": [{"column": "nothing"}]}, "not in this data"),
        ({"measures": COUNT, "group_by": [{"column": "customer_email"}]}, "private"),
    ):
        assert words in refused(path, tmp_path, question), question


def test_a_chart_and_a_table_choose_the_same_rows(table, tmp_path):
    """The chat's answer and a chart of the same question come from the same conditions."""
    path = table(sales())
    for filters in ([{"column": "region", "compare": "is", "values": [" north "]}], [{"column": "discount_rate", "compare": "at_least", "values": [4]}],
                    [{"column": "region", "compare": "is_not", "values": ["EAST"]}, {"column": "order_date", "compare": "between", "values": ["2025-02-10", "2025-04-20"]}]):
        question = {"measures": [{"operation": "sum", "column": "amount_usd"}], "group_by": [{"column": "region"}], "filters": filters}
        if filters[0]["compare"] == "is":
            question["group_by"] = [{"column": "order_date", "period": "month"}]
        chart = answer(path, tmp_path, question)
        folder = tmp_path / "chat"
        folder.mkdir(exist_ok=True)
        ctx = JobContext(node_id="query", inputs={"table": [path]}, params={}, out_dir=folder, data_contract=DataContract(), prediction_contract=None, policy=Policy(), budget=Budget(), limits=Limits())
        told = query.answer(Table(ctx), Question.model_validate(question), folder, raw_access=False, smallest=10, scope="")
        assert {r.x: r.y for r in chart.rows} == dict(told.rows) and told.rows


def test_only_the_last_periods_are_drawn_when_fewer_are_asked_for(table, tmp_path):
    chart = answer(table(sales()), tmp_path, {"measures": COUNT, "group_by": [{"column": "order_date", "period": "month"}], "limit": 3})
    assert [r.x for r in chart.rows] == ["2025-06-01", "2025-07-01", "2025-08-01"] and "Only the last 3 months" in (chart.caveat or "")


def test_the_same_question_has_one_digest():
    def asked(*filters):
        return digest(Question.model_validate({"measures": COUNT, "group_by": [{"column": "r"}], "filters": list(filters)}))

    one, two = {"column": "x", "compare": "is_one_of", "values": ["b", "a"]}, {"column": "y", "compare": "is", "values": ["c"]}
    assert asked(one, two) == asked(two, one | {"values": ["a", "b", "a"]}) != asked(two)
    between = {"column": "y", "compare": "between", "values": [1, 2]}
    assert asked(between) != asked(between | {"values": [2, 1]})


def test_old_results_still_load():
    old = {"row_count": 1, "scope": "All 1 record", "charts": [], "skipped": []}
    assert InsightsView.model_validate(old).about is None
    assert AboutView.model_fields["charts"].default_factory is not None
