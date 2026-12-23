"""Questions on data: checked against pandas on random tables, then the limits that protect small groups and files."""

from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import duckdb
import pandas as pd
import polars as pl
import pytest
from pydantic import ValidationError

from luna_analysis import query
from luna_analysis.common import Table
from luna_domain.contracts import Budget, DataContract, FileFormat, Limits, Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.questions import Answer, Question

SMALLEST = 5


def frame(seed: int, rows: int = 400) -> pd.DataFrame:
    rng = random.Random(seed)
    start = dt.date(2025, 1, 1)
    return pd.DataFrame({
        "segment": [rng.choice(["Retail", "Trade", "Export", "Rare" if rng.random() < 0.05 else "Retail", ""]) for _ in range(rows)],
        "region": [rng.choice(["North", "South"]) for _ in range(rows)],
        "spend": [None if rng.random() < 0.1 else round(rng.uniform(-50, 5000), 2) for _ in range(rows)],
        "visits": [rng.randint(0, 40) for _ in range(rows)],
        "ordered_on": [(start + dt.timedelta(days=rng.randint(0, 300))).isoformat() for _ in range(rows)],
        "late": [rng.choice(["yes", "no"]) for _ in range(rows)],
        "email": [f"p{i}@example.com" for i in range(rows)],
    })


def context(tmp_path: Path, source: Path, question: dict | None, *, port="raw", raw=False, file_format="csv", smallest=SMALLEST) -> JobContext:
    out = tmp_path / f"out-{random.randrange(10**9)}"
    out.mkdir()
    return JobContext(node_id="query", inputs={port: [source]}, params={"question": question, "raw_access": raw, "scope": "All rows"}, out_dir=out,
                      data_contract=DataContract(units={"spend": "EUR"}), prediction_contract=None, policy=Policy(min_group_size=smallest), budget=Budget(max_memory_mb=512),
                      limits=Limits(), file_format=FileFormat(file_format))


@pytest.fixture
def ask(tmp_path):
    def run(data: pd.DataFrame, question: dict, **options) -> Answer:
        source = tmp_path / f"in-{random.randrange(10**9)}.csv"
        data.to_csv(source, index=False)
        ctx = context(tmp_path, source, Question.model_validate(question).model_dump(mode="json"), **options)
        result = query.run(ctx)
        assert [p.name for p in ctx.out_dir.iterdir()] == ["answer.json"] == [o.name for o in result.outputs]
        return Answer.model_validate_json((ctx.out_dir / "answer.json").read_text(encoding="utf-8"))
    return run


OPERATIONS = {
    "sum": lambda s: s.sum(), "average": lambda s: s.mean(), "median": lambda s: s.median(), "p90": lambda s: s.quantile(0.9),
    "min": lambda s: s.min(), "max": lambda s: s.max(), "count_distinct": lambda s: s.nunique(), "count_missing": lambda s: s.isna().sum(),
}


def few(yes: pd.Series) -> bool:
    """Whether a share says something about a small group: those it counts, or those it does not."""
    return any(0 < n < SMALLEST for n in (yes.sum(), (~yes).sum()))


