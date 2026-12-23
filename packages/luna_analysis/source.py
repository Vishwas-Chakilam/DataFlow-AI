"""Reading untrusted source files. Upload preview and inspection share this code, so both see
the same encoding, delimiter and column names.
"""

from __future__ import annotations

import codecs
import contextlib
import csv
import io
import json
import re
from collections import Counter, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from itertools import islice
from pathlib import Path
from typing import Any, TextIO

from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError

from .common import RAW, RESERVED_PREFIX, STATUS
from .unpack import Packed

DELIMITERS = (",", ";", "\t", "|")
MAX_NAME_CHARS = 200
_MAX_FIELD_CHARS = 1_000_000  # a longer field means a quote was never closed
_MAX_REPLAYED_LINES = 5_000_000
_CP1252_UNDEFINED = b"\x81\x8d\x8f\x90\x9d"
_MAX_JSON_RECORD = 32 * 1024 * 1024


@dataclass(frozen=True)
class TextInfo:
    encoding: str
    newlines: int
    size: int
    warnings: list[str]


def scan_text(path: Path | Packed) -> TextInfo:
    """Check the whole file for binary data and a readable encoding, in constant memory."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    utf8, cp1252, blank, newlines, returns, size, head = True, True, True, 0, 0, 0, b""
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            head = head or chunk[:4]
            if head[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
                raise LunaError(ErrorCode.ENCODING_UNREADABLE, "This file is saved as UTF-16. Save it as UTF-8 and upload it again.")
            size += len(chunk)
            if b"\x00" in chunk:
                raise LunaError(ErrorCode.STRUCTURE_INVALID, "This file contains binary data, so it cannot be read as text.")
            newlines += chunk.count(b"\n")
            returns += chunk.count(b"\r")
            blank = blank and not chunk.removeprefix(codecs.BOM_UTF8).strip()
            cp1252 = cp1252 and len(chunk.translate(None, _CP1252_UNDEFINED)) == len(chunk)
            if utf8:
                try:
                    decoder.decode(chunk)
                except UnicodeDecodeError:
                    utf8 = False
        if utf8:
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                utf8 = False
    if blank:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file is empty.")
    lines = newlines or returns
    if utf8:
        return TextInfo("utf-8-sig" if head.startswith(codecs.BOM_UTF8) else "utf-8", lines, size, [])
    if cp1252:
        return TextInfo("cp1252", lines, size, [
            "The file is not UTF-8. It was read as Windows-1252, so check that accented letters look right."
        ])
    raise LunaError(ErrorCode.ENCODING_UNREADABLE, "The text encoding could not be read. Save the file as UTF-8 and upload it again.")


def open_text(path: Path | Packed, encoding: str) -> TextIO:
    return path.open("r", encoding=encoding, newline="")


def detect_delimiter(path: Path | Packed, encoding: str) -> str:
    """The delimiter whose rows most often match the header width; wider headers win ties."""
    with open_text(path, encoding) as handle:
        sample = handle.read(256 * 1024)
    lines = list(islice(io.StringIO(sample, newline=""), 200))
    best, best_score = ",", (0.0, 0)
    for delimiter in DELIMITERS:
        widths: list[int] = []
        with contextlib.suppress(csv.Error):
            widths.extend(len(row) for row in csv.reader(lines, delimiter=delimiter) if row)
        if len(widths) > 2:
            widths.pop()  # the sample may end inside a record
        if not widths or widths[0] == 1:
            continue
        score = (Counter(widths)[widths[0]] / len(widths), widths[0])
        if score > best_score:
            best, best_score = delimiter, score
    return best


@dataclass
class Fields:
    """Assigns safe, unique column names in order of first appearance."""

    limits: Limits
    names: list[str] = field(default_factory=list)
    repaired: list[int] = field(default_factory=list)

    def add(self, source_name: str) -> str:
        position = len(self.names) + 1
        if position > self.limits.max_columns:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"This file has more than {self.limits.max_columns} columns.")
        name = " ".join(source_name.replace("\x00", " ").split())
        if len(name) > MAX_NAME_CHARS:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, f"The name of column {position} is too long. Check that the first row holds column names.")
        if name.startswith(RESERVED_PREFIX) or name.endswith((RAW, STATUS)):
            raise LunaError(ErrorCode.STRUCTURE_INVALID, (
                f"The name of column {position} is reserved. Names cannot start with “{RESERVED_PREFIX}” or end with “{RAW}” or “{STATUS}”."
            ))
        unique, suffix = name or f"column_{position}", 2
        while unique in self.names:
            unique, suffix = f"{name or f'column_{position}'}_{suffix}", suffix + 1
        if unique != name:
            self.repaired.append(position)
        self.names.append(unique)
        return unique

    def add_header(self, header: list[str]) -> list[str]:
        if not any(cell.strip() for cell in header):
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "The first row has no column names.")
        for cell in header:
            self.add(cell)
        return self.names

    @property
    def warnings(self) -> list[str]:
        if not self.repaired:
            return []
        shown = ", ".join(str(p) for p in self.repaired[:10]) + (" and others" if len(self.repaired) > 10 else "")
        return [f"Blank or repeated column names were replaced with unique names (column {shown})."]


@dataclass(frozen=True)
class Record:
    line: int  # physical line where the record starts
    cells: list[str] | None  # None when the record is malformed
    problem: str | None = None
    text: str = ""


class _Lines:
    """Line iterator that can take lines back after a broken quote swallowed them."""

    def __init__(self, handle: TextIO):
        self.handle, self.pending, self.span, self.line, self.replayed = handle, deque[str](), [], 0, 0

    def __iter__(self) -> _Lines:
        return self

    def __next__(self) -> str:
        text = self.pending.popleft() if self.pending else next(self.handle)
        self.line += 1
        self.span.append(text)
        return text

    def give_back(self) -> None:
        extra = self.span[1:]
        self.replayed += len(extra)
        if self.replayed > _MAX_REPLAYED_LINES:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "Too many quote marks in this file are never closed.")
        self.pending.extendleft(reversed(extra))
        self.line -= len(extra)


def csv_records(handle: TextIO, delimiter: str) -> Iterator[Record]:
    """Yield records including the header. Blank lines are yielded as an empty cell list."""
    csv.field_size_limit(_MAX_FIELD_CHARS)
    lines = _Lines(handle)
    reader = csv.reader(lines, delimiter=delimiter, strict=True)
    while True:
        lines.span.clear()
        start = lines.line + 1
        try:
            cells = next(reader)
        except StopIteration:
            return
        except csv.Error:  # only the first line is bad; the rest is read again as new records
            text = lines.span[0].rstrip("\r\n")
            lines.give_back()
            yield Record(start, None, "bad_quote", text)
            continue
        yield Record(start, cells)


def csv_header(records: Iterator[Record], fields: Fields) -> list[str]:
    for record in records:
        if record.cells is None:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "The first row has a quote mark that is never closed.")
        if record.cells:
            return fields.add_header(record.cells)
    raise LunaError(ErrorCode.EMPTY_FILE, "This file is empty.")


class _RepeatedKey(ValueError):
    pass


class _Number(str):
    """A JSON number as its source digits."""


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _RepeatedKey
    return out


_DECODER = json.JSONDecoder(object_pairs_hook=_pairs, parse_int=_Number, parse_float=_Number, parse_constant=_Number)
_SPLITTER = json.JSONDecoder(parse_int=str, parse_float=str, parse_constant=str)


def text_of(value: Any) -> str:
    """One value as text that luna_domain.fields reads back without loss."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z" if value.tzinfo else value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (dict, list, tuple)):
        return _json_text(value)
    return str(value)


