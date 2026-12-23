"""Column profile: types, gaps, repeats, sensitivity and likely roles. Aggregates only."""

from __future__ import annotations

import hashlib
import json

import polars as pl

from luna_domain import fields
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import ColumnProfile, ProfileView, ValueCount

from .common import (
    GROUPING,
    NULL_STATUSES,
    NUMERIC,
    TEMPORAL,
    Table,
    conserved,
    job,
    label_counts,
    plural,
    post_outcome,
    time_column,
    tokens,
    undeclared_outcomes,
    value_counts,
    write_json,
)
from .deduplicate import KEPT, MERGED, QUARANTINED, identical_rows, resolve

_ORDER_WORDS = {"ingested", "created", "updated", "received", "loaded", "recorded", "modified", "timestamp", "inserted"}


def _column(table: Table, name: str, position: int, top: int, later: dict[str, str]) -> tuple[ColumnProfile, dict[str, int]]:
    raw = table.raw(name)
    counts = value_counts(raw)
    guess = table.guess(name, counts)
    level, reason = table.sensitivity(name, counts)
    status = table.status(name)
    by_status = dict(status.value_counts().iter_rows())
    present = counts.with_columns(text=pl.col("value").str.strip_chars()).filter(pl.col("text") != "")
    zeros = int(present.filter(pl.col("text").str.contains(r"^0\d+$"))["count"].sum())
    ok, missing = by_status.get(fields.OK, 0), sum(by_status.get(s, 0) for s in NULL_STATUSES)
    kind = guess.logical_type
    show = level == "none" and kind in (*NUMERIC, *TEMPORAL, *GROUPING)

    minimum = maximum = median = None
    common: list[ValueCount] = []
    hidden = 0
    typed = table.typed(name).drop_nulls()
    if show and ok:
        if kind in GROUPING:
            ranked = typed.alias("v").value_counts().sort(["count", "v"], descending=[True, False])
            visible = ranked.filter(pl.col("count") >= table.ctx.policy.min_group_size)
            hidden = ranked.height - visible.height
            common = [ValueCount(value=str(v)[:80], count=n) for v, n in visible.head(top).iter_rows()]
        else:
            low, high = typed.min(), typed.max()
            minimum, maximum = (v.isoformat() if hasattr(v, "isoformat") else repr(v).removesuffix(".0") if isinstance(v, float) else str(v) for v in (low, high))
            if kind in NUMERIC:
                median = float(typed.median())
    distinct = typed.n_unique()
    notes = [guess.note, later.get(name)]
    if hidden:
        notes.append(f"{plural(hidden, 'value')} seen in fewer than {table.ctx.policy.min_group_size} rows hidden.")
    profile = ColumnProfile(
        name=name, position=position, logical_type=kind, type_confidence=min(1.0, guess.confidence),
        candidate_roles=_roles(table, name, kind, level, ok, distinct, name in later),
        null_count=missing, distinct_count=distinct, invalid_count=by_status.get(fields.INVALID, 0),
        ambiguous_date_count=by_status.get(fields.AMBIGUOUS, 0), leading_zero_count=zeros,
        sensitivity=level, sensitivity_reason=reason, minimum=minimum, maximum=maximum, median=median,
        top_values=common, note=" ".join(n for n in notes if n) or None,
    )
    return profile, by_status


def _roles(table: Table, name: str, kind: str, level: str, ok: int, distinct: int, later: bool) -> list[str]:
    data, contract = table.ctx.data_contract, table.ctx.prediction_contract
    roles = []
    likely_id = kind == "identifier" and level == "none" and ok >= 0.99 * table.height and distinct >= max(2, 0.9 * ok)
    if name == data.event_id_column or (data.event_id_column is None and likely_id):
        roles.append("event_id")
    if name == data.order_column or (data.order_column is None and kind in TEMPORAL and _ORDER_WORDS & set(tokens(name))):
        roles.append("order")
    if (contract and name == contract.group_column) or (kind == "identifier" and level == "none" and 2 <= distinct <= ok / 2):
        roles.append("group")
    if contract and name == contract.target_column or (contract is None and kind == "boolean" and level == "none"):
        roles.append("target")
    if later:
        roles.append("post_outcome")
    elif contract:
        if name in contract.feature_columns:
            roles.append("feature")
    elif level == "none" and kind in (*NUMERIC, *GROUPING, *TEMPORAL):
        roles.append("feature")
    return roles


