"""Awkward inputs: structure, encodings, formats and small or lopsided tables."""

from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest

from luna_analysis import standardize
from luna_analysis.intake import inspect_structure
from luna_domain.contracts import DataContract, FileFormat, Limits, PredictionContract
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import StageStatus

SECRET = "SECRET-CELL"


def preview(path, file_format="csv", limits=None):
    return inspect_structure(path, FileFormat(file_format), limits or Limits())


def fails(code, function, *args, **kwargs) -> LunaError:
    with pytest.raises(LunaError) as caught:
        function(*args, **kwargs)
    assert caught.value.code == code
    assert SECRET not in str(caught.value) + json.dumps(caught.value.details)
    return caught.value


# ---------------------------------------------------------------- structure


@pytest.mark.parametrize(("content", "code"), [
    (b"", ErrorCode.EMPTY_FILE),
    (b" \n\n", ErrorCode.EMPTY_FILE),
    (b"a,b\n", ErrorCode.EMPTY_FILE),
    (b"a,b\n1,\x002\n", ErrorCode.STRUCTURE_INVALID),
    (b"PK\x03\x04rest", ErrorCode.UNSUPPORTED_FORMAT),
    ("a,b\n1,2\n".encode("utf-16"), ErrorCode.ENCODING_UNREADABLE),
    (b"a,b\n1,\x81\xff\n", ErrorCode.ENCODING_UNREADABLE),
    (b",\n1,2\n", ErrorCode.STRUCTURE_INVALID),
    (b"_luna_row,b\n1,2\n", ErrorCode.STRUCTURE_INVALID),
    (b"a,b__status\n1,2\n", ErrorCode.STRUCTURE_INVALID),
    (b"a,b__raw\n1,2\n", ErrorCode.STRUCTURE_INVALID),
])
def test_bad_files_are_refused_by_preview_and_job(runner, csv_file, content, code):
    path = csv_file(content)
    fails(code, preview, path)
    fails(code, runner.run, "inspect", path)


def test_preview_and_inspect_agree_on_repaired_names(runner, csv_file):
    path = csv_file("a,a, ,a_2\n1,2,3,4\n")
    found = preview(path)
    assert found["columns"] == ["a", "a_2", "column_3", "a_2_2"] and found["warnings"]
    stage = runner.run("inspect", path)
    assert stage.table.columns == [*found["columns"], "_luna_row"] and stage.result.status == StageStatus.WARN


def test_cp1252_is_read_with_a_warning(runner, csv_file):
    path = csv_file("name;city\nJosé;Köln\n".encode("cp1252"))
    found = preview(path)
    assert (found["encoding"], found["delimiter"]) == ("cp1252", ";") and found["warnings"]
    assert runner.run("inspect", path).table.row(0) == ("José", "Köln", 1)


def test_utf8_bom_is_not_part_of_the_first_name(csv_file):
    assert preview(csv_file(b"\xef\xbb\xbfid,x\n1,2\n"))["columns"] == ["id", "x"]


def test_malformed_rows_are_set_aside_with_their_row_number(runner, csv_file):
    good = "".join(f"{i},ok\n" for i in range(1, 60))
    path = csv_file("id,note\n" + good + "60\n61,a,=b\n\n" + '62,"ab"c\n' + f"63,{'x' * 40}\n64,last\n")
    runner.limits = Limits(max_cell_chars=30)
    stage = runner.run("inspect", path, max_reject_fraction=0.1)
    with (stage.out / "rejects.csv").open(encoding="utf-8", newline="") as handle:
        rejects = [(r["row"], r["reason"]) for r in csv.DictReader(handle)]
    assert rejects == [("60", "wrong_width"), ("61", "wrong_width"), ("62", "bad_quote"), ("63", "cell_too_long")]
    assert stage.table["_luna_row"].to_list() == [*range(1, 60), 64]
    assert stage.result.rows.model_dump() == {"input": 64, "output": 60, "merged": 0, "quarantined": 0, "rejected": 4}


def test_reject_content_cannot_run_as_a_formula(runner, csv_file):
    stage = runner.run("inspect", csv_file("a,b\n=1+1,2,3\n" + "1,2\n" * 30))
    with (stage.out / "rejects.csv").open(encoding="utf-8", newline="") as handle:
        assert next(csv.DictReader(handle))["content"] == "'=1+1,2,3"


def test_unclosed_quote_does_not_swallow_later_rows(runner, csv_file):
    path = csv_file("a,b\n" + '1,"open\n' + "2,x\n" * 40)
    stage = runner.run("inspect", path)
    assert (stage.result.rows.rejected, stage.table.height) == (1, 40)


