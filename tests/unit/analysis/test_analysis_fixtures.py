"""The whole chain on both synthetic datasets, against counts worked out independently."""

from __future__ import annotations

import csv
import json
from collections import Counter

import polars as pl
import pytest

from fixtures.generate import CANARY, FEATURES, INVOICE_COLUMNS
from luna_analysis.common import base_columns
from luna_domain import fields
from luna_domain.contracts import Sensitivity


@pytest.fixture
def expected(fixtures_dir) -> dict[str, int]:
    return json.loads((fixtures_dir / "invoices.expected.json").read_text(encoding="utf-8"))


@pytest.fixture
def source(fixtures_dir) -> list[dict[str, str]]:
    with (fixtures_dir / "invoices.csv").open(encoding="utf-8", newline="") as handle:
        return [r for r in csv.DictReader(handle) if not r["event_id"].startswith("EVT-BAD")]


def test_row_counts_match_ground_truth(invoices, expected):
    inspected, resolved = invoices["inspect"].result.rows, invoices["deduplicate"].result.rows
    assert (inspected.input, inspected.rejected, inspected.output) == (
        expected["source_rows"], expected["rejected"], expected["parsed_rows"])
    assert (resolved.merged, resolved.quarantined, resolved.output) == (
        expected["merged"], expected["quarantined"], expected["resolved_rows"])
    assert inspected.input == inspected.rejected + resolved.merged + resolved.quarantined + resolved.output
    assert invoices["missing"].table.height == expected["resolved_rows"]
    profile = invoices["profile"].view("profile")
    assert (profile.duplicate_event_rows, profile.conflicting_event_rows) == (expected["merged"], expected["quarantined"])


def test_inspect_keeps_source_text_exactly(invoices, source):
    table = invoices["inspect"].table
    assert table.columns == [*INVOICE_COLUMNS, "_luna_row"]
    assert table.drop("_luna_row").to_dicts() == source
    assert table["_luna_row"].to_list() == list(range(1, len(source) + 1))


def test_standardize_types_and_keeps_raw(invoices, source):
    table = invoices["standardize"].table
    assert table["amount"].dtype == pl.Float64 and table["payment_terms_days"].dtype == pl.Int64
    assert table["issue_date"].dtype == pl.Date and table["ingested_at"].dtype == pl.Datetime("us")
    assert table["po_number__raw"].to_list() == [r["po_number"] for r in source]
    assert table["po_number"].dtype == pl.String
    assert table["amount__raw"].to_list() == [r["amount"] for r in source]
    parsed = [fields.parse_number(r["amount"]) for r in source]
    assert table["amount"].to_list() == [v for v, _ in parsed]
    assert table["amount__status"].to_list() == [s for _, s in parsed]
    assert table["issue_date"].to_list() == [fields.parse_date(r["issue_date"], "day_first")[0] for r in source]
    assert set(table["channel"]) == {"Portal", "email", "edi"} or set(table["channel"]) == {"portal", "email", "edi"}
    rules = {(r.rule_id, r.column): r.affected for r in invoices["standardize"].view("cleaning").rules}
    variants = Counter(r["channel"].strip() for r in source)
    assert rules["STD-005", "channel"] == min(variants["portal"], variants["Portal"])


def test_survivors_are_earliest_delivery(invoices, source):
    kept = invoices["deduplicate"].table
    earliest: dict[str, str] = {}
    for r in source:
        earliest[r["event_id"]] = min(earliest.get(r["event_id"], "9"), r["ingested_at"])
    assert kept["event_id"].is_unique().all()
    assert all(earliest[e] == t for e, t in kept.select("event_id", "ingested_at__raw").iter_rows())
    row_map = pl.read_parquet(invoices["deduplicate"].out / "row_map.parquet")
    assert Counter(row_map["outcome"]) == {"kept": 2391, "merged": 120, "quarantined": 18}
    merged = row_map.filter(pl.col("outcome") == "merged")
    assert set(merged["survivor_row"]) <= set(kept["_luna_row"])
    held = pl.read_parquet(invoices["deduplicate"].out / "quarantine.parquet")
    assert held.height == 18 and not set(held["event_id"]) & set(kept["event_id"])
    decision = next(d for d in invoices["deduplicate"].result.decisions if d.rule_id == "DUP-002")
    assert set(decision.facts["columns_that_differ"]) == {"amount", "customer_id"}


def test_missing_does_not_change_the_table(invoices):
    assert invoices["missing"].table.equals(invoices["deduplicate"].table)
    table = invoices["missing"].table
    column = next(c for c in invoices["missing"].view("missingness").columns if c.column == "amount")
    raw = [r.strip() for r in table["amount__raw"]]
    assert (column.absent, column.inapplicable, column.invalid) == (raw.count(""), raw.count("N/A"), raw.count("see note"))
    assert column.is_model_field and not column.exceeds_policy and column.denominator == table.height - raw.count("N/A")
    assert sum(g.missing for g in column.by_group) == column.absent + column.invalid


