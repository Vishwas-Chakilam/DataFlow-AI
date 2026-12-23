"""Excel workbooks, values only: formulas are never evaluated and links are never followed.

An .xlsx is read as a stream of XML, so a sheet is never held in memory and every cell is
accounted for. The older .xls is read by calamine.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from itertools import chain, islice
from pathlib import Path
from xml.parsers import expat
from zipfile import ZipFile

import python_calamine as calamine

from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError

from .biff import SheetFacts, check_workbook, ole_streams
from .source import Record, readable, text_of
from .unpack import Packed, open_zip

LOOK_AHEAD = 20  # filled rows used to find the header
MAX_ROWS, MAX_COLUMNS = 1_048_576, 16_384  # what Excel itself allows
_MAX_TEXT = 1_000_000
_EPOCH, _EPOCH_1904 = datetime(1899, 12, 30), datetime(1904, 1, 1)
_LAST_DAY = 2_958_465  # 9999-12-31

Row = tuple[int, dict[int, str]]  # sheet row number, and its filled cells by column


@dataclass
class Sheet:
    name: str
    others: list[str]
    header_row: int
    header: list[str]
    skipped: int  # filled rows above the header
    records: Iterator[Record]
    counts: dict[str, int] = field(default_factory=dict)  # complete once every record was read
    linked: bool = False

    def notes(self) -> list[str]:
        """What a reader of the results should know. Holds counts only, never a sheet name."""
        unsaved, merged, errors, blank = (self.counts.get(k, 0) for k in ("unsaved", "merged", "errors", "blank"))
        return [text for text, applies in (
            (f"The workbook has {len(self.others) + 1} sheets and only one was read: the first visible sheet that holds a table.", self.others),
            (f"Row {self.header_row} was used as the header. {self.skipped} title {'row' if self.skipped == 1 else 'rows'} above it "
             f"{'was' if self.skipped == 1 else 'were'} skipped.", self.skipped),
            (f"{unsaved:,} formula {'cell has' if unsaved == 1 else 'cells have'} no saved result and {'was' if unsaved == 1 else 'were'} left empty. "
             "To include the results, open the workbook in a spreadsheet program, save it and upload it again.", unsaved),
            (f"{merged:,} merged {'area' if merged == 1 else 'areas'}: only the first cell of each holds the value.", merged),
            ("The workbook links to other files. The values saved in it were used and the links were not followed.", self.linked),
            (f"{errors:,} {'cell holds' if errors == 1 else 'cells hold'} an error such as #DIV/0! and {'was' if errors == 1 else 'were'} read as empty.", errors),
            (f"{blank:,} {'formula has' if blank == 1 else 'formulas have'} an empty saved result.", blank),
        ) if applies]


def open_sheet(path: Path, kind: FileFormat, limits: Limits, close: Callable[[Callable[[], None]], object]) -> Sheet:
    """The first visible sheet that holds a table, one with several columns if there is any.

    `close` registers what to close afterwards.
    """
    counts: dict[str, int] = {}
    linked = False
    with readable("Excel"):
        with path.open("rb") as handle:
            old = handle.read(4) != b"PK\x03\x04"
        if old:
            sheets = _xls_sheets(path, kind, counts)
        else:
            archive = open_zip(path, limits)
            close(archive.close)
            linked = any(n.startswith("xl/externalLinks/") for n in archive.namelist())
            sheets = _Workbook(archive, limits, counts).sheets()
        single = None
        for name, visible, rows in sheets:
            if visible and (sheet := _table(rows())):
                if len(sheet.header) > 1:
                    break
                single = single or (name, rows)  # lines of text on a cover sheet look like this too
            counts.clear()
        else:
            name, rows = single or ("", lambda: iter(()))
            sheet = _table(rows())
        if sheet:
            sheet.name, sheet.others = name, [n for n, _, _ in sheets if n != name]
            sheet.counts, sheet.linked = counts, linked
            return sheet
    raise LunaError(ErrorCode.EMPTY_FILE, "No visible sheet in this workbook holds a header and at least one data row.")


def _table(rows: Iterator[Row]) -> Sheet | None:
    """Find the header. Only rows with a single cell in the first column may sit above it."""
    lead = list(islice((r for r in rows if r[1]), LOOK_AHEAD))
    if len(lead) < 2:
        return None
    first, last = min(min(cells) for _, cells in lead), max(max(cells) for _, cells in lead)
    skipped = 0
    while last > first and skipped < len(lead) and list(lead[skipped][1]) == [first]:
        skipped += 1
    if len(lead) - skipped < 2:
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "No header row was found. The first full row of the sheet must hold the column names.")
    number, header = lead[skipped]
    if 2 * len(header) < last - first + 1:
        raise LunaError(ErrorCode.STRUCTURE_INVALID, (
            f"Row {number} was taken as the header, but it names fewer than half of the columns below it. Delete the rows above the header and upload the file again."
        ))
    return Sheet("", [], number, [header.get(c, "") for c in range(first, last + 1)], skipped,
                 _records(chain(lead[skipped + 1 :], rows), number, first, last))


def _records(rows: Iterator[Row], previous: int, first: int, last: int) -> Iterator[Record]:
    """Rows as cells of the table's width. A filled cell outside it makes the row wider, so it is set aside."""
    with readable("Excel"):
        for number, cells in rows:
            if not cells:
                continue
            for blank in range(previous + 1, number):
                yield Record(blank, [])
            previous = number
            span = range(min(first, *cells), max(last, *cells) + 1)
            yield Record(number, [cells.get(c, "") for c in span])


