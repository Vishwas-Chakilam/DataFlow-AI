"""Typed tables: Parquet, Arrow or Feather, Avro and ORC.

Polars reads Parquet, Arrow and Avro. The sizes an Arrow or Avro file declares are added up
first, because its decoder allocates what the file asks for. ORC is read in small batches.
"""

from __future__ import annotations

import json
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import numpy as np
import polars as pl
import pyorc

from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError

from .common import check_limits
from .source import Fields, Record, readable, text_of
from .unpack import MAX_RATIO, RATIO_FLOOR

_MAX_METADATA = 64 * 1024 * 1024
_UNREADABLE = (pl.Binary, pl.Object, pl.Duration, pl.Unknown)


def _refuse_column(position: int) -> LunaError:
    return LunaError(ErrorCode.UNSUPPORTED_FORMAT, f"Column {position} holds binary, duration or mixed values, which are not supported.")


def _check_expansion(limits: Limits, unpacked: int, packed: int) -> None:
    check_limits(limits, expanded=unpacked)
    if unpacked > RATIO_FLOOR and unpacked > MAX_RATIO * packed:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"This file unpacks to more than {MAX_RATIO} times its size, so it was not opened.")


# ---------------------------------------------------------------- Parquet, Arrow and Avro


@dataclass(frozen=True)
class Column:
    expr: pl.Expr  # the values as text
    dtype: pl.DataType


@dataclass(frozen=True)
class Table:
    label: str
    frame: pl.LazyFrame
    columns: list[Column]
    rows: int

    def text(self, names: list[str]) -> list[pl.Expr]:
        return [c.expr.alias(n) for c, n in zip(self.columns, names, strict=True)]


def open_table(path: Path, kind: FileFormat, fields: Fields) -> Table:
    label = {FileFormat.ARROW: "Arrow", FileFormat.AVRO: "Avro"}.get(kind, "Parquet")
    with readable(label):
        if kind is FileFormat.AVRO:
            _check_avro(path, fields.limits)
            frame = pl.read_avro(path).lazy()
        elif kind is FileFormat.ARROW:
            stream = _check_arrow(path, fields.limits)
            frame = pl.read_ipc_stream(path).lazy() if stream else pl.scan_ipc(path)
        else:
            frame = pl.scan_parquet(path)
        schema = frame.collect_schema()
        rows = frame.select(pl.len()).collect().item() if schema else 0
    if not schema:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file has no columns.")
    names, columns = [], []
    for position, (name, dtype) in enumerate(schema.items(), start=1):
        column = pl.col(name)
        parts = [(name, column, dtype)]
        if isinstance(dtype, pl.Struct) and dtype.fields:
            parts = [(f"{name}.{f.name}", column.struct.field(f.name), f.dtype) for f in dtype.fields]
        for title, expr, inner in parts:
            if not _supported(inner):
                raise _refuse_column(position)
            names.append(title)
            columns.append(Column(_as_text(expr, inner), inner))
    if len(names) > fields.limits.max_columns:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"This file has more than {fields.limits.max_columns} columns.")
    fields.add_header(names)
    if rows == 0:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file has column names but no data rows.")
    check_limits(fields.limits, rows=rows)
    return Table(label, frame, columns, rows)


def _supported(dtype: pl.DataType, nested: bool = False) -> bool:
    if isinstance(dtype, pl.Struct):
        return all(_supported(f.dtype, True) for f in dtype.fields)
    if isinstance(dtype, (pl.List, pl.Array)):
        return _supported(dtype.inner, True)
    # Nested values pass through Python, whose clock stops at microseconds.
    return dtype not in _UNREADABLE and not (nested and isinstance(dtype, pl.Datetime) and dtype.time_unit == "ns")


def _as_text(column: pl.Expr, dtype: pl.DataType) -> pl.Expr:
    if dtype.is_nested():
        return column.map_batches(
            lambda s: pl.Series(s.name, [text_of(v) for v in s.to_list()], dtype=pl.String), return_dtype=pl.String, is_elementwise=True)
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone:
            column = column.dt.convert_time_zone("UTC").dt.strftime("%Y-%m-%dT%H:%M:%S%.fZ")
        else:
            column = column.dt.strftime("%Y-%m-%dT%H:%M:%S%.f")
    elif dtype == pl.Date:
        column = column.dt.strftime("%Y-%m-%d")
    return column.cast(pl.String).fill_null("")


def _exactly(handle: IO[bytes], size: int) -> bytes:
    if not 0 <= size <= _MAX_METADATA:
        raise ValueError("implausible size")
    data = handle.read(size)
    if len(data) != size:
        raise EOFError
    return data


