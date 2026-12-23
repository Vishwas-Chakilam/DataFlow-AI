"""Collects rows of exact text into one Parquet file, in constant memory and within limits.

Every value arrives as the text the source itself wrote for it, so no number, date or identifier
passes through a type that could round it. Inspection reads the file as it reads any other.
"""

from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError

Batch = list[tuple[str | None, ...]]
PART_CELLS = 200_000


@dataclass
class Bounds:
    """What one import may use. Going over is an error: a table is never cut short unnoticed."""

    limits: Limits = field(default_factory=Limits)
    seconds: int = 900
    stop: threading.Event = field(default_factory=threading.Event)
    started: float = field(default_factory=time.monotonic)

    def check_time(self) -> None:
        if self.stop.is_set() or time.monotonic() - self.started > self.seconds:
            raise LunaError(ErrorCode.JOB_TIMEOUT, "Reading took too long, so nothing was imported. Choose fewer columns, or a column that marks new rows.")

    def check_file(self, size: int) -> None:
        if size > self.limits.max_upload_bytes:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"The data is larger than {self.limits.max_upload_bytes // 1024 ** 2} MB, so nothing was imported.")


@dataclass(frozen=True)
class Written:
    rows: int
    fingerprint: str  # the same for the same rows in any order, because a table has none


def write_table(path: Path, names: list[str], batches: Iterable[Batch], bounds: Bounds) -> Written:
    rows = expanded = stored = total = 0
    parts: list[Path] = []
    pending: Batch = []
    schema = dict.fromkeys(names, pl.String)

    def flush() -> int:
        part = path.with_name(f"{path.name}.{len(parts):05d}")
        pl.DataFrame(pending, schema=schema, orient="row").write_parquet(part, compression="zstd")
        parts.append(part)
        pending.clear()
        return part.stat().st_size

    for batch in batches:
        bounds.check_time()
        for row in batch:
            text = "\x1f".join("\x00" if cell is None else cell for cell in row)
            total = (total + int.from_bytes(hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest())) % (1 << 256)
            expanded += len(text) + len(row)
        rows += len(batch)
        pending += batch
        if rows > bounds.limits.max_rows:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"There are more than {bounds.limits.max_rows:,} rows, so nothing was imported. Choose a column that marks new rows, and where to start.")
        if expanded > bounds.limits.max_expanded_bytes:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "The data is too large, so nothing was imported. Choose fewer columns.")
        if len(pending) * len(names) >= PART_CELLS:
            stored += flush()
            bounds.check_file(stored)
    if pending:
        flush()
    if parts:
        pl.scan_parquet(parts).sink_parquet(path, compression="zstd")
        bounds.check_file(path.stat().st_size)
    return Written(rows, hashlib.sha256(f"{names}{rows}:{total}".encode()).hexdigest())


def write_records(path: Path, records: Iterable[dict[str, str | None]], bounds: Bounds, wanted: list[str] | None = None) -> Written:
    """For sources without fixed columns: set the records aside while their names are collected, then write the table."""
    names: dict[str, None] = dict.fromkeys(wanted or [])
    aside, seen, expanded = path.with_name(path.name + ".records"), set(), 0
    with gzip.open(aside, "wt", compresslevel=1, encoding="utf-8", errors="surrogatepass") as out:
        for number, record in enumerate(records, 1):
            row = record if wanted is None else {n: record[n] for n in wanted if n in record}
            seen.update(row)
            names |= dict.fromkeys(row)
            line = json.dumps(row)
            expanded += len(line)
            if number % 500 == 1:
                bounds.check_time()
            if len(names) > bounds.limits.max_columns:
                raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"The records have more than {bounds.limits.max_columns} different fields. Choose the ones you need.")
            if number > bounds.limits.max_rows or expanded > bounds.limits.max_expanded_bytes:
                raise LunaError(ErrorCode.LIMIT_EXCEEDED, "The data is too large, so nothing was imported. Choose less of it.")
            out.write(line + "\n")
    if missing := sorted(set(wanted or []) - seen) if expanded else []:
        raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"No record has these fields: {', '.join(missing)}.")

    def batches() -> Iterator[Batch]:
        with gzip.open(aside, "rt", encoding="utf-8", errors="surrogatepass") as lines:
            while some := list(itertools.islice(lines, 500)):
                yield [tuple(row.get(n) for n in names) for row in map(json.loads, some)]

    try:
        return write_table(path, list(names), batches(), bounds)
    finally:
        aside.unlink()


def batches_of(cursor: object, size: int = 500) -> Iterator[Batch]:
    while batch := cursor.fetchmany(size):  # type: ignore[attr-defined]
        yield [tuple(row) for row in batch]