def test_quoted_newlines_and_delimiters(runner, csv_file):
    path = csv_file('a,b\n"line 1\nline 2, still","He said ""hi"""\r\n2,007\n')
    table = runner.run("inspect", path).table
    assert table.rows() == [("line 1\nline 2, still", 'He said "hi"', 1), ("2", "007", 2)]


def test_too_many_rejects(runner, csv_file):
    error = fails(ErrorCode.TOO_MANY_REJECTED_ROWS, runner.run, "inspect", csv_file(f"a,b\n1,2\n{SECRET}\n{SECRET}\n"))
    assert error.details["rejected"] == 2


def test_limits(runner, csv_file):
    path = csv_file("a,b,c\n" + "1,2,3\n" * 5)
    fails(ErrorCode.LIMIT_EXCEEDED, preview, path, limits=Limits(max_columns=2))
    for limits in (Limits(max_columns=2), Limits(max_rows=4), Limits(max_expanded_bytes=20)):
        runner.limits = limits
        fails(ErrorCode.LIMIT_EXCEEDED, runner.run, "inspect", path)


# ---------------------------------------------------------------- other formats


def test_jsonl(runner, csv_file):
    lines = [
        '{"id": "007", "n": 1.10, "big": 12345678901234567890}', "", '{"id": "008", "ok": true, "n": null}',
        '{"id": {"nested": 1}, "tags": ["a", 1.50]}', "[1]", "{oops", '{"id": 1, "id": 2}', '{"id": "\\ud800"}',
    ]
    path = csv_file("\n".join(lines) + "\n", "input.jsonl")
    found = preview(path, "jsonl")
    assert found["columns"] == ["id", "n", "big", "ok", "id.nested", "tags"] and found["guessed_types"]["id"] == "identifier"
    path = csv_file("\n".join(lines + ['{"id": "9"}'] * 100) + "\n", "more.jsonl")
    stage = runner.run("inspect", path, "jsonl", max_reject_fraction=0.1)
    assert stage.table.columns == [*found["columns"], "_luna_row"]
    assert stage.table.rows()[:3] == [
        ("007", "1.10", "12345678901234567890", "", "", "", 1), ("008", "", "", "true", "", "", 2), ("", "", "", "", "1", '["a",1.50]', 3)]
    assert stage.result.rows.rejected == 4
    reasons = [d.facts["reason"] for d in stage.result.decisions]
    assert reasons == sorted(["not_an_object", "invalid_json", "repeated_field", "unsupported_character"])


def test_parquet_values_survive_the_round_trip(runner, tmp_path):
    source = pl.DataFrame({
        "i": [1, None, -3], "f": [0.1, 1e16, None], "d": [date(2024, 2, 3), None, date(1999, 1, 1)],
        "t": pl.Series([datetime(2024, 1, 1, 5, 0, 0, 120, tzinfo=UTC), None, None]).dt.convert_time_zone("Asia/Kolkata"),
        "b": [True, False, None], "s": ["007", " x ", None], "m": [Decimal("1.50"), None, Decimal("2.25")],
    })
    path = tmp_path / "input.parquet"
    source.write_parquet(path)
    found = preview(path, "parquet")
    assert found["columns"] == source.columns and found["row_estimate"] == 3
    stages = runner.chain(path, "inspect", "standardize", file_format="parquet")
    assert stages["inspect"].table["s"].to_list() == ["007", " x ", ""]
    table = stages["standardize"].table
    assert table["i"].to_list() == [1, None, -3] and table["f"].to_list() == [0.1, 1e16, None]
    assert table["d"].to_list() == source["d"].to_list() and table["m"].to_list() == [1.5, None, 2.25]
    assert table["t"].to_list()[0] == datetime(2024, 1, 1, 5, 0, 0, 120)