def test_label_counts_are_reported_for_replanning(invoices):
    labels = Counter(invoices["missing"].table["late_payment__raw"])
    metrics = invoices["missing"].result.metrics
    assert metrics["labeled_rows"] == labels["yes"] + labels["no"] and isinstance(metrics["labeled_rows"], int)
    assert metrics["minority_rows"] == min(labels["yes"], labels["no"])
    profile = invoices["profile"].view("profile")
    assert (profile.labeled_rows, profile.minority_rows) == (metrics["labeled_rows"], metrics["minority_rows"])


def test_profile_roles_and_sensitivity(invoices):
    columns = {c.name: c for c in invoices["profile"].view("profile").columns}
    assert columns["po_number"].logical_type == "identifier" and columns["po_number"].leading_zero_count > 0
    assert columns["contact_email"].sensitivity == "personal"
    assert {n for n, c in columns.items() if "post_outcome" in c.candidate_roles} == {"closed_date", "days_late"}
    assert {n for n, c in columns.items() if "feature" in c.candidate_roles} == set(FEATURES)
    for name in ("event_id", "customer_id", "po_number", "contact_email", "note"):
        assert not columns[name].top_values and columns[name].minimum is None and columns[name].median is None


def test_explore_never_touches_the_outcome(invoices):
    view = invoices["explore"].view("insights")
    assert 0 < len(view.charts) <= 8
    assert [c.score for c in view.charts] == sorted((c.score for c in view.charts), reverse=True)
    for chart in view.charts:
        text = chart.model_dump_json()
        assert not {"late_payment", "days_late", "closed_date"} & set(chart.source_columns)
        assert "late_payment" not in text and "days_late" not in text
        assert all(r.n == 0 or r.n >= 10 for r in chart.rows)
    assert "EXP-001" in {d.rule_id for d in view.skipped}
    amount = [c for c in view.charts if c.x.field == "amount" and c.kind == "histogram"]
    assert all(c.x.unit == "USD" for c in amount)


def test_segments_are_stable_and_exclude_outcome(invoices):
    view = invoices["segment"].view("segments")
    assert view.eligible and view.stability >= 0.6
    assert set(view.fields) == {"payment_terms_days", "amount", "prior_late_count"}
    assert sum(g.size for g in view.groups) == view.row_count


def test_field_notes_keeps_repeats_and_flags_dates(field_notes, fixtures_dir):
    with (fixtures_dir / "field_notes.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    copies = len(rows) - len({tuple(r.values()) for r in rows})
    ambiguous = sum(fields.parse_date(r["visit"])[1] == fields.AMBIGUOUS for r in rows)
    assert copies >= 14 and ambiguous > 0

    profile = field_notes["profile"].view("profile")
    assert (profile.grain, profile.exact_duplicate_rows, profile.duplicate_event_rows) == ("unknown", copies, None)
    assert next(c for c in profile.columns if c.name == "visit").ambiguous_date_count == ambiguous
    assert next(c for c in profile.columns if c.name == "inspector_code").logical_type == "identifier"
    assert field_notes["deduplicate"].table.height == len(rows)
    assert field_notes["deduplicate"].result.metrics["identical_rows"] == copies
    table = field_notes["standardize"].table
    unclear = table.filter(pl.col("visit__status") == "ambiguous")
    assert unclear.height == ambiguous and unclear["visit"].null_count() == ambiguous
    gaps = {c.column: c for c in field_notes["missing"].view("missingness").columns}
    assert gaps["reading"].by_group and not gaps["visit"].by_group
    assert "labeled_rows" not in field_notes["missing"].result.metrics
    assert not field_notes["segment"].view("segments").eligible


@pytest.mark.parametrize("name", ["invoices", "field_notes"])
def test_no_cell_text_leaves_restricted_files(name, request):
    """The canary sits in free text; emails sit in a personal column."""
    stages = request.getfixturevalue(name)
    seen_in_restricted = False
    for stage in stages.values():
        assert CANARY not in stage.result.model_dump_json() and "@example" not in stage.result.model_dump_json()
        for output in stage.result.outputs:
            content = (stage.out / output.name).read_bytes()
            if output.sensitivity == Sensitivity.AGGREGATE:
                assert CANARY.encode() not in content and b"@example" not in content and b"HYPERLINK" not in content
            seen_in_restricted |= CANARY.encode() in content
        assert all(o.sensitivity == Sensitivity.RESTRICTED for o in stage.result.outputs if o.kind in ("table", "quarantine", "rejects", "row_map", "cleaning"))
    assert seen_in_restricted
    for example in stages["standardize"].view("cleaning").examples:
        assert example.column != "contact_email" or (example.before is None and example.after is None)


def test_base_columns_hides_helpers(invoices):
    assert base_columns(invoices["missing"].table.columns) == INVOICE_COLUMNS
