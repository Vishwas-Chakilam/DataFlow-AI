"""Which declared fields may be used, judged on training rows only, and the feature spec built from them."""

from __future__ import annotations

import functools
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

from dataflow_model.features import MISSING, Field, days_between, parse_column
from luna_domain import fields
from luna_domain.contracts import DataContract, Policy, PredictionContract, TaskType
from luna_domain.receipts import Decision

from .prepare import Table

NEAR_PERFECT = 0.98  # ROC AUC, or absolute rank correlation for a numeric outcome
LATER_DATE_LIMIT = 0.80  # stricter for dates that fall after the prediction time
LATER_SHARE = 0.20
MIN_EVIDENCE_ROWS = 50
MONTH_NEEDS_DAYS = 730
MAX_CATEGORIES = 50
FACT_ROWS = 20_000  # training rows examined for columns that are excluded anyway
_LEADING_ZERO = re.compile(r"^\s*0\d+\s*$")


@dataclass
class Selection:
    spec_columns: list[dict[str, Any]] = field(default_factory=list)
    features: list[dict[str, Any]] = field(default_factory=list)
    used: list[str] = field(default_factory=list)
    excluded: list[Decision] = field(default_factory=list)
    notes: list[Decision] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def infer_kind(raw: list[str | None], order: str | None) -> str:
    counts = Counter(t for t in raw if fields.null_status(t) is None)
    total = sum(counts.values())
    if not total:
        return "category"
    share = {
        "number": sum(n for t, n in counts.items() if fields.parse_number(t)[1] == fields.OK) / total,
        "date": sum(n for t, n in counts.items() if fields.parse_date(t, order)[1] in (fields.OK, fields.AMBIGUOUS)) / total,
    }
    codes = sum(n for t, n in counts.items() if _LEADING_ZERO.match(t)) / total
    if share["date"] >= 0.9:
        return "date"
    return "number" if share["number"] >= 0.9 and codes < 0.05 else "category"


def frequent_categories(values: np.ndarray, minimum: int) -> list[str]:
    """Categories common enough to learn from, and to disclose in a downloaded model."""
    counts = Counter(values.tolist())
    common = sorted((v for v, n in counts.items() if v != MISSING and n >= minimum), key=lambda v: (-counts[v], v))
    return sorted(common[:MAX_CATEGORIES])


def _rank_strength(values: np.ndarray, y: np.ndarray, binary: bool, directed: bool = False) -> float:
    present = ~np.isnan(values)
    x, t = values[present], y[present]
    if len(x) < MIN_EVIDENCE_ROWS or len(np.unique(x)) < 2:
        return 0.0
    if binary:
        if min(t.sum(), len(t) - t.sum()) < 10:
            return 0.0
        auc = float(roc_auc_score(t, x))
        return auc if directed else max(auc, 1 - auc)
    if len(np.unique(t)) < 2:
        return 0.0
    rho = float(np.corrcoef(pd.Series(x).rank(), pd.Series(t).rank())[0, 1])
    return rho if directed else abs(rho)


def _category_strength(values: np.ndarray, y: np.ndarray, binary: bool) -> float:
    """Score each fifth of the rows with outcome averages from the rest, so rare values cannot look perfect."""
    codes, _ = pd.factorize(values)
    part = np.random.default_rng(0).permutation(len(y)) % 5
    encoded = np.empty(len(y))
    for p in range(5):
        rest = part != p
        total = np.bincount(codes[rest], y[rest], minlength=codes.max() + 1)
        count = np.bincount(codes[rest], minlength=codes.max() + 1)
        encoded[~rest] = ((total + y[rest].mean()) / (count + 1))[codes[~rest]]
    return _rank_strength(encoded, y, binary, directed=True)


def _per_answer(measure: Callable[[np.ndarray, bool], float], y: np.ndarray, task: TaskType) -> float:
    """With several categories, each one is told apart from the rest, and common ones count more."""
    if task is not TaskType.MULTICLASS:
        return measure(y, task is TaskType.BINARY)
    counts = np.bincount(y.astype(int))
    return float(sum(n * measure((y == c).astype(float), True) for c, n in enumerate(counts)) / len(y))


def separation(parsed: Field, kind: str, since: np.ndarray | None, y: np.ndarray, task: TaskType) -> float:
    """How well this field alone orders the outcome: 0.5 (or 0) is no signal, 1 is perfect."""
    return _per_answer(lambda t, binary: _separation(parsed, kind, since, t, binary), y, task)