def test_parquet_refusals(runner, tmp_path, csv_file):
    for name, values in (("binary", [b"x"]), ("nested", [[b"x"]]), ("duration", [timedelta(1)])):
        refused = tmp_path / f"{name}.parquet"
        pl.DataFrame({"a": values}).write_parquet(refused)
        fails(ErrorCode.UNSUPPORTED_FORMAT, runner.run, "inspect", refused, "parquet")
        fails(ErrorCode.UNSUPPORTED_FORMAT, preview, refused, "parquet")
    fails(ErrorCode.STRUCTURE_INVALID, preview, csv_file("not parquet"), "parquet")
    damaged = tmp_path / "damaged.parquet"
    pl.DataFrame({"a": [f"{SECRET}-{i * 7919}" for i in range(5000)]}).write_parquet(damaged)
    content = bytearray(damaged.read_bytes())
    content[200:5000] = b"\xff" * 4800  # data pages only; the footer stays valid
    damaged.write_bytes(content)
    fails(ErrorCode.STRUCTURE_INVALID, runner.run, "inspect", damaged, "parquet")
    fails(ErrorCode.STRUCTURE_INVALID, preview, damaged, "parquet")
    long = tmp_path / "long.parquet"
    pl.DataFrame({"a": ["x"] * 30 + ["y" * 99]}).write_parquet(long)
    runner.limits = Limits(max_cell_chars=50)
    assert runner.run("inspect", long, "parquet").result.rows.rejected == 1


# ---------------------------------------------------------------- small and odd tables


ALL = ("inspect", "profile", "standardize", "deduplicate", "missing", "explore", "segment")


@pytest.mark.parametrize("content", [
    "id,x\n1,hello\n",  # single row
    "only\n" + "5\n" * 50,  # one constant column
    "a,b,c\n" + "".join(f"{i},,same\n" for i in range(120)),  # an empty and a constant column
    ",".join(f"c{i}" for i in range(300)) + "\n" + "".join(",".join(str(i * j % 17) for j in range(300)) + "\n" for i in range(60)),
    "when,v\n" + "2024-01-01,1\n" * 40,  # one date only
], ids=["single-row", "constant", "empty-column", "300-columns", "one-date"])
def test_whole_chain_accepts_odd_tables(runner, csv_file, content):
    stages = runner.chain(csv_file(content), *ALL)
    rows = stages["inspect"].result.rows.output
    assert all(s.result.rows.input == rows for s in stages.values())
    assert not stages["segment"].view("segments").eligible or rows >= 100


def test_every_stage_runs_straight_after_inspection(runner, csv_file):
    """The workflow builder allows skipping standardization."""
    body = "".join(f"{i % 90},{('North', 'south')[i % 2]},{i * 1.5},2024-0{i % 9 + 1}-11\n" for i in range(180))
    runner.data = DataContract(event_id_column="k")
    raw = runner.run("inspect", csv_file("k,region,v,d\n" + body)).out / "table.parquet"
    resolved = runner.run("deduplicate", raw)
    assert resolved.result.rows.quarantined == 180  # v differs within every key
    for kind in ("missing", "explore", "segment"):
        assert runner.run(kind, raw).result.rows.output == 180
    twice = runner.run("standardize", runner.run("standardize", raw).out / "table.parquet").table
    assert twice["v__raw"].to_list()[:2] == ["0.0", "1.5"] and twice["v"].dtype == pl.Float64


def test_stages_cope_when_every_row_is_held_back(runner, csv_file):
    body = "".join(f"e{i % 60},2024-01-{i % 28 + 1:02d},{i}.5,{('yes', 'no')[i % 2]}\n" for i in range(120))
    runner.data = DataContract(event_id_column="k")
    runner.prediction = PredictionContract(
        prediction_unit="row", target_column="late", positive_label="yes", prediction_time_column="d", feature_columns=["v"])
    stages = runner.chain(csv_file("k,d,v,late\n" + body), "inspect", "standardize", "deduplicate", "missing", "explore", "segment")
    assert stages["deduplicate"].result.rows.quarantined == 120
    assert stages["missing"].result.metrics["labeled_rows"] == 0
    empty = stages["missing"].out / "table.parquet"
    assert runner.run("standardize", empty).table.height == 0
    assert runner.run("profile", empty).view("profile").row_count == 0


def test_extreme_timestamps_are_invalid_not_a_crash(runner, csv_file):
    body = "0001-01-01T00:00:00+05:00\n" + "2024-01-01T00:00:00Z\n" * 20
    table = runner.chain(csv_file("t\n" + body), "inspect", "standardize")["standardize"].table
    assert table["t__status"].to_list()[:2] == ["invalid", "ok"]


def dedupe(runner, csv_file, body, contract=None, **params):
    runner.data = contract or DataContract(event_id_column="k", order_column="at")
    table = runner.chain(csv_file("k,at,v\n" + body), "inspect", "standardize")["standardize"].out / "table.parquet"
    return runner.run("deduplicate", table, **params)


def test_missing_keys_are_kept_and_flagged(runner, csv_file):
    stage = dedupe(runner, csv_file, "a,1,x\n,2,x\n,2,x\nunknown,3,y\nunknown,3,z\nb,4,y\n")
    assert stage.result.rows.output == 6 and stage.result.metrics["missing_key_rows"] == 4
    assert "DUP-003" in {d.rule_id for d in stage.result.decisions}
    assert not (stage.out / "quarantine.parquet").exists()


