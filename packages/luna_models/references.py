"""Reference rows for the parity check, and the synthetic example shipped in the bundle."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

import numpy as np

from dataflow_model.features import MISSING, Field, days_between

MAX_REFERENCE_ROWS = 200
UNSEEN = "zz-unseen-category"
EXAMPLE_DATE = date(2026, 1, 15)
Columns = dict[str, list[str | None]]


def reference_cases(spec: Mapping[str, Any], held: Columns, seed: int) -> list[tuple[str, Columns]]:
    """Held-out rows, the same rows with unknown categories or gaps, and rows with nothing filled in."""
    total = len(next(iter(held.values())))
    pick = np.sort(np.random.default_rng(seed).permutation(total)[:MAX_REFERENCE_ROWS])
    sample = {c: [values[i] for i in pick] for c, values in held.items()}
    kinds = {c["name"]: c["kind"] for c in spec["columns"]}
    names = list(sample)
    gaps = {c: [None if i % len(names) == j else v for i, v in enumerate(sample[c])] for j, c in enumerate(names)}
    cases = [("held-out rows", sample), ("one field missing per row", gaps)]
    if "category" in kinds.values():
        cases.append(("unknown categories", {c: [UNSEEN] * len(v) if kinds[c] == "category" else v for c, v in sample.items()}))
    cases.append(("empty rows", {c: [None, "", "N/A", "unknown"] for c in names}))
    return cases


def _rounded(value: float) -> str:
    """Two significant digits, so an example never repeats a real measurement."""
    return f"{float(f'{value:.2g}'):.10g}"


def example_rows(spec: Mapping[str, Any], parsed: Mapping[str, Field]) -> Columns:
    """Synthetic rows: rounded typical numbers, invented dates and common categories."""
    clock = spec.get("prediction_time_column")
    out: Columns = {}
    for column in spec["columns"]:
        name, values = column["name"], parsed[column["name"]].values
        if column["kind"] == "number":
            typical = np.nanpercentile(values, [25, 50, 75, 50, 25])
            cells = [_rounded(v) for v in typical]
        elif column["kind"] == "date":
            offset = 0
            if name != clock:
                gaps = days_between(values, parsed[clock].values) if clock in parsed else np.array([])
                offset = int(round(float(np.nanmedian(gaps)))) if np.isfinite(gaps).any() else 30
            cells = [(EXAMPLE_DATE + timedelta(days=offset + 17 * i)).isoformat() for i in range(5)]
        else:
            known = next(f["categories"] for f in spec["features"] if f["op"] == "category" and f["column"] == name)
            plain = [v for v in known if v != MISSING and v[:1].isalnum()] or ["example"]
            cells = [plain[i % len(plain)] for i in range(5)]
        unseen = "example-unseen" if column["kind"] == "category" else cells[1]
        out[name] = [*cells, unseen, ""]
    return out