@pytest.mark.parametrize("seed", range(12))
def test_agrees_with_pandas(ask, seed):
    rng, data = random.Random(seed), frame(seed)
    operation, column = rng.choice(sorted(OPERATIONS)), rng.choice(["spend", "visits"])
    group = rng.choice(["segment", "region", "ordered_on"])
    low = rng.randint(0, 20)
    question = {"measures": [{"operation": operation, "column": column}, {"operation": "count"}, {"operation": "rate", "column": "late", "value": "yes"}],
                "group_by": [{"column": group} | ({"period": "month"} if group == "ordered_on" else {})],
                "filters": [{"column": "visits", "compare": "at_least", "values": [low]}, {"column": "region", "compare": "is_one_of", "values": ["north", "SOUTH"]}], "limit": 200}
    result = ask(data, question, raw=True)

    kept = data[data.visits >= low].copy()
    assert (result.matched, result.total) == (len(kept), len(data))
    if group == "ordered_on":
        kept["ordered_on"] = pd.to_datetime(kept.ordered_on).dt.to_period("M").dt.start_time.dt.date.astype(str)
    expected = {}
    for key, part in kept[kept[group] != ""].groupby(group):
        if len(part) < SMALLEST:
            continue
        enough = operation in ("count_distinct", "count_missing") or part[column].notna().sum() >= SMALLEST
        if operation == "count_missing":
            enough = not few(part[column].isna())
        expected[key] = (OPERATIONS[operation](part[column]) if enough else None, len(part), None if few(part.late == "yes") else 100 * (part.late == "yes").mean())
    assert {row[0] for row in result.rows} == set(expected)
    for (key, value, count, rate), n in zip(result.rows, result.counts, strict=True):
        wanted = expected[key]
        assert value == (None if wanted[0] is None else pytest.approx(wanted[0], abs=1e-5)) and count == n == wanted[1]
        assert rate == (None if wanted[2] is None else pytest.approx(wanted[2], abs=1e-5))


@pytest.mark.parametrize(("compare", "values", "test"), [
    ("is", [7], lambda s: s == 7), ("is_not", [7], lambda s: s != 7), ("greater_than", [7], lambda s: s > 7), ("less_than", ["1,000"], lambda s: s < 1000),
    ("at_most", [7], lambda s: s <= 7), ("between", [5, 9], lambda s: s.between(5, 9)), ("is_present", [], lambda s: s.notna()),
])
def test_filters(ask, compare, values, test):
    data = frame(99)
    result = ask(data, {"measures": [{"operation": "count"}], "filters": [{"column": "visits", "compare": compare, "values": values}]})
    assert result.matched == result.rows[0][0] == int(test(data.visits).sum())


def test_dates_ranges_and_chart(ask):
    data = frame(5)
    dated = ask(data, {"measures": [{"operation": "count"}], "filters": [{"column": "ordered_on", "compare": "between", "values": ["2025-02-01", "2025-02-28"]}]})
    assert dated.matched == data.ordered_on.between("2025-02-01", "2025-02-28").sum()
    ranged = ask(data, {"measures": [{"operation": "count"}], "group_by": [{"column": "spend", "width": 1000}]})
    assert ranged.chart.kind == "histogram" and ranged.chart.rows[1].x2 - ranged.chart.rows[1].x == 1000 and ranged.columns[0].unit == "EUR"
    assert sum(ranged.counts) + 0 <= data.spend.notna().sum()
    trend = ask(data, {"measures": [{"operation": "average", "column": "spend"}], "group_by": [{"column": "ordered_on", "period": "month"}, {"column": "region"}]})
    assert trend.chart.kind == "line" and {r.series for r in trend.chart.rows} == {"North", "South"}
    assert [r.x for r in trend.chart.rows] == sorted(r.x for r in trend.chart.rows)


def test_small_groups_are_never_shown(ask):
    data = pd.DataFrame({"team": ["Blue"] * 20 + ["Lone"] * (SMALLEST - 1) + ["Red"] * 8, "score": range(28 + SMALLEST - 1)})
    result = ask(data, {"measures": [{"operation": "average", "column": "score"}], "group_by": [{"column": "team"}]})
    assert [r[0] for r in result.rows] == ["Blue"] and result.hidden_groups == 2 and "Lone" not in result.model_dump_json()  # Red covers it: the total would show a lone one
    for hidden in ({"compare": "is_not", "values": ["Lone"]}, {"compare": "is_one_of", "values": ["Blue", "Red"]}, {"compare": "is_one_of", "values": ["Blue", "Lone"]}):
        with pytest.raises(LunaError) as shown:
            ask(data, {"measures": [{"operation": "sum", "column": "score"}], "filters": [{"column": "team"} | hidden]})
        assert shown.value.code == ErrorCode.INSUFFICIENT_EVIDENCE
    with pytest.raises(LunaError) as few:
        ask(data, {"measures": [{"operation": "count"}], "filters": [{"column": "team", "compare": "is", "values": ["Lone"]}]})
    assert few.value.code == ErrorCode.INSUFFICIENT_EVIDENCE
    none = ask(data, {"measures": [{"operation": "count"}], "filters": [{"column": "team", "compare": "is", "values": ["Nobody"]}]})
    assert none.matched == 0 and none.rows == []