def test_survivor_choice_and_formatting_differences(runner, csv_file):
    body = "a,2024-01-02,\"1,000.0\"\na,2024-01-01,1000\nb,2024-01-01,5\n b ,,5.0\nc,2024-01-01,7\nc,2024-01-01,7\n"
    assert dedupe(runner, csv_file, body).table["_luna_row"].to_list() == [2, 3, 5]
    assert dedupe(runner, csv_file, body, survivor="last").table["_luna_row"].to_list() == [1, 3, 6]


def test_unreadable_values_are_not_mistaken_for_repeats(runner, csv_file):
    numbers = "".join(f"n{i},1,{i}\n" for i in range(30))
    stage = dedupe(runner, csv_file, numbers + "a,1,bad one\na,1,bad two\nb,1,bad\nb,2,bad\n")
    assert (stage.result.rows.quarantined, stage.result.rows.merged) == (2, 1)


def test_any_disagreement_holds_back_the_whole_group(runner, csv_file):
    body = "a,1,x\na,2,x\na,3,y\nb,1,z\n"
    stage = dedupe(runner, csv_file, body, on_conflict="review")
    assert stage.result.status == StageStatus.REVIEW and stage.result.rows.quarantined == 3
    assert stage.table["_luna_row"].to_list() == [4]


def test_unknown_column_is_named_in_the_error(runner, csv_file):
    error = fails(ErrorCode.COLUMN_NOT_FOUND, dedupe, runner, csv_file, "a,1,x\n", key="nope")
    assert "nope" in error.message


# ---------------------------------------------------------------- cleaning rules


def test_declared_date_order_params_win(runner, csv_file):
    runner.data = DataContract(date_order={"d": "month_first"})
    raw = runner.run("inspect", csv_file("d\n03/04/2024\n2024-05-06\n25/12/2024\n")).out / "table.parquet"
    by_contract = runner.run("standardize", raw).table["d"].to_list()
    by_param = runner.run("standardize", raw, date_order={"d": "day_first"}).table["d"].to_list()
    assert by_contract == [date(2024, 3, 4), date(2024, 5, 6), date(2024, 12, 25)]
    assert by_param[0] == date(2024, 4, 3)


def test_parse_types_off_keeps_text_and_status(runner, csv_file):
    raw = runner.run("inspect", csv_file("v\n 1.50 \nn/a\n")).out / "table.parquet"
    stage = runner.run("standardize", raw, parse_types=False)
    assert stage.table["v"].to_list() == ["1.50", "n/a"] and stage.table["v__raw"].to_list() == [" 1.50 ", "n/a"]
    assert stage.table["v__status"].to_list() == ["ok", "inapplicable"]


def test_one_decimal_among_many_whole_numbers_is_not_truncated(runner, csv_file):
    body = "".join(f"{i}\n" for i in range(9000)) + "1234.5\n"
    table = runner.chain(csv_file("v\n" + body), "inspect", "standardize")["standardize"].table
    assert table["v"].dtype == pl.Float64 and table["v"][-1] == 1234.5


def test_very_long_grouped_number_does_not_overflow(runner, csv_file):
    body = "1\n2\n" * 10 + '"999,999,999,999,999,999,999"\n'
    table = runner.chain(csv_file("v\n" + body), "inspect", "standardize")["standardize"].table
    assert table["v"].dtype == pl.Float64 and table["v__status"][-1] == "ok"


def test_profile_range_keeps_every_digit(runner, csv_file):
    stages = runner.chain(csv_file("v\n1234567.89\n2.5\n3\n"), "inspect", "profile")
    column = stages["profile"].view("profile").columns[0]
    assert (column.minimum, column.maximum) == ("2.5", "1234567.89")


def test_empty_months_are_not_called_steady(runner, csv_file):
    body = "".join(f"2024-{month:02d}-{day + 1:02d}\n" for month in (1, 2, 9, 10) for day in range(20))
    stages = runner.chain(csv_file("visited\n" + body), "inspect", "standardize", "missing", "explore")
    chart = next(c for c in stages["explore"].view("insights").charts if c.id.startswith("volume"))
    assert "steady" not in chart.title and [r.y for r in chart.rows] == [20, 20, 0, 0, 0, 0, 0, 0, 20, 20]


