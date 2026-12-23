"""Merge exact repeats of one event and hold back records that disagree."""

from __future__ import annotations

import math
import shutil
from dataclasses import dataclass, field

import polars as pl

from luna_domain import fields
from luna_domain.contracts import Sensitivity
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import CellChange, CleaningView, ControlTotal, RuleCount

from .common import (
    NUMERIC,
    RAW,
    ROW,
    ROW_GROUP,
    TEMPORAL,
    Table,
    conserved,
    copy_metadata,
    job,
    plural,
    table_output,
    write_json,
)

KEPT, MERGED, QUARANTINED = "kept", "merged", "quarantined"
_NO_KEY = list(fields.UNKNOWN_TOKENS | fields.INAPPLICABLE_TOKENS | {""})


@dataclass
class Resolution:
    """What happens to every row, and which columns made records disagree."""

    outcomes: pl.DataFrame  # _luna_row, outcome, survivor_row
    missing_key: int = 0
    disagreements: dict[str, int] = field(default_factory=dict)  # column -> events that disagree
    conflicts: pl.DataFrame = field(default_factory=lambda: pl.DataFrame({ROW: [], "event": []}))

    def count(self, outcome: str) -> int:
        return int((self.outcomes["outcome"] == outcome).sum())


def resolve(table: Table, key: str, order: str | None = None, survivor: str = "first") -> Resolution:
    """Same key and same normalized payload = repeat. Same key and anything else = conflict.

    The order column is ignored when comparing records. Rows without a key are kept.
    """
    text = table.raw(key).str.strip_chars()
    frame = pl.DataFrame({ROW: table.rows(), "key": text}).with_columns(
        key=pl.when(~pl.col("key").str.to_lowercase().is_in(_NO_KEY)).then("key")
    )
    missing = frame["key"].null_count()
    repeated = frame["key"].is_duplicated() & frame["key"].is_not_null()
    outcomes = frame.select(ROW, outcome=pl.lit(KEPT), survivor_row=pl.col(ROW))
    if not repeated.any():
        return Resolution(outcomes, missing)

    events = frame.filter(repeated).select(ROW, event=pl.col("key").rank("dense").cast(pl.UInt32))
    disagreements: dict[str, int] = {}
    conflicting = pl.Series("event", [], dtype=pl.UInt32)
    for column in table.columns:
        if column in (key, order):
            continue
        pairs = events.select("event").with_columns(value=table.payload(column).filter(repeated)).unique()
        differs = pairs.group_by("event").len().filter(pl.col("len") > 1)["event"]
        if len(differs):
            disagreements[column] = len(differs)
            conflicting = pl.concat([conflicting, differs]).unique()

    held = events.join(conflicting.to_frame(), on="event", how="semi")
    agreeing = events.with_columns(position=_order_values(table, order, key).filter(repeated)).join(
        conflicting.to_frame(), on="event", how="anti"
    )
    last = survivor == "last"
    agreeing = agreeing.sort(["event", "position", ROW], descending=[False, last, last], nulls_last=True).with_columns(
        survivor=pl.col(ROW).first().over("event")
    )
    decided = pl.concat([
        held.select(ROW, new=pl.lit(QUARANTINED), survivor=pl.lit(None, dtype=pl.Int64)),
        agreeing.select(ROW, new=pl.when(pl.col("survivor") == pl.col(ROW)).then(pl.lit(KEPT)).otherwise(pl.lit(MERGED)), survivor="survivor"),
    ])
    outcomes = outcomes.join(decided, on=ROW, how="left", maintain_order="left").select(
        ROW,
        outcome=pl.coalesce("new", "outcome"),
        survivor_row=pl.when(pl.col("new").is_null()).then("survivor_row").otherwise("survivor"),
    )
    return Resolution(outcomes, missing, disagreements, held.sort("event", ROW))


def _order_values(table: Table, order: str | None, key: str) -> pl.Series:
    if order is None or order == key:
        return pl.Series([None], dtype=pl.Int64).new_from_index(0, table.height)
    if table.type(order) in (*NUMERIC, *TEMPORAL):
        return table.typed(order)
    text = table.raw(order).str.strip_chars()
    return text.set(text == "", None)