@job
def run(ctx: JobContext) -> JobResult:
    table = Table(ctx)
    data, contract = ctx.data_contract, ctx.prediction_contract
    table.require(data.event_id_column, data.order_column, contract.target_column if contract else None)
    columns, ambiguous, invalid = [], {}, 0
    for index, name in enumerate(table.columns):
        table.guess(name)
        ctx.progress(0.35 * (index + 1) / len(table.columns), "reading_types")
    later = post_outcome(table)
    for index, name in enumerate(table.columns):
        profile, by_status = _column(table, name, index + 1, ctx.params["top_values"], later)
        columns.append(profile)
        invalid += profile.invalid_count
        if profile.ambiguous_date_count:
            ambiguous[name] = profile.ambiguous_date_count
        ctx.progress(0.35 + 0.4 * (index + 1) / len(table.columns), "profiling_columns")

    ctx.progress(0.8, "counting_repeats")
    result = resolve(table, data.event_id_column, data.order_column) if data.event_id_column else None
    repeats = result.count(MERGED) if result else None
    conflicts = result.count(QUARANTINED) if result else None
    labeled = minority = None
    if contract:  # repeats and conflicts never reach training, so they are not counted as evidence
        labeled, minority = label_counts(table, result.outcomes["outcome"] == KEPT if result else None)
    dated = time_column(table)
    span = table.typed(dated).cast(pl.Date).drop_nulls() if dated else None
    schema = json.dumps([[c.name, c.logical_type] for c in columns], separators=(",", ":"))
    view = ProfileView(
        row_count=table.height, column_count=len(columns), exact_duplicate_rows=identical_rows(table),
        schema_fingerprint=hashlib.sha256(schema.encode()).hexdigest(), sample_policy=f"All {plural(table.height, 'row')}",
        grain="declared" if data.event_id_column else "unknown", duplicate_event_rows=repeats, conflicting_event_rows=conflicts,
        labeled_rows=labeled, minority_rows=minority, undeclared_outcome_rows=undeclared_outcomes(table), time_column=dated,
        time_start=span.min().isoformat() if dated else None, time_end=span.max().isoformat() if dated else None, columns=columns,
    )

    decisions, warnings = [], []
    if not data.event_id_column:
        decisions.append(Decision(
            rule_id="PRO-001", subject=ctx.node_id, outcome="grain_unknown",
            reason="No event ID is declared, so Luna does not know what makes a row unique. Identical rows are kept.",
            facts={"identical_rows": view.exact_duplicate_rows},
        ))
    elif conflicts:
        warnings.append(f"{plural(conflicts, 'row')} share an event ID but disagree.")
    for name, count in ambiguous.items():
        warnings.append(f"{plural(count, 'date')} in “{name}” can be read two ways. Declare the date order to use them.")
        decisions.append(Decision(rule_id="PRO-002", subject=name, outcome="flagged",
                                  reason="Some dates can be read as day first or month first.", facts={"ambiguous_rows": count}))
    private = [c.name for c in columns if c.sensitivity != "none"]
    if private:
        decisions.append(Decision(rule_id="PRO-003", subject=ctx.node_id, outcome="values_hidden",
                                  reason="These columns look personal or sensitive, so no values from them are shown.", facts={"columns": private}))
    for name, why in later.items():
        decisions.append(Decision(rule_id="PRO-004", subject=name, outcome="flagged", reason=why))
    checks = [
        Check(rule_id="PRO-002", label="Every date has one meaning", passed=not ambiguous,
              detail=f"{sum(ambiguous.values()):,} can be read two ways."),
    ]
    if result:
        checks.append(Check(rule_id="PRO-005", label="Records that share an event ID agree", passed=not conflicts,
                            detail=f"{repeats:,} exact repeats, {conflicts:,} conflicting rows."))
    metrics: dict[str, int | None] = {
        "rows": table.height, "columns": len(columns), "exact_duplicate_rows": view.exact_duplicate_rows,
        "ambiguous_cells": sum(ambiguous.values()), "invalid_cells": invalid,
    }
    optional = {"duplicate_event_rows": repeats, "conflicting_event_rows": conflicts, "labeled_rows": labeled, "minority_rows": minority}
    metrics.update({k: v for k, v in optional.items() if v is not None})
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.WARN if warnings else StageStatus.PASS,
        outputs=[write_json(ctx, "profile.json", view, ArtifactKind.PROFILE, port="profile")],
        rows=conserved(input=table.height, output=table.height),
        checks=checks, warnings=warnings, decisions=decisions, metrics=metrics,
    )
