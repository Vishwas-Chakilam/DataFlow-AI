"""Turn raw text records into model inputs, driven by feature_spec.json.

Shared by training and by the downloaded model, so both read a raw value the same way.
Uses the standard library and numpy only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np

from . import fields

SPEC_VERSION = "features/1"
MISSING = "__missing__"
WEEKDAYS = np.array(["mon", "tue", "wed", "thu", "fri", "sat", "sun"], dtype=object)
_FLOAT32_MAX = float(np.finfo(np.float32).max)
_NOT_READABLE = (fields.INVALID, fields.AMBIGUOUS)


class Field(NamedTuple):
    values: np.ndarray  # float64 (NaN), datetime64[D] (NaT) or lower-cased text (MISSING)
    status: np.ndarray


def _parse(text: str | None, kind: str, order: str | None) -> tuple[Any, str]:
    if kind == "number":
        number, status = fields.parse_number(text)
        if number is None:
            return np.nan, status
        return (number, status) if abs(number) <= _FLOAT32_MAX else (np.nan, fields.INVALID)
    if kind == "date":
        day, status = fields.parse_date(text, order)
        return np.datetime64(day if day is not None else "NaT", "D"), status
    value, status = fields.parse_category(text)
    return (value.lower() if value is not None else MISSING), status


def parse_column(raw: Sequence[str | None], kind: str, order: str | None = None) -> Field:
    seen = {text: _parse(text, kind, order) for text in set(raw)}
    dtype = {"number": np.float64, "date": "datetime64[D]"}.get(kind, object)
    values = np.empty(len(raw), dtype=dtype)
    status = np.empty(len(raw), dtype=object)
    for i, text in enumerate(raw):
        values[i], status[i] = seen[text]
    return Field(values, status)


def parse_fields(columns: Mapping[str, Sequence[str | None]], spec: Mapping[str, Any]) -> dict[str, Field]:
    return {c["name"]: parse_column(columns[c["name"]], c["kind"], c.get("date_order")) for c in spec["columns"]}


def days_between(later: np.ndarray, earlier: np.ndarray) -> np.ndarray:
    days = (later - earlier).astype("timedelta64[D]")
    return np.where(np.isnat(days), np.nan, days.astype(np.float64))


def _feature(item: Mapping[str, Any], parsed: Mapping[str, Field]) -> np.ndarray:
    values, status = parsed[item["column"]]
    op = item["op"]
    if op == "number":
        low, high = item.get("limits", (None, None))  # grouping only: one extreme value must not form its own group
        return (values if low is None else np.clip(values, low, high)).astype(np.float32)
    if op == "missing_flag":
        return (status != fields.OK).astype(np.float32)
    if op == "days_between":
        return days_between(values, parsed[item["since"]].values).astype(np.float32)
    if op == "category":
        return values
    out = np.full(len(values), MISSING, dtype=object)
    present = ~np.isnat(values)
    days = values[present].astype(np.int64)  # days since 1970-01-01, a Thursday
    if op == "month":
        out[present] = (values[present].astype("datetime64[M]").astype(np.int64) % 12 + 1).astype(str).astype(object)
    elif op == "weekday":
        out[present] = WEEKDAYS[(days + 3) % 7]
    else:
        raise ValueError("feature_spec.json contains an unknown operation")
    return out


def build_inputs(parsed: Mapping[str, Field], spec: Mapping[str, Any]) -> dict[str, np.ndarray]:
    """ONNX inputs by name, each shaped [rows, 1]: float32 or text."""
    return {item["input"]: _feature(item, parsed).reshape(-1, 1) for item in spec["features"]}


def row_notes(parsed: Mapping[str, Field], spec: Mapping[str, Any]) -> list[str]:
    """What each row was missing. Names columns only; never repeats a value."""
    known = {f["column"]: [MISSING, *f["categories"]] for f in spec["features"] if f["op"] == "category"}
    notes: list[list[str]] = [[] for _ in next(iter(parsed.values())).status]
    for name, (values, status) in parsed.items():
        unreadable = np.isin(status, _NOT_READABLE)
        for i in np.flatnonzero(status != fields.OK):
            notes[i].append(f"{name}: {'could not be read' if unreadable[i] else 'missing'}")
        if name in known:
            for i in np.flatnonzero(~np.isin(values, known[name])):
                notes[i].append(f"{name}: unknown category")
    return ["; ".join(items) for items in notes]
