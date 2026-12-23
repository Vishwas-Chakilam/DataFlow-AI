"""Full parse of the source file into text cells, with malformed rows set aside."""

from __future__ import annotations

import contextlib
import csv
from collections.abc import Iterable
from pathlib import Path

import polars as pl

from luna_domain.contracts import FileFormat, Sensitivity
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, OutputFile, StageStatus

from .columnar import open_table, orc_rows
from .common import CHUNK_CELLS, ROW, PartWriter, check_limits, conserved, job, neutralize, plural, table_output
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

RULE_BY_REASON = {
    "wrong_width": "INS-002", "cell_too_long": "INS-003", "bad_quote": "INS-004", "invalid_json": "INS-008",
    "not_an_object": "INS-008", "repeated_field": "INS-008", "unsupported_character": "INS-009",
}
_LABELS = {
    "wrong_width": "Rows with the wrong number of cells", "cell_too_long": "Rows with a cell that is too long",
    "bad_quote": "Rows with broken quote marks", "invalid_json": "Records that are not valid JSON",
    "not_an_object": "Records that are not an object",
    "repeated_field": "Records that repeat a field", "unsupported_character": "Rows with characters that cannot be stored",
}


class _Rows:
    """Collects good rows into Parquet parts and bad rows into the reject file."""

    def __init__(self, ctx: JobContext, writer: PartWriter, rejects: csv.writer):
        self.ctx, self.writer, self.rejects = ctx, writer, rejects
        self.seen = self.kept = self.expanded = self.blank_lines = 0
        self.reasons: dict[str, int] = {}
        self.numbers: list[int] = []
        self.cells: list[list[str]] = []

    @property
    def rejected(self) -> int:
        return self.seen - self.kept

    def next_row(self) -> None:
        self.seen += 1
        check_limits(self.ctx.limits, rows=self.seen)

    def reject(self, row: int, line: int | None, reason: str, expected: int, found: int | None, text: str = "") -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + 1
        self.rejects.writerow([row, line, reason, expected, found, neutralize(text[: self.ctx.limits.max_cell_chars])])

    def problem(self, cells: list[str]) -> str | None:
        """Check one parsed row and count its size toward the unpacked limit."""
        sizes = [len(c) for c in cells]
        self.expanded += sum(sizes) + len(sizes)
        check_limits(self.ctx.limits, expanded=self.expanded)
        if max(sizes) > self.ctx.limits.max_cell_chars:
            return "cell_too_long"
        return None

    def keep(self, cells: list[str], names: list[str]) -> None:
        self.kept += 1
        self.numbers.append(self.seen)
        self.cells.append(cells)
        if len(self.cells) * len(names) >= CHUNK_CELLS or len(self.cells) >= 50_000:
            self.flush(names)

    def flush(self, names: list[str]) -> None:
        if not self.cells:
            return
        width = len(names)  # earlier JSON rows can be shorter than the fields known by now
        padded = (c if len(c) == width else c + [""] * (width - len(c)) for c in self.cells)
        frame = pl.DataFrame(
            [pl.Series(n, c, dtype=pl.String) for n, c in zip(names, zip(*padded, strict=True), strict=True)]
            + [pl.Series(ROW, self.numbers, dtype=pl.Int64)]
        )
        self.writer.write(frame)
        self.numbers, self.cells = [], []


def _read_records(ctx: JobContext, records: Iterable[Record], names: list[str], rows: _Rows, size: int, delimiter: str = ",") -> None:
    """Rows that came as cells. `size` is about how many characters are expected, for progress."""
    for record in records:
        if record.cells == []:
            rows.blank_lines += 1
            continue
        rows.next_row()
        if rows.seen % 200_000 == 0:
            ctx.progress(min(0.85, 0.05 + 0.8 * rows.expanded / max(1, size)), "reading_rows")
        if record.cells is None:
            rows.reject(rows.seen, record.line, record.problem or "bad_quote", len(names), None, record.text)
        elif len(record.cells) != len(names):
            rows.reject(rows.seen, record.line, "wrong_width", len(names), len(record.cells), delimiter.join(record.cells))
        elif problem := rows.problem(record.cells):
            rows.reject(rows.seen, record.line, problem, len(names), len(names), delimiter.join(record.cells))
        else:
            rows.keep(record.cells, names)
    rows.flush(names)


