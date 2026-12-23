"""Decide what an uploaded file really is, and unpack it with a bound on what comes out.

Detection uses the content. A file whose content does not match its name is refused with the
reason, except that a compressed text table is unpacked whether or not its name says so.
"""

from __future__ import annotations

import bz2
import contextlib
import gzip
import io
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from backports import zstd

from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.formats import FORMATS, format_of, refusal

MAX_RATIO = 200  # real tables rarely pass 50; a bomb is in the thousands
RATIO_FLOOR = 16 * 1024 * 1024  # small files may be very repetitive
_CHUNK = 1 << 20

_ZIP, _OLE = "a zip or Office file", "an older Office file"
_SIGNATURES = (
    (b"PK\x03\x04", _ZIP), (b"PK\x05\x06", _ZIP), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", _OLE),
    (b"PAR1", "a Parquet file"), (b"ARROW1", "an Arrow file"), (b"\xff\xff\xff\xff", "an Arrow stream"), (b"Obj\x01", "an Avro file"),
    (b"\x1f\x8b", "gzip"), (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"FEA1", "a Feather version 1 file"), (b"%PDF", "a PDF"), (b"{\\rtf", "a text document"),
    (b"\x89PNG", "an image"), (b"\xff\xd8\xff", "an image"), (b"GIF8", "an image"),
    (b"\xfd7zXZ\x00", "an archive"), (b"7z\xbc\xaf", "an archive"), (b"Rar!\x1a", "an archive"), (b"SQLite format 3\x00", "a database"),
)
_BINARY = {
    FileFormat.PARQUET: {"a Parquet file"}, FileFormat.ARROW: {"an Arrow file", "an Arrow stream"}, FileFormat.AVRO: {"an Avro file"},
    FileFormat.ORC: {"an ORC file"}, FileFormat.XLSX: {_ZIP, _OLE}, FileFormat.XLS: {_OLE}, FileFormat.ZIP: {_ZIP},
}
_COMPRESSION: dict[str, Callable[[Path], IO[bytes]]] = {"gzip": gzip.open, "bzip2": bz2.open, "zstd": zstd.open}
_MARKUP = re.compile(rb"\s*<(?:!doctype|html|\?xml|table)", re.IGNORECASE)
_JSON = re.compile(rb'\s*(?:\[\s*\{|\{\s*")')


def signature(head: bytes, tail: bytes = b"") -> str | None:
    if re.match(rb"BZh[1-9]1AY&SY", head):
        return "bzip2"
    if head.startswith(b"ORC") and tail[-4:-1] == b"ORC":  # a CSV may start with these letters too
        return "an ORC file"
    return next((name for magic, name in _SIGNATURES if head.startswith(magic)), None)


class _Bounded(io.RawIOBase):
    """Stops reading once too much has been unpacked, before the data goes anywhere else."""

    def __init__(self, inner: IO[bytes], packed: int, limits: Limits):
        self._inner, self._packed, self._most, self._count = inner, max(1, packed), limits.max_expanded_bytes, 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        try:
            data = self._inner.read(len(buffer))
        except (MemoryError, LunaError):
            raise
        except Exception:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "This compressed file is damaged or cut short.") from None
        self._count += len(data)
        if self._count > self._most:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This file is too large once it is unpacked.")
        if self._count > RATIO_FLOOR and self._count > MAX_RATIO * self._packed:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"This file unpacks to more than {MAX_RATIO} times its size, so it was not opened.")
        buffer[: len(data)] = data
        return len(data)

    def close(self) -> None:
        if not self.closed:
            self._inner.close()
        super().close()


@dataclass(frozen=True)
class Packed:
    """Compressed bytes that open like a Path, unpacked while they are read and never written to disk."""

    source: Callable[[], IO[bytes]]
    packed: int
    limits: Limits

    def open(self, mode: str = "r", encoding: str | None = None, newline: str | None = None) -> IO:
        try:
            raw = io.BufferedReader(_Bounded(self.source(), self.packed, self.limits), _CHUNK)
        except (OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError):
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "This compressed file is damaged or cut short.") from None
        return raw if "b" in mode else io.TextIOWrapper(raw, encoding=encoding, newline=newline)


@dataclass(frozen=True)
class Opened:
    path: Path | Packed  # Packed only for text formats
    format: FileFormat
    compression: str | None = None


def _refuse(message: str) -> LunaError:
    return LunaError(ErrorCode.UNSUPPORTED_FORMAT, message)


def _ends(path: Path) -> tuple[bytes, bytes]:
    with path.open("rb") as handle:
        head = handle.read(1024)
        handle.seek(max(0, path.stat().st_size - 16))
        return head, handle.read()


