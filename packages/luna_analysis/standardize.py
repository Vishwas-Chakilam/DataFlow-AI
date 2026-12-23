"""Turn source text into typed values, keeping the source text and a status beside every value."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any

import polars as pl

from luna_domain import fields
from luna_domain.contracts import Sensitivity
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, StageStatus
from luna_domain.views import CellChange, CleaningView, RuleCount

from .common import (
    DTYPES,
    GROUPING,
    NUMERIC,
    RAW,
    ROW,
    STATUS,
    PartWriter,
    Table,
    conserved,
    job,
    plural,
    table_metadata,
    table_output,
    write_json,
)

LABELS = {
    "STD-001": "Read as numbers", "STD-002": "Read as dates", "STD-003": "Read as timestamps in UTC",
    "STD-004": "Extra spaces removed", "STD-005": "Capital letters made consistent",
    "STD-006": "Missing-value markers recognized", "STD-007": "Values that do not fit the column",
    "STD-008": "Dates that can be read two ways", "STD-009": "Spaces trimmed", "STD-010": "Declared date order used",
}
STATUS_RULES = {fields.UNKNOWN: "STD-006", fields.INAPPLICABLE: "STD-006", fields.INVALID: "STD-007", fields.AMBIGUOUS: "STD-008"}
EXAMPLES_PER_RULE = 3
MAX_EXAMPLES = 60
MAX_EXAMPLE_CHARS = 200


def _shown(value: Any) -> str | None:
    if value is None:
        return None
    return (value.isoformat() if hasattr(value, "isoformat") else str(value))[:MAX_EXAMPLE_CHARS]


class _Column:
    """Parses one column chunk by chunk and tallies which rules changed it."""

    def __init__(self, table: Table, name: str, parse_types: bool, trim: bool):
        self.name, self.logical_type = name, table.type(name)
        self.trim, self.convert = trim, parse_types
        self.order = table.date_order.get(name) if self.logical_type == "date" else None
        self.source = name + RAW if name + RAW in table.schema else name
        self.parse = table.parser(name)
        self.dtype = DTYPES.get(self.logical_type, pl.String()) if parse_types else pl.String()
        self.private = table.is_private(name)
        self.statuses: Counter[str] = Counter()
        self.rules: Counter[str] = Counter()
        self.examples: dict[str, list[CellChange]] = {}

    def _value(self, text: str, typed: Any, status: str) -> tuple[Any, str | None]:
        """(value to store, rule that explains the change)."""
        if self.convert and self.logical_type in DTYPES:
            if status != fields.OK:
                return None, STATUS_RULES.get(status)
            if self.logical_type in NUMERIC:
                return typed, "STD-001"
            if self.logical_type == "datetime":
                return typed, "STD-003"
            declared = self.order and fields.parse_date(text)[1] == fields.AMBIGUOUS
            return typed, "STD-010" if declared else "STD-002"
        plain = text.strip() if self.trim else text
        if self.convert and self.trim and self.logical_type in GROUPING:
            if status != fields.OK:
                return None, STATUS_RULES.get(status)
            collapsed = " ".join(text.split())
            return typed, "STD-005" if typed != collapsed else "STD-004" if collapsed != text else None
        rule = STATUS_RULES.get(status) or ("STD-009" if plain != text and plain else None)
        return (plain if plain.strip() else None), rule

    def convert_chunk(self, frame: pl.DataFrame) -> list[pl.Series]:
        raw = frame[self.source].cast(pl.String).fill_null("").alias(self.name)
        counts = raw.value_counts()
        texts = counts[self.name]
        values, statuses = [], []
        for text, count in counts.iter_rows():
            typed, status = self.parse(text)
            value, rule = self._value(text, typed, status)
            values.append(value)
            statuses.append(status)
            self.statuses[status] += count
            if rule:
                self.rules[rule] += count
                if self._worth_showing(rule, text, value):
                    row = frame[ROW][int((raw == text).arg_max() or 0)]
                    self.examples.setdefault(rule, []).append(CellChange(
                        row=row, column=self.name, rule_id=rule,
                        before=None if self.private else _shown(text), after=None if self.private else _shown(value),
                    ))
        return [
            raw.replace_strict(texts, pl.Series(values, dtype=self.dtype), return_dtype=self.dtype).alias(self.name),
            raw.alias(self.name + RAW),
            raw.replace_strict(texts, pl.Series(statuses, dtype=pl.String), return_dtype=pl.String).alias(self.name + STATUS),
        ]

    def _worth_showing(self, rule: str, text: str, value: Any) -> bool:
        if len(self.examples.get(rule, ())) >= EXAMPLES_PER_RULE:
            return False
        if rule == "STD-001":
            return re.fullmatch(r"[+-]?\d+(\.\d+)?", text) is None
        if rule == "STD-003" and isinstance(value, datetime):
            return text.removesuffix("Z").replace(" ", "T") != value.isoformat()
        return rule != "STD-002" or text != _shown(value)


@job
def run(ctx: JobContext) -> JobResult:
    table = Table(ctx)
    orders: dict[str, str] = ctx.params["date_order"]
    table.require(*orders)
    table.date_order.update(orders)
    ctx.progress(0.02, "reading_types")
    columns = [_Column(table, c, ctx.params["parse_types"], ctx.params["trim_text"]) for c in table.columns]
    ctx.progress(0.3, "converting_values")
    names = [part for c in columns for part in (c.name, c.name + RAW, c.name + STATUS)] + [ROW]
    done = 0
    with PartWriter(ctx) as writer:
        for frame in table.chunks([c.source for c in columns] + [ROW]):
            writer.write(pl.DataFrame([s for c in columns for s in c.convert_chunk(frame)] + [frame[ROW]]))
            done += frame.height
            ctx.progress(0.3 + 0.55 * done / max(1, table.height), "converting_values")
        ctx.progress(0.86, "writing_table")
        metadata = table_metadata({c.name: c.logical_type for c in columns}, table.date_order)
        writer.finish(ctx.out_dir / "table.parquet", names, metadata)

    rows = conserved(input=table.height, output=done)
    rules = [RuleCount(rule_id=r, label=LABELS[r], column=c.name, affected=n, denominator=done)
             for c in columns for r, n in sorted(c.rules.items())]
    # one example per rule and column first, so a wide table still shows variety
    by_turn = [e for turn in range(EXAMPLES_PER_RULE) for c in columns for shown in c.examples.values() for e in shown[turn : turn + 1]]
    view = CleaningView(stage="standardize", rows=rows, rules=rules, examples=by_turn[:MAX_EXAMPLES])

    warnings, decisions = [], []
    for c in columns:
        ambiguous, invalid = c.statuses[fields.AMBIGUOUS], c.statuses[fields.INVALID]
        if ambiguous:
            warnings.append(f"{plural(ambiguous, 'date')} in “{c.name}” can be read two ways. Declare the date order to use them.")
            decisions.append(Decision(
                rule_id="STD-008", subject=c.name, outcome="flagged",
                reason="Some dates can be read as day first or month first. They were left empty, not guessed.",
                facts={"ambiguous_rows": ambiguous, "rows": done},
            ))
        if invalid:
            warnings.append(f"{plural(invalid, 'value')} in “{c.name}” did not fit the column type and {'was' if invalid == 1 else 'were'} left empty.")
        if c.rules["STD-010"]:
            decisions.append(Decision(
                rule_id="STD-010", subject=c.name, outcome="order_applied",
                reason=f"Dates that can be read two ways were read as {str(c.order).replace('_', ' ')}, as declared.",
                facts={"rows": c.rules["STD-010"]},
            ))
    totals = sum((c.statuses for c in columns), Counter())
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.WARN if warnings else StageStatus.PASS,
        outputs=[
            table_output(),
            write_json(ctx, "cleaning_standardize.json", view, ArtifactKind.CLEANING, sensitivity=Sensitivity.RESTRICTED),
        ],
        rows=rows,
        checks=[
            Check(rule_id="STD-007", label="Every value fits its column type", passed=not totals[fields.INVALID],
                  detail=f"{totals[fields.INVALID]:,} do not fit."),
            Check(rule_id="STD-008", label="Every date has one meaning", passed=not totals[fields.AMBIGUOUS],
                  detail=f"{totals[fields.AMBIGUOUS]:,} can be read two ways."),
        ],
        warnings=warnings, decisions=decisions,
        metrics={"rows": done, "columns": len(columns), "invalid_cells": totals[fields.INVALID],
                 "ambiguous_cells": totals[fields.AMBIGUOUS], "missing_cells": sum(totals[s] for s in (fields.ABSENT, fields.UNKNOWN, fields.INAPPLICABLE))},
    )