def _read_csv(ctx: JobContext, path: Path | Packed, fields: Fields, rows: _Rows) -> dict[str, str]:
    info = scan_text(path)
    delimiter = ctx.params["delimiter"]
    if delimiter == "auto":
        delimiter = detect_delimiter(path, info.encoding)
    with open_text(path, info.encoding) as handle:
        records = csv_records(handle, delimiter)
        names = csv_header(records, fields)
        _read_records(ctx, records, names, rows, info.size, delimiter)
    return {"encoding": info.encoding, "note": " ".join(info.warnings)}


def _read_json(ctx: JobContext, path: Path | Packed, declared: FileFormat, fields: Fields, rows: _Rows) -> dict[str, str]:
    info = scan_text(path)
    names: dict[str, str] = {}
    notes = list(info.warnings)
    _, source = json_lines(path, info.encoding, declared, notes)
    with contextlib.closing(source):
        for line_number, line in enumerate(source, start=1):  # in a JSON list, the number of the record
            if not line.strip():
                rows.blank_lines += 1
                continue
            rows.next_row()
            if rows.seen % 200_000 == 0:
                ctx.progress(min(0.85, 0.05 + 0.8 * rows.expanded / info.size), "reading_rows")
            cells, problem = jsonl_record(line)
            if cells is not None:
                problem = rows.problem([*cells.values(), ""])
            if cells is None or problem:
                rows.reject(rows.seen, line_number, problem or "invalid_json", len(names), None, line.strip())
                continue
            for key in cells:
                if key not in names:
                    names[key] = fields.add(key)
            rows.keep([cells.get(key, "") for key in names], fields.names)
    rows.flush(fields.names)
    return {"encoding": info.encoding, "note": " ".join(notes)}


def _read_workbook(ctx: JobContext, path: Path, kind: FileFormat, fields: Fields, rows: _Rows) -> dict[str, str]:
    with contextlib.ExitStack() as stack:
        sheet = open_sheet(path, kind, ctx.limits, stack.callback)
        names = fields.add_header(sheet.header)
        _read_records(ctx, sheet.records, names, rows, path.stat().st_size)
        return {"encoding": "an Excel workbook", "note": " ".join(sheet.notes())}


def _read_orc(ctx: JobContext, path: Path, fields: Fields, rows: _Rows) -> dict[str, str]:
    with path.open("rb") as handle:
        _total, records = orc_rows(handle, fields)
        _read_records(ctx, records, fields.names, rows, path.stat().st_size)
    return {"encoding": "orc", "note": ""}