def _check_arrow(path: Path, limits: Limits) -> bool:
    """Add up the unpacked size and rows of every record batch. Returns whether this is a stream."""
    size, unpacked, rows = path.stat().st_size, 0, 0
    with path.open("rb") as handle:
        stream = handle.read(6) != b"ARROW1"
        for message, start in _arrow_stream(handle, size) if stream else _arrow_blocks(handle, size):
            kind, batch = message.number(1, "<B"), message.table(2)
            if kind == 2 and batch:  # a dictionary wraps a batch
                batch = batch.table(1)
            if kind not in (2, 3) or not batch:
                continue
            rows += batch.number(0, "<q") if kind == 3 else 0
            for offset, stored in batch.structs(2, "<qq"):
                declared = stored
                if batch.table(3) and stored >= 8:
                    handle.seek(start + offset)
                    declared = struct.unpack("<q", _exactly(handle, 8))[0]
                    declared = stored if declared == -1 else declared  # -1 marks a buffer kept uncompressed
                if declared < 0:
                    raise ValueError("negative size")
                unpacked += declared
            check_limits(limits, rows=rows)
            _check_expansion(limits, unpacked, size)
    return stream


def _arrow_message(handle: IO[bytes]) -> _Flat | None:
    prefix = handle.read(4)
    if prefix == b"\xff\xff\xff\xff":
        prefix = handle.read(4)
    length = struct.unpack("<i", prefix)[0] if prefix else 0
    return _Flat.root(_exactly(handle, length)) if length else None


def _arrow_stream(handle: IO[bytes], size: int) -> Iterator[tuple[_Flat, int]]:
    """Each message of a stream, and where its data starts."""
    handle.seek(0)
    while message := _arrow_message(handle):
        start, body = handle.tell(), message.number(3, "<q")
        if body < 0 or start + body > size:
            raise EOFError
        yield message, start
        handle.seek(start + body)


def _arrow_blocks(handle: IO[bytes], size: int) -> Iterator[tuple[_Flat, int]]:
    """The same for a file, whose last bytes list the messages a reader will use."""
    handle.seek(size - 10)
    length = struct.unpack("<i", handle.read(4))[0]
    handle.seek(size - 10 - length)
    footer = _Flat.root(_exactly(handle, length))
    for field in (2, 3):
        for offset, header, _body in footer.structs(field, "<qi4xq"):
            handle.seek(offset)
            if message := _arrow_message(handle):
                yield message, offset + header


class _Flat:
    """The few FlatBuffers reads needed to see an Arrow batch's sizes."""

    def __init__(self, data: bytes, at: int):
        self.data, self.at = data, at
        self.fields = at - struct.unpack_from("<i", data, at)[0]
        self.width = struct.unpack_from("<H", data, self.fields)[0]

    @classmethod
    def root(cls, data: bytes) -> _Flat:
        return cls(data, struct.unpack_from("<I", data)[0])

    def _find(self, field: int) -> int | None:
        slot = 4 + 2 * field
        offset = struct.unpack_from("<H", self.data, self.fields + slot)[0] if slot < self.width else 0
        return self.at + offset if offset else None

    def number(self, field: int, layout: str) -> int:
        at = self._find(field)
        return struct.unpack_from(layout, self.data, at)[0] if at is not None else 0

    def _follow(self, field: int) -> int | None:
        at = self._find(field)
        return at + struct.unpack_from("<I", self.data, at)[0] if at is not None else None

    def table(self, field: int) -> _Flat | None:
        at = self._follow(field)
        return _Flat(self.data, at) if at is not None else None

    def structs(self, field: int, layout: str) -> Iterator[tuple[int, ...]]:
        at = self._follow(field)
        if at is not None:
            count = struct.unpack_from("<I", self.data, at)[0]
            yield from struct.iter_unpack(layout, self.data[at + 4 : at + 4 + struct.calcsize(layout) * count])