def _json_text(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(str(k), ensure_ascii=False)}:{_json_text(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(map(_json_text, value)) + "]"
    if value is None:
        return "null"
    if isinstance(value, (_Number, bool, int, float, Decimal)):
        return text_of(value)
    return json.dumps(text_of(value), ensure_ascii=False)


def jsonl_record(line: str) -> tuple[dict[str, str] | None, str | None]:
    """One object as text cells, or a reason code. Numbers keep their source digits.

    The fields of a nested object become `outer.inner`. Lists and anything deeper stay as JSON text.
    """
    cells: dict[str, str] = {}
    try:
        value = _DECODER.decode(line.strip())
        if not isinstance(value, dict):
            return None, "not_an_object"
        for key, item in value.items():
            inner = {f"{key}.{k}": v for k, v in item.items()} if isinstance(item, dict) and item else {key: item}
            if not cells.keys().isdisjoint(inner):
                return None, "repeated_field"
            cells.update((k, text_of(v)) for k, v in inner.items())
    except _RepeatedKey:
        return None, "repeated_field"
    except (ValueError, RecursionError):
        return None, "invalid_json"
    joined = "".join([*cells, *cells.values()])
    if "\x00" in joined or not joined.isascii() and any("\ud800" <= c <= "\udfff" for c in joined):
        return None, "unsupported_character"  # JSON escapes can spell characters that text cannot hold
    return cells, None


class _JsonReader:
    """Splits one JSON document into values without holding all of it in memory."""

    def __init__(self, handle: TextIO):
        self.handle, self.buffer, self.at = handle, "", 0

    def _fill(self) -> bool:
        rest = len(self.buffer) - self.at
        if rest > _MAX_JSON_RECORD:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "One record in this JSON file is too large.")
        more = self.handle.read(max(1 << 18, rest))  # doubling keeps repeated attempts at a long value cheap
        self.buffer, self.at = self.buffer[self.at :] + more, 0
        return bool(more)

    def peek(self) -> str:
        while True:
            while self.at < len(self.buffer):
                if self.buffer[self.at] not in " \t\r\n":
                    return self.buffer[self.at]
                self.at += 1
            if not self._fill():
                return ""

    def take(self, expected: str) -> None:
        if self.peek() != expected:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "This file is not valid JSON.")
        self.at += 1

    def value(self) -> tuple[Any, str]:
        """The next value and its source text."""
        self.peek()
        while True:
            try:
                value, end = _SPLITTER.raw_decode(self.buffer, self.at)
            except RecursionError:
                raise LunaError(ErrorCode.STRUCTURE_INVALID, "This JSON file is nested too deeply.") from None
            except ValueError:
                if self._fill():
                    continue
                raise LunaError(ErrorCode.STRUCTURE_INVALID, "This file is not valid JSON.") from None
            if end == len(self.buffer) and self._fill():  # a number may go on
                continue
            text, self.at = self.buffer[self.at : end], end
            return value, text

    def items(self) -> Iterator[str]:
        self.take("[")
        while self.peek() != "]":
            yield self.value()[1]
            if self.peek() != "]":
                self.take(",")
                if self.peek() == "]":
                    raise LunaError(ErrorCode.STRUCTURE_INVALID, "This file is not valid JSON.")
        self.take("]")