def _check_text(head: bytes, kind: FileFormat, found: str | None) -> None:
    if found:
        raise _refuse(f"This looks like {found}, not text. Give the file its real name and upload it again, or save the table as CSV.")
    if _MARKUP.match(head):
        raise _refuse("This looks like a web page or XML, not a table. Open it in a spreadsheet and save it as .xlsx or CSV.")
    if kind is FileFormat.CSV and _JSON.match(head):
        raise _refuse("This looks like JSON. Give the file a .json or .jsonl name and upload it again.")


@contextlib.contextmanager
def opened(path: Path, kind: FileFormat, limits: Limits) -> Iterator[Opened]:
    if path.stat().st_size == 0:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file is empty.")
    if path.stat().st_size > limits.max_expanded_bytes:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This file is too large.")
    head, tail = _ends(path)
    found = signature(head, tail)
    if kind is FileFormat.ZIP and found == _ZIP:
        with open_zip(path, limits) as archive, tempfile.TemporaryDirectory(prefix="unzip-", ignore_cleanup_errors=True) as folder:
            member, inner = _only_member(archive)
            packed = Packed(lambda: archive.open(member), member.compress_size, limits)
            if FORMATS[inner].text:
                with packed.open("rb") as handle:
                    start = handle.read(1024)
                _check_text(start, inner, signature(start))
                yield Opened(packed, inner, "zip")
                return
            # This one goes to disk, so it may be no larger than the same file uploaded on its own.
            packed = Packed(packed.source, packed.packed, limits.model_copy(update={"max_expanded_bytes": limits.max_upload_bytes}))
            target = Path(folder) / "table"  # the name inside the archive is never used as a path
            with packed.open("rb") as handle, target.open("wb") as out:
                shutil.copyfileobj(handle, out, _CHUNK)
            with opened(target, inner, limits) as item:
                yield Opened(item.path, item.format, "zip")
        return
    if kind in _BINARY:
        if found not in _BINARY[kind]:
            label = FORMATS[kind].label
            if found or _MARKUP.match(head):
                raise _refuse(f"The name says {label}, but the content looks like {found or 'a web page or XML'}. Upload it with its real name.")
            raise LunaError(ErrorCode.STRUCTURE_INVALID, f"This {label} file is damaged or not readable.")
        yield Opened(path, kind)
    elif found in _COMPRESSION:
        packed = Packed(lambda: _COMPRESSION[found](path), path.stat().st_size, limits)
        with packed.open("rb") as handle:
            start = handle.read(1024)
        _check_text(start, kind, signature(start))
        yield Opened(packed, kind, found)
    else:
        _check_text(head, kind, found)
        yield Opened(path, kind)


def open_zip(path: Path, limits: Limits) -> zipfile.ZipFile:
    """Checks that hold for every zip, workbooks included, before anything in it is read."""
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This looks like a spreadsheet or zip file, but it is damaged and cannot be opened.") from None
    problem = None
    items = archive.infolist()
    if any(i.flag_bits & 1 for i in items):
        problem = _refuse("This file is protected with a password. Save a copy without one and upload that.")
    elif any(i.filename.startswith(("/", "\\")) or ".." in re.split(r"[/\\]", i.filename) or ":" in i.filename for i in items):
        problem = LunaError(ErrorCode.STRUCTURE_INVALID, "This archive holds names that point outside it, so it was not opened.")
    elif len({i.filename for i in items}) != len(items):
        problem = LunaError(ErrorCode.STRUCTURE_INVALID, "This archive holds the same name twice, so it was not opened.")
    elif any(i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for i in items):
        problem = _refuse("This archive uses a compression method that is not supported. Create it again as a normal zip.")
    elif sum(i.file_size for i in items) > limits.max_expanded_bytes:
        problem = LunaError(ErrorCode.LIMIT_EXCEEDED, "This file is too large once it is unpacked.")
    if problem:
        archive.close()
        raise problem
    return archive


def _only_member(archive: zipfile.ZipFile) -> tuple[zipfile.ZipInfo, FileFormat]:
    names = archive.namelist()
    if "[Content_Types].xml" in names:
        raise _refuse("This is an Office file, not a zip of tables. If it is a workbook, give it an .xlsx name and upload it again.")
    items = [i for i in archive.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")
             and not i.filename.rsplit("/", 1)[-1].startswith(".")]
    if not items:
        raise LunaError(ErrorCode.EMPTY_FILE, "This zip holds no files.")
    if len(items) > 1:
        raise _refuse(f"This zip holds {len(items):,} files. Upload a zip with exactly one table, or each table on its own.")
    name = items[0].filename.rsplit("/", 1)[-1]
    inner = format_of(name)
    if inner is FileFormat.ZIP or name.lower().endswith((".gz", ".bz2", ".zst")):
        raise _refuse("This zip holds another archive. Upload the table itself, or a zip that holds only the table.")
    if inner is None:
        raise _refuse(f"The file in this zip cannot be used. {refusal(name)}")
    return items[0], inner