def _separation(parsed: Field, kind: str, since: np.ndarray | None, y: np.ndarray, binary: bool) -> float:
    strengths = [_rank_strength((parsed.status != fields.OK).astype(float), y, binary)]
    if kind == "number":
        strengths.append(_rank_strength(parsed.values, y, binary))
    elif kind == "date":
        if since is not None:
            strengths.append(_rank_strength(days_between(parsed.values, since), y, binary))
    else:
        strengths.append(_category_strength(parsed.values, y, binary))
    return max(strengths)


def _later_share(values: np.ndarray, since: np.ndarray) -> float:
    days = days_between(values, since)
    days = days[~np.isnan(days)]
    return float((days > 0).mean()) if len(days) else 0.0


def _is_identifier(parsed: Field, kind: str) -> tuple[bool, float]:
    present = parsed.values[parsed.status == fields.OK]
    if len(present) < MIN_EVIDENCE_ROWS or kind == "date":
        return False, 0.0
    distinct = len(np.unique(present)) if kind == "number" else len(set(present))
    share = distinct / len(present)
    if kind == "category":
        return share > 0.5, share
    # Unique whole numbers packed into a narrow range are serial numbers, not measurements.
    whole = np.all(present == np.floor(present))
    return bool(whole and share >= 0.99 and np.ptp(present) <= 3 * len(present)), share


def select_features(table: Table, train_rows: np.ndarray, y: np.ndarray | None, data: DataContract, contract: PredictionContract,
                    policy: Policy, task: TaskType) -> Selection:
    """`y` is None for goals without an outcome, where nothing can leak."""
    out = Selection()
    clock = contract.prediction_time_column
    group = contract.group_column
    order = data.date_order

    def exclude(rule: str, column: str, reason: str, **facts) -> None:
        out.excluded.append(Decision(rule_id=rule, subject=column, outcome="excluded", reason=reason, facts=facts))

    since = parse_column(table.raw(clock, train_rows), "date", order.get(clock)) if clock else None
    moment = since.values if since is not None else None
    parsed: dict[str, Field] = {}
    kinds: dict[str, str] = {}
    strength: dict[str, float] = {}
    later: dict[str, float] = {}

    for column in contract.feature_columns:
        if column == group:
            exclude("FEAT-004", column, "It keeps related rows together when splitting, so it is not a model input.")
            continue
        if column in (data.event_id_column, data.order_column) and column != clock:
            exclude("FEAT-001", column, "It identifies or orders records and does not carry over to new rows.")
            continue
        raw = table.raw(column, train_rows)
        kind = "date" if column == clock else infer_kind(raw, order.get(column))
        item = since if since is not None and column == clock else parse_column(raw, kind, order.get(column))
        states = set(item.values[item.status == fields.OK].tolist())
        distinct = len(states) + bool((item.status != fields.OK).any())
        identifier, unique_share = _is_identifier(item, kind)
        if distinct < 2:
            exclude("FEAT-002", column, "It has the same value in every training row.", distinct_values=distinct)
        elif identifier:
            exclude("FEAT-001", column, "Its values are almost all different, so it looks like an identifier or free text.",
                    distinct_share=round(unique_share, 3))
        elif kind == "category" and not frequent_categories(item.values, policy.min_group_size):
            exclude("FEAT-003", column, f"No value appears in at least {policy.min_group_size} training rows.",
                    distinct_values=len(states))
        else:
            if y is None and kind == "date":
                exclude("FEAT-007", column, "Dates would sort records by when they happened, not by what they are like.")
                continue
            parsed[column], kinds[column] = item, kind
            if y is not None and column != clock:
                strength[column] = separation(item, kind, moment, y, task)
                if kind == "date":
                    later[column] = _later_share(item.values, moment) if moment is not None else 0.0

    def leak(column: str, score: float, **extra) -> None:
        facts = {"separation": round(score, 3), "rows_checked": len(train_rows), **extra}
        if column in later:
            facts["share_after_prediction_time"] = round(later[column], 3)
        if score >= NEAR_PERFECT:
            exclude("LEAK-002", column, "On its own it almost perfectly gives away the outcome, so it was probably recorded afterwards.", **facts)
        else:
            exclude("LEAK-003", column, "It falls after the prediction time and closely follows the outcome, so it was probably recorded afterwards.", **facts)
        for store in (parsed, kinds, strength, later):
            store.pop(column, None)

    if y is None:
        if parsed:
            _build_spec(out, table, train_rows, parsed, kinds, since, data, contract, policy)
        return out
    for column, score in list(strength.items()):
        if score >= NEAR_PERFECT or (later.get(column, 0) >= LATER_SHARE and score >= LATER_DATE_LIMIT):
            leak(column, score)
    # Two harmless-looking dates can reveal the outcome together, e.g. closed date minus due date.
    pairs = {
        (a, b): _per_answer(functools.partial(_rank_strength, days_between(parsed[a].values, parsed[b].values)), y, task)
        for a, b in combinations([c for c in later if c in parsed], 2)
    }
    for (a, b), score in sorted(pairs.items(), key=lambda p: (-p[1], p[0])):
        if score >= NEAR_PERFECT and a in parsed and b in parsed:
            suspect, other = (a, b) if strength[a] >= strength[b] else (b, a)
            leak(suspect, score, compared_with=other)

    _record_undeclared(table, train_rows, y, data, contract, moment, task, exclude)
    if parsed:
        _build_spec(out, table, train_rows, parsed, kinds, since, data, contract, policy)
    return out