# ---------------------------------------------------------------- values


_BUILTIN = {**dict.fromkeys((14, 15, 16, 17, 22, *range(27, 37), *range(50, 59)), "date"),
            **dict.fromkeys((18, 19, 20, 21, 45, 47), "time"), 46: "elapsed"}
_LITERAL = re.compile(r'"[^"]*"|\\.|_.|\*.|\[(?!h+\]|m+\]|s+\])[^\]]*\]', re.IGNORECASE)
_ESCAPE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_PLAIN = re.compile(r"-?\d+(\.\d+)?")


def _format_kind(code: str) -> str | int | None:
    """What a number format shows: a date, a time, an elapsed time, or a count of padded digits."""
    code = _LITERAL.sub("", code.split(";")[0]).lower()
    if re.fullmatch(r"0{2,}", code):
        return len(code)
    if "general" in code:
        return None
    if re.search(r"\[[hms]+\]", code):
        return "elapsed"
    if re.search("[yd]", code) or "m" in code and not re.search("[hs]", code):
        return "date"
    return "time" if re.search("[hs]", code) else None


def _number(text: str, kind: str | int | None, epoch: datetime) -> str:
    """A stored number as text: exact digits, or the date or time its format shows."""
    if kind is None and len(text) < 17 and text.isascii() and text.isdecimal():
        return text
    value = float(text)
    if value != value or abs(value) == float("inf"):
        raise ValueError("not a number")
    if isinstance(kind, str) and 0 <= value <= _LAST_DAY:
        if kind == "elapsed" or kind == "time" and value < 1:
            return _clock(round(value * 86_400_000))
        # Excel counts a 29 February 1900 that never existed, so earlier days are one off and day 60 is no date.
        if epoch is _EPOCH_1904 or value >= 61 or 1 <= value < 60:
            shift = 1 if epoch is _EPOCH and value < 60 else 0
            return text_of(_midnight(epoch + timedelta(days=int(value) + shift, milliseconds=round(value % 1 * 86_400_000))))
    if _PLAIN.fullmatch(text) and (len(text) < 17 or "." not in text or not 16 <= len(text.lstrip("-0.").replace(".", "")) <= 17):
        plain = text  # Excel writes a decimal such as 0.1 with 17 digits; anything else is already as short as it gets
    else:
        plain = repr(value) if value and not 1e-15 < abs(value) < 1e21 else format(Decimal(repr(value)), "f").removesuffix(".0")
    return plain.zfill(kind) if isinstance(kind, int) and plain.isdigit() else plain


def _clock(milliseconds: int) -> str:
    seconds, rest = divmod(milliseconds, 1000)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" + (f".{rest:03d}" if rest else "")


def _midnight(value: datetime) -> date | datetime:
    return value if value.time() != time() else value.date()


# ---------------------------------------------------------------- .xlsx


def _walk(part: Packed, start: Callable, text: Callable | None = None, end: Callable | None = None) -> Iterator[None]:
    """Parse one XML part, pausing after every block so the caller can take what was found."""
    parser = expat.ParserCreate()
    parser.buffer_text = True

    def refuse(*_args: object) -> None:
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "This workbook declares its own XML entities or document type, so it was not opened.")

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = refuse
    def first(name: str, attrs: dict[str, str]) -> None:
        """Some programs prefix every name. The wrappers are slow, so they are used only then."""
        prefix = name[: name.find(":") + 1]
        parser.StartElementHandler = (lambda n, a: start(n.removeprefix(prefix), a)) if prefix else start
        parser.EndElementHandler = (lambda n: end(n.removeprefix(prefix))) if prefix and end else end
        parser.StartElementHandler(name, attrs)

    parser.StartElementHandler = first
    parser.CharacterDataHandler = text
    with part.open("rb") as handle:
        while chunk := handle.read(1 << 17):
            parser.Parse(chunk, False)
            yield
        parser.Parse(b"", True)
    yield