def _read_table(ctx: JobContext, path: Path, kind: FileFormat, fields: Fields, rows: _Rows) -> dict[str, str]:
    table = open_table(path, kind, fields)
    total, width, source = table.rows, len(fields.names), table.frame
    text = table.text(fields.names)
    strings = [c.expr.str.len_bytes().sum().alias(n) for c, n in zip(table.columns, fields.names, strict=True) if c.dtype == pl.String]
    with readable(table.label):
        size = sum(source.select(strings).collect().row(0)) if strings else 0
    check_limits(ctx.limits, expanded=size + total * width)
    step = min(100_000, max(1, CHUNK_CELLS // width))
    limit = ctx.limits.max_cell_chars
    for offset in range(0, total, step):
        with readable(table.label):
            frame = source.slice(offset, step).select(text).collect()
        rows.expanded += width * frame.height + sum(frame.select(pl.all().str.len_bytes().sum()).row(0))
        check_limits(ctx.limits, expanded=rows.expanded)
        frame = frame.with_columns(
            pl.int_range(offset + 1, offset + 1 + pl.len(), dtype=pl.Int64).alias(ROW),
            _luna_long=pl.any_horizontal(pl.col(fields.names).str.len_chars() > limit),
            _luna_bad=pl.any_horizontal(pl.col(fields.names).str.contains("\x00", literal=True)),
        )
        for number, long in frame.filter(pl.col("_luna_long") | pl.col("_luna_bad")).select(ROW, "_luna_long").iter_rows():
            rows.reject(number, None, "cell_too_long" if long else "unsupported_character", width, width)
        good = frame.filter(~(pl.col("_luna_long") | pl.col("_luna_bad"))).select(*fields.names, ROW)
        rows.seen += frame.height
        rows.kept += good.height
        rows.writer.write(good)
        ctx.progress(0.05 + 0.8 * min(1.0, (offset + step) / total), "reading_rows")
    return {"encoding": kind.value, "note": ""}


def _read(ctx: JobContext, path: Path, fields: Fields, rows: _Rows) -> dict[str, str]:
    with opened(path, ctx.file_format, ctx.limits) as item:
        if item.format is FileFormat.CSV:
            return _read_csv(ctx, item.path, fields, rows)
        if item.format in (FileFormat.JSON, FileFormat.JSONL):
            return _read_json(ctx, item.path, item.format, fields, rows)
        if item.format in (FileFormat.XLSX, FileFormat.XLS):
            return _read_workbook(ctx, item.path, item.format, fields, rows)
        if item.format is FileFormat.ORC:
            return _read_orc(ctx, item.path, fields, rows)
        return _read_table(ctx, item.path, item.format, fields, rows)


@job
def run(ctx: JobContext) -> JobResult:
    path = ctx.inputs["raw"][0]
    ctx.progress(0.02, "checking_structure")
    fields, limit = Fields(ctx.limits), ctx.params["max_reject_fraction"]
    reject_path = ctx.out_dir / "rejects.csv"
    with PartWriter(ctx) as writer:
        with reject_path.open("w", newline="", encoding="utf-8") as handle:
            rejects = csv.writer(handle, lineterminator="\n")
            rejects.writerow(["row", "line", "reason", "expected_cells", "found_cells", "content"])
            rows = _Rows(ctx, writer, rejects)
            found = _read(ctx, path, fields, rows)
        if rows.seen == 0:
            raise LunaError(ErrorCode.EMPTY_FILE, "This file has column names but no data rows.")
        if rows.rejected > limit * rows.seen or rows.kept == 0:
            raise LunaError(
                ErrorCode.TOO_MANY_REJECTED_ROWS,
                f"{rows.rejected:,} of {plural(rows.seen, 'row')} are malformed, which is over the {limit:.0%} limit.",
                details={"rejected": rows.rejected, "rows": rows.seen, "reasons": rows.reasons},
            )
        ctx.progress(0.88, "writing_table")
        writer.finish(ctx.out_dir / "table.parquet", [*fields.names, ROW])

    outputs = [table_output()]
    if rows.rejected:
        outputs.append(OutputFile(name=reject_path.name, kind=ArtifactKind.REJECTS, media_type="text/csv", sensitivity=Sensitivity.RESTRICTED))
    else:
        reject_path.unlink()
    warnings = [w for w in (found["note"], *fields.warnings) if w]
    if rows.rejected:
        warnings.append(f"{plural(rows.rejected, 'malformed row')} set aside in the reject file.")
    if rows.blank_lines:
        warnings.append(f"{plural(rows.blank_lines, 'blank line')} skipped.")
    checks = [
        Check(rule_id="INS-001", label="File is readable", passed=True, detail=f"Read as {found['encoding']}."),
        Check(rule_id="INS-006", label="Malformed rows are within the limit", passed=True,
              detail=f"{rows.rejected:,} of {rows.seen:,} rows; the limit is {limit:.0%}."),
    ]
    if fields.repaired:
        checks.append(Check(rule_id="INS-005", label="Column names are unique", passed=False, detail="Some names were replaced."))
    if rows.blank_lines:
        checks.append(Check(rule_id="INS-007", label="No blank lines", passed=False, detail=f"{rows.blank_lines:,} skipped."))
    decisions = [
        Decision(rule_id=RULE_BY_REASON[reason], subject=ctx.node_id, outcome="set_aside",
                 reason=f"{_LABELS[reason]} were moved to the reject file.", facts={"rows": count, "reason": reason})
        for reason, count in sorted(rows.reasons.items())
    ]
    ctx.progress(1.0, "done")
    return JobResult(
        status=StageStatus.WARN if warnings else StageStatus.PASS,
        outputs=outputs,
        rows=conserved(input=rows.seen, output=rows.kept, rejected=rows.rejected),
        checks=checks, warnings=warnings, decisions=decisions,
        metrics={"rows": rows.kept, "columns": len(fields.names), "rejected": rows.rejected,
                 "rejected_fraction": round(rows.rejected / rows.seen, 6), "encoding": found["encoding"]},
    )