def _check_avro(path: Path, limits: Limits) -> None:
    """Walk the blocks and measure what they unpack to, holding none of it."""
    size, unpacked, rows = path.stat().st_size, 0, 0
    with path.open("rb") as handle:
        handle.seek(4)
        meta: dict[bytes, bytes] = {}
        while count := _varint(handle):
            if count < 0:
                _varint(handle)
            for _ in range(abs(count)):
                key = _exactly(handle, _varint(handle))
                meta[key] = _exactly(handle, _varint(handle))
        sync, codec = _exactly(handle, 16), meta.get(b"avro.codec", b"null")
        if codec not in (b"null", b"deflate", b"snappy"):
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This Avro file uses a compression that is not supported. Save it with deflate, snappy or none.")
        _check_avro_schema(json.loads(meta[b"avro.schema"]))
        while handle.tell() < size:
            count, length = _varint(handle), _varint(handle)
            end = handle.tell() + length
            if count < 0 or length < 0 or end + 16 > size:
                raise EOFError
            rows += count
            check_limits(limits, rows=rows)
            if codec == b"snappy":
                unpacked += _varint(handle, signed=False)
            elif codec == b"null":
                unpacked += length
            else:
                inflate, left = zlib.decompressobj(-15), length
                while left and not inflate.eof:
                    data = handle.read(min(left, 1 << 16))
                    left -= len(data)
                    while data:
                        unpacked += len(inflate.decompress(data, 1 << 20))
                        data = inflate.unconsumed_tail
                        _check_expansion(limits, unpacked, size)
            _check_expansion(limits, unpacked, size)
            handle.seek(end)
            if _exactly(handle, 16) != sync:
                raise ValueError("block marker")


def _varint(handle: IO[bytes], signed: bool = True) -> int:
    value = shift = 0
    while True:
        byte = _exactly(handle, 1)[0]
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return (value >> 1) ^ -(value & 1) if signed else value
        if shift > 63:
            raise ValueError("number too long")


def _check_avro_schema(schema: Any) -> None:
    fields = schema.get("fields") if isinstance(schema, dict) and schema.get("type") == "record" else None
    if fields is None:
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This Avro file does not hold a table of records.")
    for position, item in enumerate(fields, start=1):
        kind = item["type"]
        if isinstance(kind, list) and len([k for k in kind if k != "null"]) != 1 or '"map"' in json.dumps(kind):
            raise _refuse_column(position)


# ---------------------------------------------------------------- ORC


class _Timestamp(pyorc.converters.TimestampConverter):
    @staticmethod
    def from_orc(seconds: int, nanoseconds: int, _timezone: Any) -> str:
        """Text, because a Python datetime would drop the nanoseconds."""
        text = str(np.datetime64(seconds, "s"))
        return f"{text}.{nanoseconds:09d}".rstrip("0") if nanoseconds else text


class _Instant(_Timestamp):
    @staticmethod
    def from_orc(seconds: int, nanoseconds: int, _timezone: Any) -> str:
        return _Timestamp.from_orc(seconds, nanoseconds, None) + "Z"


class _Date(pyorc.converters.DateConverter):
    @staticmethod
    def from_orc(days: int) -> str:
        return str(np.datetime64(days, "D"))


_K = pyorc.TypeKind
_CONVERTERS = {_K.TIMESTAMP: _Timestamp, _K.TIMESTAMP_INSTANT: _Instant, _K.DATE: _Date}


def _orc_supported(kind: pyorc.TypeDescription) -> bool:
    if kind.kind in (_K.BINARY, _K.UNION):
        return False
    inner = list(kind.fields.values()) if kind.kind is _K.STRUCT else [
        getattr(kind, name) for name in ("type", "key", "value") if isinstance(getattr(kind, name, None), pyorc.TypeDescription)]
    return all(map(_orc_supported, inner))


def orc_rows(handle: IO[bytes], fields: Fields) -> tuple[int, Iterator[Record]]:
    """The declared row count, and each row as text."""
    with readable("ORC"):
        reader = pyorc.Reader(handle, struct_repr=pyorc.StructRepr.DICT, converters=_CONVERTERS)
        total, schema = len(reader), reader.schema
        if schema.kind is not _K.STRUCT or not schema.fields:
            raise LunaError(ErrorCode.EMPTY_FILE, "This file has no columns.")
        names, columns = [], []
        for position, (name, kind) in enumerate(schema.fields.items(), start=1):
            if not _orc_supported(kind):
                raise _refuse_column(position)
            inner = list(kind.fields.items()) if kind.kind is _K.STRUCT else []
            names += [f"{name}.{k}" for k, _ in inner] or [name]
            columns += [(name, k, t.kind is _K.FLOAT) for k, t in inner] or [(name, None, kind.kind is _K.FLOAT)]
    fields.add_header(names)
    if total == 0:
        raise LunaError(ErrorCode.EMPTY_FILE, "This file has column names but no data rows.")
    check_limits(fields.limits, rows=total)
    return total, _orc_records(reader, columns)


def _orc_records(reader: pyorc.Reader, columns: list[tuple[str, str | None, bool]]) -> Iterator[Record]:
    with readable("ORC"):
        for number, row in enumerate(reader, start=1):
            cells = []
            for name, inner, single in columns:
                value = row[name] if inner is None else (row[name] or {}).get(inner)
                cells.append(str(np.float32(value)) if single and value is not None else text_of(value))
            yield Record(number, None, "unsupported_character") if any("\x00" in c for c in cells) else Record(number, cells)