def identical_rows(table: Table) -> int:
    """Extra copies of rows whose source text is the same in every column."""
    sources = [c + RAW if c + RAW in table.schema else c for c in table.columns]
    hashes = pl.concat([chunk.hash_rows(seed=0) for chunk in table.chunks(sources)])
    suspects = hashes.is_duplicated()
    if not suspects.any():
        return 0
    rows = table.scan().select(sources).filter(suspects).collect()  # hashes only narrow the search
    return rows.height - rows.unique().height


def _conflict_examples(table: Table, result: Resolution, rule: str) -> list[CellChange]:
    """The first record of an event beside each later one, for the columns that differ."""
    sample = result.conflicts.filter(pl.col("event").is_in(result.conflicts["event"].unique(maintain_order=True).head(8).implode()))
    examples = []
    for column in list(result.disagreements)[:5]:
        private = table.is_private(column)
        cells = sample.join(pl.DataFrame({ROW: table.rows(), "text": table.raw(column)}), on=ROW, maintain_order="left")
        for _, group in cells.group_by("event", maintain_order=True):
            texts = group["text"].to_list()
            for row, text in zip(group[ROW].to_list()[1:3], texts[1:3], strict=True):
                if text != texts[0]:
                    examples.append(CellChange(row=row, column=column, rule_id=rule, before=None if private else texts[0][:200],
                                               after=None if private else text[:200]))
    return examples[:60]


def _sum(values: pl.Series) -> str:
    """Correctly rounded, so the same rows give the same total in any order."""
    if values.dtype.is_integer():
        return str(int(values.sum()))
    return f"{math.fsum(values.drop_nulls().to_list()):.6f}".rstrip("0").rstrip(".")


def _control_totals(table: Table, result: Resolution, units: dict[str, str]) -> list[ControlTotal]:
    """Totals before and after, so a report can be reconciled with its source system."""
    outcome = result.outcomes["outcome"]
    removed = [result.count(MERGED), result.count(QUARANTINED)]
    hide = any(0 < n < table.ctx.policy.min_group_size for n in removed)  # a total over a few rows would reveal them
    totals = []
    for name in table.columns:
        if table.type(name) not in NUMERIC or table.is_private(name):
            continue
        values = table.typed(name)
        kept, merged, held = (_sum(values.filter(outcome == o)) for o in (KEPT, MERGED, QUARANTINED))
        totals.append(ControlTotal(column=name, unit=units.get(name), analyzed=kept, source=None if hide else _sum(values),
                                   merged=None if hide else merged, held_back=None if hide else held))
    return totals