def _record_undeclared(table, train_rows, y, data, contract, since, task, exclude) -> None:
    """Explain every other column. These are never candidates; the facts help a reader see why."""
    declared = {*contract.feature_columns, contract.target_column, contract.prediction_time_column}
    sample = slice(None) if len(train_rows) <= FACT_ROWS else np.random.default_rng(0).permutation(len(train_rows))[:FACT_ROWS]
    rows, y, since = train_rows[sample], y[sample], since[sample] if since is not None else None
    for column in table.columns:
        if column in declared:
            continue
        if column == contract.group_column:
            exclude("FEAT-004", column, "It keeps related rows together when splitting, so it is not a model input.")
            continue
        if column in (data.event_id_column, data.order_column):
            exclude("FEAT-001", column, "It identifies or orders records and does not carry over to new rows.")
            continue
        raw = table.raw(column, rows)
        kind = infer_kind(raw, data.date_order.get(column))
        parsed = parse_column(raw, kind, data.date_order.get(column))
        facts: dict[str, Any] = {"separation": round(separation(parsed, kind, since, y, task), 3), "rows_checked": len(rows)}
        if kind == "date" and since is not None:
            facts["share_after_prediction_time"] = round(_later_share(parsed.values, since), 3)
        exclude("LEAK-001", column, "It was not declared as known at prediction time.", **facts)


def _build_spec(out: Selection, table: Table, train_rows, parsed, kinds, since: Field | None, data, contract, policy) -> None:
    clock = contract.prediction_time_column
    dates = [since] if since is not None else [parsed[c] for c in parsed if kinds[c] == "date"][:1]
    readable = dates[0].values[~np.isnat(dates[0].values)] if dates else np.array([])
    span = int((readable.max() - readable.min()).astype(int)) if len(readable) else 0

    def add(column: str, name: str, op: str, missing: str, **extra) -> None:
        kind = "text" if op in ("category", "month", "weekday") else "float32"
        out.features.append({"input": f"f{len(out.features)}", "name": name, "op": op, "column": column, "type": kind, "missing": missing, **extra})

    needs_clock = False
    for column, item in parsed.items():
        kind = kinds[column]
        out.used.append(column)
        if kind == "number":
            add(column, column, "number", "median of training rows", unit=data.units.get(column))
        elif kind == "category":
            add(column, column, "category", f"its own category, {MISSING}")
        else:
            if clock and column != clock and len(readable):
                needs_clock = True
                add(column, f"{column} - {clock}", "days_between", "median of training rows", since=clock, unit="days")
            add(column, f"{column} weekday", "weekday", f"its own category, {MISSING}")
            if span >= MONTH_NEEDS_DAYS:
                add(column, f"{column} month", "month", f"its own category, {MISSING}")
            else:
                out.notes.append(Decision(
                    rule_id="FEAT-005", subject=column, outcome="month not used",
                    reason="Training covers less than two years, so a month effect could not be told apart from a trend.",
                    facts={"training_days": span},
                ))
        if kind != "category" and (item.status != fields.OK).sum() >= policy.min_group_size:
            add(column, f"{column} is missing", "missing_flag", "1 when missing or unreadable, otherwise 0")

    for column in [*parsed, *([clock] if needs_clock and clock not in parsed else [])]:
        kind = kinds.get(column, "date")
        out.spec_columns.append({
            "name": column, "kind": kind, "unit": data.units.get(column),
            "date_order": data.date_order.get(column) if kind == "date" else None,
        })
        if kind != "date":
            continue
        unclear = parsed.get(column, since).status == fields.AMBIGUOUS
        if unclear.any():
            read_earlier = int((table.status(column, train_rows)[unclear] == fields.OK).sum())
            out.notes.append(Decision(
                rule_id="FEAT-006", subject=column, outcome="treated as missing",
                reason="These dates could be read two ways. Declare the day and month order in the data contract to use them.",
                facts={"rows": int(unclear.sum()), "read_by_an_earlier_stage": read_earlier},
            ))
            out.warnings.append(f"{int(unclear.sum()):,} dates in {column} could be read two ways and count as missing.")