def test_dates_move_to_edges_that_single_nobody_out(ask):
    data = frame(5)  # one or two rows a day
    day = {"measures": [{"operation": "count"}], "filters": [{"column": "ordered_on", "compare": "is", "values": ["2025-03-10"]}]}
    march = ask(data, day)
    assert march.matched == data.ordered_on.between("2025-03-01", "2025-03-31").sum() and "1 Mar 2025 to 31 Mar 2025" in march.notes[0]
    with pytest.raises(LunaError):  # whoever may read every row gets the day itself, still without a small group
        ask(data, day, raw=True)


def test_a_figure_resting_on_few_values_is_blank(ask):
    data = pd.DataFrame({"team": ["Blue"] * 20 + ["Red"] * 20, "score": [1.5] * 20 + [9.5] * 2 + [None] * 18})
    result = ask(data, {"measures": [{"operation": "average", "column": "score"}], "group_by": [{"column": "team"}]})
    assert dict(result.rows) == {"Blue": 1.5, "Red": None}


@pytest.mark.parametrize(("yes", "shown"), [(0, 0.0), (1, None), (SMALLEST - 1, None), (SMALLEST, 12.5), (40 - SMALLEST, 87.5), (39, None), (40, 100.0)])
def test_a_share_never_describes_a_small_group(ask, yes, shown):
    data = pd.DataFrame({"team": ["Blue"] * 40, "state": ["won"] * yes + ["lost"] * (40 - yes), "score": [None] * yes + [1.5] * (40 - yes)})
    result = ask(data, {"measures": [{"operation": "rate", "column": "state", "value": "won"}, {"operation": "count_missing", "column": "score"}], "group_by": [{"column": "team"}]})
    assert result.rows == [["Blue", shown, None if shown is None else yes]]
    assert any("left empty" in n for n in result.notes) == (shown is None)


def test_private_columns_need_row_access(ask):
    data = frame(3)
    for question in ({"measures": [{"operation": "count"}], "group_by": [{"column": "email"}]},
                     {"measures": [{"operation": "count"}], "filters": [{"column": "email", "compare": "is", "values": ["p1@example.com"]}]},
                     {"measures": [{"operation": "max", "column": "spend"}]}):
        with pytest.raises(LunaError) as refused:
            ask(data, question)
        assert refused.value.code == ErrorCode.FORBIDDEN and "p1@" not in refused.value.message
    assert ask(data, {"measures": [{"operation": "count_distinct", "column": "email"}]}).rows == [[400]]
    assert ask(data, {"measures": [{"operation": "max", "column": "spend"}]}, raw=True).rows[0][0] == pytest.approx(data.spend.max())


HOSTILE = ["x\"; DROP TABLE t; --", "a' OR 1=1 --", "read_csv('/etc/passwd')", "c0", "naïve ↯ col", "sum(1)"]


@pytest.mark.parametrize("name", HOSTILE)
def test_names_and_values_are_never_statements(ask, name):
    data = pd.DataFrame({name: ["a'); --", "b"] * 20, "n_items": range(40)})
    result = ask(data, {"measures": [{"operation": "sum", "column": "n_items"}], "group_by": [{"column": name}], "filters": [{"column": name, "compare": "is_not", "values": ["' OR '1'='1"]}]})
    assert dict(result.rows) == {"a'); --": sum(range(0, 40, 2)), "b": sum(range(1, 40, 2))}