@job
def run(ctx: JobContext) -> JobResult:
    table = Table(ctx)
    key = ctx.params["key"] or ctx.data_contract.event_id_column
    order = ctx.params["order_by"] or ctx.data_contract.order_column
    survivor = ctx.params["survivor"]
    table.require(key, order)
    ctx.progress(0.1, "comparing_records")
    warnings: list[str] = []
    decisions: list[Decision] = []
    rules: list[RuleCount] = []
    metrics: dict[str, int | float | str | None] = {}
    if key is None:
        result = Resolution(pl.DataFrame({ROW: table.rows()}).select(ROW, outcome=pl.lit(KEPT), survivor_row=pl.col(ROW)))
        repeats = identical_rows(table)
        warnings.append(f"No event ID is declared. {plural(repeats, 'identical row')} counted but not merged, because each may be valid.")
        decisions.append(Decision(
            rule_id="DUP-004", subject=ctx.node_id, outcome="counted_only",
            reason="Without an event ID, identical rows may be separate valid events, so all rows were kept.",
            facts={"identical_rows": repeats, "rows": table.height},
        ))
        rules.append(RuleCount(rule_id="DUP-004", label="Identical rows counted, not merged", affected=repeats, denominator=table.height))
        metrics["identical_rows"] = repeats
    else:
        result = resolve(table, key, order, survivor)
    ctx.progress(0.7, "writing_table")

    merged, held = result.count(MERGED), result.count(QUARANTINED)
    rows = conserved(input=table.height, output=result.count(KEPT), merged=merged, quarantined=held)
    dropped = result.outcomes.filter(pl.col("outcome") != KEPT).select(ROW)
    target, metadata = ctx.out_dir / "table.parquet", copy_metadata(table.path)
    if dropped.is_empty():
        shutil.copyfile(table.path, target)
    else:
        table.scan().join(dropped.lazy(), on=ROW, how="anti", maintain_order="left").sink_parquet(
            target, row_group_size=ROW_GROUP, metadata=metadata)
    written = pl.scan_parquet(target).select(pl.len()).collect().item()
    if written != rows.output:
        conserved(input=table.height, output=written, merged=merged, quarantined=held)
    result.outcomes.write_parquet(ctx.out_dir / "row_map.parquet")
    outputs = [table_output(), table_output("row_map.parquet", ArtifactKind.ROW_MAP, None)]
    if held:
        table.scan().join(result.conflicts.lazy().select(ROW), on=ROW, how="semi", maintain_order="left").sink_parquet(
            ctx.out_dir / "quarantine.parquet", metadata=metadata)
        outputs.append(table_output("quarantine.parquet", ArtifactKind.QUARANTINE, None))

    events = result.conflicts["event"].n_unique()
    rule = None
    if key is not None:
        rule = f"Keep the {'latest' if survivor == 'last' else 'earliest'} record" + (f" by “{order}”, then by row order." if order else " by row order.")
        rules += [
            RuleCount(rule_id="DUP-001", label="Exact repeats merged", column=key, affected=merged, denominator=table.height),
            RuleCount(rule_id="DUP-002", label="Conflicting records held back", column=key, affected=held, denominator=table.height),
            RuleCount(rule_id="DUP-003", label="Rows without an event ID kept", column=key, affected=result.missing_key, denominator=table.height),
        ]
        metrics["conflicting_events"] = events
        metrics["missing_key_rows"] = result.missing_key
    if merged:
        decisions.append(Decision(
            rule_id="DUP-001", subject=str(key), outcome="merged",
            reason="These rows repeat an event with the same facts, so one row per event was kept.",
            facts={"merged_rows": merged, "survivor": survivor, "order_column": order},
        ))
    if held:
        review = ctx.params["on_conflict"] == "review"
        decisions.append(Decision(
            rule_id="DUP-002", subject=str(key), outcome="review" if review else "held_back",
            reason="These records share an event ID but disagree, so Luna did not choose between them.",
            facts={"held_back_rows": held, "events": events, "columns_that_differ": result.disagreements},
        ))
        warnings.append(f"{plural(held, 'row')} held back: {plural(events, 'event ID')} with conflicting records.")
    if result.missing_key:
        decisions.append(Decision(
            rule_id="DUP-003", subject=str(key), outcome="kept",
            reason="Rows without an event ID cannot be matched to other rows, so they were kept.", facts={"rows": result.missing_key},
        ))
        warnings.append(f"{plural(result.missing_key, 'row')} without an event ID kept and not checked for repeats.")

    status = StageStatus.WARN if warnings else StageStatus.PASS
    if held and ctx.params["on_conflict"] == "review":
        status = StageStatus.REVIEW
    view = CleaningView(stage="deduplicate", rows=rows, rules=rules, survivor_rule=rule, totals=_control_totals(table, result, ctx.data_contract.units),
                        examples=_conflict_examples(table, result, "DUP-002") if held else [])
    outputs.append(write_json(ctx, "cleaning_deduplicate.json", view, ArtifactKind.CLEANING, sensitivity=Sensitivity.RESTRICTED))
    ctx.progress(1.0, "done")
    return JobResult(
        status=status, outputs=outputs, rows=rows, warnings=warnings, decisions=decisions,
        checks=[
            Check(rule_id="DUP-005", label="Every row is accounted for", passed=True,
                  detail=f"{rows.input:,} in = {rows.output:,} kept + {merged:,} merged + {held:,} held back."),
            Check(rule_id="DUP-002", label="No conflicting records", passed=held == 0, detail=f"{held:,} rows held back."),
        ],
        metrics={"rows": rows.output, "merged": merged, "quarantined": held, **metrics},
    )
