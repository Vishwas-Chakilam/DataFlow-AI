"""Bounded structure preview used right after upload, before any job runs."""

from __future__ import annotations

import contextlib
from itertools import islice
from pathlib import Path
from typing import Any

import polars as pl

from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError

from .columnar import open_table, orc_rows
from .common import check_limits, infer_type, value_counts
from .source import (
    Fields,
    Record,
    csv_header,
    csv_records,
    detect_delimiter,
    json_lines,
    jsonl_record,
    open_text,
    readable,
    scan_text,
)
from .unpack import Packed, opened
from .workbook import open_sheet

SAMPLE_ROWS = 1000


def inspect_structure(path: Path, file_format: FileFormat, limits: Limits) -> dict[str, Any]:
    """JSON-able preview: columns, row_estimate, guessed_types, warnings, and how the file was read.

    Holds only a sample of rows in memory. Text files are streamed once to check the encoding
    and count lines, so `row_estimate` is high when quoted cells contain line breaks. Workbooks
    and JSON documents are read to the end, so damage and skipped content are known at upload.
    """
    fields = Fields(limits)
    try:
        with opened(Path(path), FileFormat(file_format), limits) as item:
            if item.format is FileFormat.CSV:
                preview = _csv(item.path, fields)
            elif item.format in (FileFormat.JSON, FileFormat.JSONL):
                preview = _json(item.path, item.format, fields)
            elif item.format in (FileFormat.XLSX, FileFormat.XLS):
                preview = _workbook(item.path, item.format, fields)
            elif item.format is FileFormat.ORC:
                preview = _orc(item.path, fields)
            else:
                preview = _table(item.path, item.format, fields)
            preview = {"format": item.format, "compression": item.compression} | preview
    except LunaError:
        raise
    except MemoryError:
        raise LunaError(ErrorCode.RESOURCE_EXHAUSTED, "This file needs too much memory to read.") from None
    except (Exception, pl.exceptions.PanicException):  # parser messages can quote cell values
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "The structure of this file could not be read.") from None
    if preview["row_estimate"] > limits.max_rows:
        preview["warnings"].append(f"This file may have more than the {limits.max_rows:,} rows allowed.")
    preview["warnings"] = [*fields.warnings, *preview["warnings"]]
    return preview


def _preview(names: list[str], columns: dict[str, pl.Series], rows: int, warnings: list[str],
             delimiter: str | None = None, encoding: str | None = None, **facts: Any) -> dict[str, Any]:
    types = {n: infer_type(value_counts(columns[n]), n).logical_type for n in names}
    return {"columns": list(names), "row_estimate": rows, "delimiter": delimiter, "encoding": encoding,
            "guessed_types": types, "warnings": list(warnings)} | facts


def _sampled(names: list[str], sample: list[Record], warnings: list[str]) -> dict[str, pl.Series]:
    """Columns of the sampled rows that match the header, with a warning about the others."""
    good = [r.cells for r in sample if r.cells is not None and len(r.cells) == len(names)]
    if len(good) < len(sample):
        warnings.append(f"{len(sample) - len(good)} of the first {len(sample)} rows do not match the header and would be set aside.")
    cells = zip(*good, strict=True) if good else ([] for _ in names)
    return {n: pl.Series(list(c), dtype=pl.String) for n, c in zip(names, cells, strict=True)}


def _csv(path: Path | Packed, fields: Fields) -> dict[str, Any]:
    info = scan_text(path)
    delimiter = detect_delimiter(path, info.encoding)
    with open_text(path, info.encoding) as handle:
        records = csv_records(handle, delimiter)
        names = csv_header(records, fields)
        sample = [r for r in islice(records, SAMPLE_ROWS) if r.cells != []]
    if not sample:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file has column names but no data rows.")
    warnings = list(info.warnings)
    columns = _sampled(names, sample, warnings)
    rows = len(sample) if len(sample) < SAMPLE_ROWS else max(info.newlines - 1, len(sample))
    return _preview(names, columns, rows, warnings, delimiter, info.encoding)


def _json(path: Path | Packed, declared: FileFormat, fields: Fields) -> dict[str, Any]:
    info = scan_text(path)
    warnings = list(info.warnings)
    names: dict[str, str] = {}
    good, bad = [], 0
    kind, source = json_lines(path, info.encoding, declared, warnings)
    with contextlib.closing(source):
        lines = list(islice((line for line in source if line.strip()), SAMPLE_ROWS))
        rows = len(lines)
        if kind is FileFormat.JSON:
            for _ in source:
                rows += 1
                check_limits(fields.limits, rows=rows)
            check_limits(fields.limits, rows=rows)
        elif rows == SAMPLE_ROWS:
            rows = max(info.newlines, rows)
    if not lines:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file holds no records.")
    for line in lines:
        cells, _problem = jsonl_record(line)
        if cells is None:
            bad += 1
            continue
        for key in cells:
            if key not in names:
                names[key] = fields.add(key)
        good.append(cells)
    if not names:
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "No record is a JSON object with named fields.")
    if bad:
        warnings.append(f"{bad} of the first {len(lines)} records are not JSON objects that can be read and would be set aside.")
    if len(lines) == SAMPLE_ROWS:
        warnings.append(f"Columns come from the first {SAMPLE_ROWS:,} records. Fields that first appear later are added during inspection.")
    columns = {n: pl.Series([c.get(k, "") for c in good], dtype=pl.String) for k, n in names.items()}
    return _preview(list(names.values()), columns, rows, warnings, encoding=info.encoding, format=kind)


def _workbook(path: Path, kind: FileFormat, fields: Fields) -> dict[str, Any]:
    with contextlib.ExitStack() as stack:
        sheet = open_sheet(path, kind, fields.limits, stack.callback)
        names = fields.add_header(sheet.header)
        filled = (r for r in sheet.records if r.cells != [])
        sample = list(islice(filled, SAMPLE_ROWS))
        rows = len(sample)
        for _ in filled:
            rows += 1
            check_limits(fields.limits, rows=rows)
        check_limits(fields.limits, rows=rows)
        warnings: list[str] = []
        columns = _sampled(names, sample, warnings)
        return _preview(names, columns, rows, [*sheet.notes(), *warnings], sheet=sheet.name, other_sheets=sheet.others, header_row=sheet.header_row)


def _orc(path: Path, fields: Fields) -> dict[str, Any]:
    with path.open("rb") as handle:
        rows, records = orc_rows(handle, fields)
        warnings: list[str] = []
        columns = _sampled(fields.names, list(islice(records, SAMPLE_ROWS)), warnings)
        return _preview(fields.names, columns, rows, warnings)


def _table(path: Path, kind: FileFormat, fields: Fields) -> dict[str, Any]:
    table = open_table(path, kind, fields)
    with readable(table.label):
        sample = table.frame.head(SAMPLE_ROWS).select(table.text(fields.names)).collect()
    return _preview(fields.names, {n: sample[n] for n in fields.names}, table.rows, [])