def test_what_a_question_may_not_say(ask):
    data = frame(1)
    wrong = [({"measures": [{"operation": "average", "column": "segment"}]}, ErrorCode.VALIDATION_FAILED),
             ({"measures": [{"operation": "count"}], "group_by": [{"column": "ordered_on"}]}, ErrorCode.VALIDATION_FAILED),
             ({"measures": [{"operation": "count"}], "filters": [{"column": "segment", "compare": "greater_than", "values": ["A"]}]}, ErrorCode.VALIDATION_FAILED),
             ({"measures": [{"operation": "count"}], "filters": [{"column": "visits", "compare": "is", "values": ["many"]}]}, ErrorCode.VALIDATION_FAILED),
             ({"measures": [{"operation": "sum", "column": "_luna_row"}]}, ErrorCode.COLUMN_NOT_FOUND),
             ({"measures": [{"operation": "sum", "column": "spend__raw"}]}, ErrorCode.COLUMN_NOT_FOUND)]
    for question, code in wrong:
        with pytest.raises(LunaError) as refused:
            ask(data, question)
        assert refused.value.code == code, question
    for question in ({"measures": []}, {"measures": [{"operation": "count", "column": "a"}]}, {"measures": [{"operation": "sum"}]}, {"measures": [{"operation": "sql", "column": "a"}]},
                     {"measures": [{"operation": "count"}], "filters": [{"column": "a", "compare": "between", "values": [1]}]}, {"measures": [{"operation": "count"}], "sql": "SELECT 1"}):
        with pytest.raises(ValidationError):
            Question.model_validate(question)


def test_the_database_opens_only_its_own_directory(tmp_path):
    outside, inside = tmp_path / "outside.csv", tmp_path / "inside"
    inside.mkdir()
    outside.write_text("a\n1\n")
    pl.DataFrame({"a": [1]}).write_parquet(inside / "t.parquet")
    conn = query.connect(inside, 256)
    assert conn.execute(f"SELECT * FROM read_parquet('{(inside / 't.parquet').as_posix()}')").fetchall() == [(1,)]
    for statement in (f"SELECT * FROM read_csv('{outside.as_posix()}')", f"SELECT * FROM read_csv('{inside.as_posix()}/../outside.csv')", f"ATTACH '{(tmp_path / 'x.db').as_posix()}'",
                      "SET enable_external_access = true", "INSTALL httpfs", "SELECT * FROM read_csv('http://127.0.0.1:1/x.csv')"):
        with pytest.raises(duckdb.Error):
            conn.execute(statement).fetchall()


def test_on_a_cleaned_table(tmp_path, runner):
    """The same question gives the same figures on the uploaded file and on the table a run produced."""
    source = tmp_path / "orders.csv"
    data = frame(8)
    data.to_csv(source, index=False)
    cleaned = runner.chain(source, "inspect", "standardize")["standardize"].out / "table.parquet"
    question = {"measures": [{"operation": "sum", "column": "spend"}], "group_by": [{"column": "segment"}], "filters": [], "order": "largest", "limit": 20}
    answers = []
    for path, port in ((source, "raw"), (cleaned, "table")):
        ctx = context(tmp_path, path, question, port=port)
        query.run(ctx)
        answers.append(json.loads((ctx.out_dir / "answer.json").read_text(encoding="utf-8")))
    assert answers[0] == answers[1]
    ctx = context(tmp_path, cleaned, None, port="table")
    query.run(ctx)
    columns = {c["name"]: c for c in json.loads((ctx.out_dir / "answer.json").read_text(encoding="utf-8"))["columns"]}
    assert columns["spend"]["type"] == "number" and columns["email"]["private"] and set(columns) == set(data.columns)
    assert Table(context(tmp_path, cleaned, None, port="table")).columns == list(data.columns)