class _Workbook:
    def __init__(self, archive: ZipFile, limits: Limits, counts: dict[str, int]):
        self.archive, self.limits, self.counts = archive, limits, counts
        names = set(archive.namelist())
        kinds = archive.read("[Content_Types].xml") if self._small("[Content_Types].xml") else b""
        if b"macroEnabled" in kinds or any(n.lower().endswith(("vbaproject.bin", "workbook.bin")) or "/macrosheets/" in n.lower() for n in names):
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This workbook can hold macros, so it is not accepted. Save it as .xlsx and upload that.")
        root = next((t for t, kind in self._links("").values() if kind == "officeDocument"), "")
        if root not in names or not root.startswith("xl/"):
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This file is not an Excel workbook. Upload the table as .xlsx or CSV.")
        self.links = self._links(root)
        self.epoch, self.entries = _EPOCH, []
        self._read(root, self._workbook)
        self.strings: list[str] | None = None
        self.kinds: list[str | int | None] = []

    def _small(self, name: str) -> bool:
        return name in self.archive.namelist() and self.archive.getinfo(name).file_size < 16 * 1024 * 1024

    def _part(self, name: str) -> Packed:
        info = self.archive.getinfo(name)
        return Packed(lambda: self.archive.open(info), info.compress_size, self.limits)

    def _read(self, name: str, start: Callable, text: Callable | None = None, end: Callable | None = None) -> None:
        for _ in _walk(self._part(name), start, text, end):
            pass

    def _links(self, name: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (part name, kind). Links that leave the file are ignored."""
        folder, base = posixpath.split(name)
        found: dict[str, tuple[str, str]] = {}

        def start(tag: str, attrs: dict[str, str]) -> None:
            if tag == "Relationship" and attrs.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/" + folder, attrs["Target"])).lstrip("/")
                found[attrs["Id"]] = (target, attrs["Type"].rpartition("/")[2])

        path = posixpath.join(folder, "_rels", base + ".rels")
        if path in self.archive.namelist():
            self._read(path, start)
        return found

    def _workbook(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "workbookPr" and attrs.get("date1904") in ("1", "true"):
            self.epoch = _EPOCH_1904
        elif tag == "sheet":
            link = next((v for k, v in attrs.items() if k.rpartition(":")[2] == "id"), "")
            self.entries.append((attrs["name"], attrs.get("state", "visible") == "visible", *self.links.get(link, ("", ""))))

    def sheets(self) -> list[tuple[str, bool, Callable[[], Iterator[Row]]]]:
        return [(name, visible, lambda part=part: self._rows(part)) for name, visible, part, kind in self.entries if kind == "worksheet"]

    def _load_shared(self) -> None:
        self.strings = []
        for part, kind in self.links.values():
            if kind == "sharedStrings":
                pieces: list[str] = []
                keep = [False, False]  # inside <t>, inside a pronunciation hint

                def start(tag: str, _attrs: dict[str, str], pieces=pieces, keep=keep) -> None:
                    if tag == "t":
                        keep[0] = True
                    elif tag == "rPh":
                        keep[1] = True

                def end(tag: str, pieces=pieces, keep=keep) -> None:
                    if tag == "t":
                        keep[0] = False
                    elif tag == "rPh":
                        keep[1] = False
                    elif tag == "si":
                        self.strings.append(_unescape("".join(pieces)))
                        pieces.clear()

                self._read(part, start, lambda data, pieces=pieces, keep=keep: pieces.append(data) if keep == [True, False] else None, end)
            elif kind == "styles":
                self._read(part, self._styles())

    def _styles(self) -> Callable:
        codes: dict[str, str] = {}
        section = [""]

        def start(tag: str, attrs: dict[str, str]) -> None:
            if tag in ("cellXfs", "cellStyleXfs", "dxfs", "cellStyles"):
                section[0] = tag
            elif tag == "numFmt" and section[0] != "dxfs":
                codes[attrs["numFmtId"]] = attrs["formatCode"]
            elif tag == "xf" and section[0] == "cellXfs":
                number = attrs.get("numFmtId", "0")
                self.kinds.append(_format_kind(codes[number]) if number in codes else _BUILTIN.get(int(number)))

        return start

    def _rows(self, part: str) -> Iterator[Row]:
        if self.strings is None:
            self._load_shared()
        cells = _Cells(self)
        for _ in _walk(self._part(part), cells.start, cells.text, cells.end):
            yield from cells.rows
            cells.rows.clear()


class _Cells:
    """Turns the XML events of one sheet into rows of text."""

    def __init__(self, book: _Workbook):
        self.book, self.rows = book, list[Row]()
        self.row = self.column = 0
        self.cells: dict[int, str] = {}
        self.kind, self.style, self.pieces, self.length = "n", 0, list[str](), 0
        self.capture = self.hint = self.formula = False

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "c":
            column = _column(attrs["r"].rstrip("0123456789")) if "r" in attrs else self.column + 1
            if not self.column < column <= MAX_COLUMNS:
                raise ValueError("cells out of order")
            self.column, self.kind, self.style = column, attrs.get("t", "n"), int(attrs.get("s", "0"))
            self.pieces, self.length, self.formula = [], 0, False
        elif tag in ("v", "t"):
            self.capture = not self.hint
        elif tag == "f":
            self.formula = True
        elif tag == "row":
            row = int(attrs.get("r", self.row + 1))
            if not self.row < row <= MAX_ROWS:
                raise ValueError("rows out of order")
            self.row, self.column, self.cells = row, 0, {}
        elif tag == "rPh":
            self.hint = True
        elif tag == "mergeCell":
            self.book.counts["merged"] = self.book.counts.get("merged", 0) + 1

    def text(self, data: str) -> None:
        if self.capture and self.length <= _MAX_TEXT:  # longer is over every cell limit already
            self.pieces.append(data)
            self.length += len(data)

    def end(self, tag: str) -> None:
        if tag in ("v", "t"):
            self.capture = False
        elif tag == "rPh":
            self.hint = False
        elif tag == "c":
            if value := self._value("".join(self.pieces)):
                self.cells[self.column] = value
            elif self.formula and self.kind != "str":
                self.book.counts["unsaved"] = self.book.counts.get("unsaved", 0) + 1
        elif tag == "row":
            self.rows.append((self.row, self.cells))

    def _value(self, text: str) -> str:
        if self.kind in ("inlineStr", "str"):
            return _unescape(text)
        text = text.strip()
        if not text:
            return ""
        if self.kind == "s":
            return self.book.strings[int(text)]
        if self.kind == "b":
            return "true" if text in ("1", "true") else "false"
        if self.kind == "n":
            return _number(text, self.book.kinds[self.style] if self.book.kinds else None, self.book.epoch)
        return text  # an error such as #N/A, or an ISO date


@lru_cache(MAX_COLUMNS)
def _column(letters: str) -> int:
    column = 0
    for letter in letters:
        if not "A" <= letter <= "Z":
            raise ValueError("cell reference")
        column = column * 26 + ord(letter) - 64
    return column


def _unescape(text: str) -> str:
    """Excel spells control characters as _x000D_. Characters that text cannot hold stay spelled out."""
    if "_x" not in text:
        return text
    return _ESCAPE.sub(lambda m: m[0] if (code := int(m[1], 16)) == 0 or 0xD800 <= code <= 0xDFFF else chr(code), text)


# ---------------------------------------------------------------- .xls


def _xls_sheets(path: Path, kind: FileFormat, counts: dict[str, int]) -> list[tuple[str, bool, Callable[[], Iterator[Row]]]]:
    content = path.read_bytes()
    streams = ole_streams(content)
    if "EncryptedPackage" in streams:
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This workbook is protected with a password. Save a copy without one and upload that.")
    stream = streams.get("Workbook") or streams.get("Book")
    if not stream:
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This file is not an Excel workbook. Upload the table as .xlsx or CSV.")
    if any(n.startswith("_VBA_PROJECT") for n in streams):
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This workbook can hold macros, so it is not accepted. Save it as .xlsx and upload that.")
    if kind is FileFormat.XLSX:
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "The name says .xlsx, but this is an older .xls workbook. Give it an .xls name and upload it again.")
    facts = check_workbook(content, *stream)
    del content
    book = calamine.CalamineWorkbook.from_path(path)

    def rows(name: str, found: SheetFacts) -> Iterator[Row]:
        counts.update(errors=found.errors, blank=found.blank_formulas)
        sheet = book.get_sheet_by_name(name)
        top, left = sheet.start or (0, 0)
        for number, values in enumerate(sheet.iter_rows(), start=top + 1):
            yield number, {left + i: text for i, value in enumerate(values, start=1) if value != "" and (text := _xls_text(value))}

    return [(s.name, s.visible == calamine.SheetVisibleEnum.Visible, lambda name=s.name, found=found: rows(name, found))
            for s, found in zip(book.sheets_metadata, facts, strict=True) if s.typ == calamine.SheetTypeEnum.WorkSheet]


def _xls_text(value: object) -> str:
    if isinstance(value, float):
        return _number(repr(value), None, _EPOCH)
    if isinstance(value, timedelta):
        return _clock(round(value.total_seconds() * 1000))
    return text_of(_midnight(value) if isinstance(value, datetime) else value)