def json_items(handle: TextIO, notes: list[str]) -> Iterator[str]:
    """The records of a JSON list, or of the only list of records inside a top-level object, as source text."""
    reader = _JsonReader(handle)
    if reader.peek() == "[":
        yield from reader.items()
    else:
        reader.take("{")
        tables = others = 0
        while reader.peek() != "}":
            reader.value()
            reader.take(":")
            if reader.peek() == "[" and _starts_with_object(reader):
                tables += 1
                if tables > 1:
                    raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This JSON file holds more than one list of records. Upload each list on its own.")
                yield from reader.items()
            else:
                reader.value()
                others += 1
            if reader.peek() != "}":
                reader.take(",")
        reader.take("}")
        if not tables:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "This JSON file holds no list of records at its top level.")
        if others:
            notes.append(f"{others} other top-level {'field was' if others == 1 else 'fields were'} next to the list of records and not read.")
    if reader.peek():
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "This file is not valid JSON. Text follows the end of the list.")


def _starts_with_object(reader: _JsonReader) -> bool:
    ahead = re.compile(r"\[\s*(\S)")
    while not (found := ahead.match(reader.buffer, reader.at)):
        if not reader._fill():
            return False
    return found[1] == "{"


def is_json_lines(path: Path | Packed, encoding: str, declared: FileFormat) -> bool:
    """Whether every line is its own record. Judged from the first line, not from the file name alone."""
    with open_text(path, encoding) as handle:
        first = ""
        while not first and (line := handle.readline(_MAX_FIELD_CHARS)):
            first = line.strip()
        more = any(line.strip() for line in iter(lambda: handle.readline(_MAX_FIELD_CHARS), ""))
    try:
        whole = isinstance(_SPLITTER.decode(first), (dict, list))
    except (ValueError, RecursionError):
        whole = False
    if declared is FileFormat.JSONL:
        return not first.startswith("[") or whole and more
    return whole and more


def json_lines(path: Path | Packed, encoding: str, declared: FileFormat, notes: list[str]) -> tuple[FileFormat, Iterator[str]]:
    """What the file really is, and the source text of each record. Blank lines are included."""
    if is_json_lines(path, encoding, declared):
        return FileFormat.JSONL, _stream(path, encoding, iter)
    return FileFormat.JSON, _stream(path, encoding, lambda handle: json_items(handle, notes))


def _stream(path: Path | Packed, encoding: str, split: Callable[[TextIO], Iterator[str]]) -> Iterator[str]:
    with open_text(path, encoding) as handle:
        yield from split(handle)


@contextlib.contextmanager
def readable(label: str) -> Iterator[None]:
    """A damaged file is a data error, so it must not look like a retryable crash."""
    try:
        yield
    except (LunaError, MemoryError):
        raise
    except BaseException as exc:
        if not isinstance(exc, Exception) and type(exc).__name__ != "PanicException":  # each Rust library has its own
            raise
        raise LunaError(ErrorCode.STRUCTURE_INVALID, f"This {label} file is damaged or not readable.") from None