def test_part_months_at_the_edges_do_not_count_as_a_change(field_notes, invoices):
    for stages in (field_notes, invoices):
        chart = next(c for c in stages["explore"].view("insights").charts if c.id.startswith("volume"))
        assert "stayed close to" in chart.title


def test_tied_groups_are_not_singled_out(runner, csv_file):
    body = "".join(f"{'abc'[i % 3]},{(5 if i % 3 == 0 else 1) + (i % 2)}\n" for i in range(180))
    charts = runner.chain(csv_file("team,v\n" + body), "inspect", "standardize", "explore")["explore"].view("insights").charts
    title = next(c.title for c in charts if c.id.startswith("difference"))
    assert "highest for Team “a”" in title and "lowest for 2 groups" in title


def test_missing_model_field_over_limit(runner, csv_file):
    body = "".join(f"2024-01-{i % 28 + 1:02d},{i if i % 2 else ''},{'n/a' if i % 2 else i},{('yes', 'no')[i % 3 == 0]}\n" for i in range(120))
    raw = csv_file("day,sparse,fine,late\n" + body)
    runner.prediction = PredictionContract(
        prediction_unit="row", target_column="late", positive_label="Yes", prediction_time_column="day", feature_columns=["sparse", "fine"])
    table = runner.chain(raw, "inspect", "standardize")["standardize"].out / "table.parquet"
    stage = runner.run("missing", table)
    assert stage.result.status == StageStatus.REVIEW
    decisions = {d.subject: d for d in stage.result.decisions}
    assert set(decisions) == {"sparse"} and decisions["sparse"].facts["missing_fraction"] == 0.5
    assert (stage.result.metrics["labeled_rows"], stage.result.metrics["minority_rows"]) == (120, 40)
    assert runner.run("missing", table, on_exceed="warn").result.status == StageStatus.WARN


def test_only_settled_outcomes_count_as_labeled(runner, csv_file):
    raw = csv_file("day,x,late\n" + "".join(f"2024-01-0{i % 9 + 1},{i},{('yes', 'no', 'No ', 'pending', '')[i % 5]}\n" for i in range(100)))
    contract = {"prediction_unit": "row", "target_column": "late", "positive_label": "yes", "prediction_time_column": "day", "feature_columns": ["x"]}
    counts = {}
    for negatives in ([], ["no"]):
        runner.prediction = PredictionContract(**contract, negative_labels=negatives)
        stages = runner.chain(raw, "inspect", "profile", "standardize", "missing")
        found = [(s.result.metrics["labeled_rows"], s.result.metrics["minority_rows"]) for s in (stages["profile"], stages["missing"])]
        assert found[0] == found[1]
        counts[len(negatives)] = found[0]
        assert stages["profile"].view("profile").undeclared_outcome_rows == (0 if negatives else 60)
    assert counts == {0: (20, 0), 1: (60, 20)}  # until "no" is declared, "pending" cannot be told apart from it


def test_regression_target_reports_labels_without_minority(runner, csv_file):
    runner.prediction = PredictionContract(
        task="regression", prediction_unit="row", target_column="y", prediction_time_column="day", feature_columns=["x"])
    raw = csv_file("day,x,y\n" + "".join(f"2024-01-0{i % 9 + 1},{i},{i if i % 4 else 'n/a'}\n" for i in range(80)))
    metrics = runner.chain(raw, "inspect", "standardize", "missing")["missing"].result.metrics
    assert metrics["labeled_rows"] == 60 and "minority_rows" not in metrics


def test_small_groups_and_long_tails_are_not_shown(runner, csv_file):
    body = "".join(f"{'rare' if i < 4 else 'common' if i < 150 else 'usual'},v{i % 30},{(i * 37) % 101}\n" for i in range(300))
    stages = runner.chain(csv_file("kind,label,v\n" + body), "inspect", "profile", "standardize", "explore")
    text = (stages["explore"].out / "insights.json").read_text(encoding="utf-8")
    assert "rare" not in text and "rare" not in (stages["profile"].out / "profile.json").read_text(encoding="utf-8")
    wide = [c for c in stages["explore"].view("insights").charts if c.id == "composition-2"]
    assert all(len(c.rows) <= 13 and c.rows[-1].x == "Other" for c in wide)


def test_unexpected_errors_hide_cell_values(runner, csv_file, monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError(f"could not convert {SECRET}")
    monkeypatch.setattr(standardize, "Table", broken)
    error = fails(ErrorCode.INTERNAL, runner.run, "standardize", csv_file("a\n1\n"))
    assert error.__context__ is None and error.details["type"] == "ValueError"
