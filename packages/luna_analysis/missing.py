"""Measure gaps by cause and check model fields against the limit. Nothing is filled in here."""

from __future__ import annotations

import shutil

import polars as pl

from luna_domain import fields
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import MissingByGroup, MissingColumn, MissingnessView

from .common import (
    GROUPING,
    NUMERIC,
    TEMPORAL,
    Table,
    conserved,
    job,
    label_counts,
    period_label,
    period_unit,
    table_output,
    time_column,
    write_json,
)

NO_DATE = "No usable date"


def _groups(table: Table) -> tuple[str | None, str | None, pl.DataFrame | None]:
    """(source column, label, frame with `group` per row and its sort `position`): periods if dated, else a small category."""
    column = time_column(table)
    if column:
        dates = table.typed(column).cast(pl.Date)
        start, end = dates.min(), dates.max()
        interval, word = period_unit(start, end)
        periods = dates.dt.truncate(interval)
        names = {p: period_label(p, word) for p in periods.unique().drop_nulls().to_list()}
        frame = pl.DataFrame({"position": periods}).with_columns(
            group=pl.col("position").replace_strict(names, default=NO_DATE, return_dtype=pl.String))
        return column, f"{word.capitalize()} of {column}", frame
    contract = table.ctx.prediction_contract
    best, best_missing = None, table.height + 1
    for name in table.columns:
        if (contract and name == contract.target_column) or table.type(name) not in GROUPING or table.is_private(name):
            continue
        values = table.typed(name)
        if 2 <= values.drop_nulls().n_unique() <= 12 and values.null_count() < best_missing:
            best, best_missing = name, values.null_count()
    if best is None:
        return None, None, None
    values = table.typed(best)
    return best, best, pl.DataFrame({"position": values, "group": values.fill_null(f"No {best} given")})


def _treatment(table: Table, column: str, gaps: int) -> str:
    contract = table.ctx.prediction_contract
    if contract and column == contract.target_column:
        return "Rows without an outcome are left out of training only"
    if not contract or column not in contract.feature_columns:
        return "Left as it is"
    if table.type(column) in NUMERIC:
        text = "In training only: filled with the typical value (median) of the training rows, and marked as missing"
    elif table.type(column) in TEMPORAL:
        text = "In training only: filled with the typical value (median) of the training rows; a missing weekday is its own group"
    else:
        text = "In training only: “missing” is its own group"
    return text if gaps else f"No gaps now. New gaps: {text[0].lower()}{text[1:]}"


@job
def run(ctx: JobContext) -> JobResult:
    table, contract = Table(ctx), ctx.prediction_contract
    model_fields = set(contract.feature_columns) if contract else set()
    table.require(*sorted(model_fields), contract.target_column if contract else None)
    limit = ctx.params["max_missing_fraction"]
    ctx.progress(0.1, "measuring_gaps")
    group_column, group_label, groups = _groups(table)
    smallest = ctx.policy.min_group_size

    columns: list[MissingColumn] = []
    over_model: list[tuple[MissingColumn, float]] = []
    over_other: list[str] = []
    for index, name in enumerate(table.columns):
        status = table.status(name)
        counts = dict(status.value_counts().iter_rows())
        by = {s: counts.get(s, 0) for s in fields.STATUSES}
        gaps = by[fields.ABSENT] + by[fields.UNKNOWN] + by[fields.INVALID] + by[fields.AMBIGUOUS]
        denominator = table.height - by[fields.INAPPLICABLE]
        fraction = gaps / denominator if denominator else 0.0
        by_group: list[MissingByGroup] = []
        if groups is not None and gaps and name != group_column:
            tally = groups.with_columns(gap=~status.is_in([fields.OK, fields.INAPPLICABLE]), counted=status != fields.INAPPLICABLE)
            tally = tally.group_by("position", "group").agg(pl.col("gap").sum(), pl.col("counted").sum())
            tally = tally.filter(pl.col("counted") >= smallest).sort("position", nulls_last=True)
            by_group = [MissingByGroup(group=g, missing=m, total=n) for _, g, m, n in tally.iter_rows()]
        entry = MissingColumn(
            column=name, **{s: by[s] for s in fields.STATUSES if s != fields.OK}, total=table.height, denominator=denominator,
            is_model_field=name in model_fields, exceeds_policy=fraction > limit, by_group=by_group,
            group_label=group_label if by_group else None, treatment=_treatment(table, name, gaps),
        )
        columns.append(entry)
        if entry.exceeds_policy:
            if entry.is_model_field:
                over_model.append((entry, fraction))
            else:
                over_other.append(name)
        ctx.progress(0.1 + 0.8 * (index + 1) / len(table.columns), "measuring_gaps")

    review = ctx.params["on_exceed"] == "review"
    decisions = [
        Decision(
            rule_id="MISS-001", subject=c.column, outcome="review" if review else "continue_with_warning",
            reason=f"{fraction:.0%} of usable rows have no value for this model field. The limit is {limit:.0%}.",
            facts={"missing_fraction": round(fraction, 4), "limit": limit, "missing_rows": c.denominator - _observed(c),
                   "rows": c.denominator, "inapplicable_rows": c.inapplicable},
        )
        for c, fraction in over_model
    ]
    warnings = [f"“{c.column}” is a model field and {fraction:.0%} of its values are missing." for c, fraction in over_model]
    if over_other:
        shown = ", ".join(f"“{n}”" for n in over_other[:5]) + (f" and {len(over_other) - 5} more" if len(over_other) > 5 else "")
        warnings.append(f"Over the {limit:.0%} missing-value limit, but not used by a model: {shown}.")
        decisions.append(Decision(
            rule_id="MISS-002", subject=ctx.node_id, outcome="noted",
            reason="These columns have more missing values than the limit. No model uses them, so the run continues.",
            facts={"columns": over_other},
        ))

    metrics: dict[str, int | float] = {
        "rows": table.height, "columns_over_limit": len(over_model) + len(over_other), "model_fields_over_limit": len(over_model),
    }
    if contract:
        metrics["max_model_field_missing_fraction"] = round(max((_fraction(c) for c in columns if c.is_model_field), default=0.0), 6)
        labeled, minority = label_counts(table)
        metrics["labeled_rows"] = labeled
        if minority is not None:
            metrics["minority_rows"] = minority

    shutil.copyfile(table.path, ctx.out_dir / "table.parquet")
    view = MissingnessView(row_count=table.height, policy_limit=limit, columns=columns)
    status = StageStatus.WARN if warnings else StageStatus.PASS
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.REVIEW if over_model and review else status,
        outputs=[table_output(), write_json(ctx, "missingness.json", view, ArtifactKind.MISSINGNESS)],
        rows=conserved(input=table.height, output=table.height),
        checks=[
            Check(rule_id="MISS-001", label="Model fields are within the missing-value limit", passed=not over_model,
                  detail=f"{len(over_model)} of {len(model_fields)} over {limit:.0%}."),
            Check(rule_id="MISS-003", label="Observed values are unchanged", passed=True, detail="No values were filled in."),
        ],
        warnings=warnings, decisions=decisions, metrics=metrics,
    )


def _observed(c: MissingColumn) -> int:
    return c.denominator - (c.absent + c.unknown + c.invalid + c.ambiguous)


def _fraction(c: MissingColumn) -> float:
    return 1 - _observed(c) / c.denominator if c.denominator else 0.0
