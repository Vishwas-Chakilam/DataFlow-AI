"""Checks an older .xls workbook before calamine opens it.

calamine allocates every cell between the first and the last one, so two far-apart cells in a
small file could ask for gigabytes. It also reads error cells as empty. This walks the records,
without interpreting values, to bound the first and count the second.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from luna_domain.errors import ErrorCode, LunaError

MAX_AREA = 8_000_000  # cells between the corners of all sheets together, because calamine opens every sheet at once
_LAST = 0xFFFFFFFA  # larger sector numbers are markers
_CELLS = (0x0006, 0x00BD, 0x00D6, 0x00FD, 0x0203, 0x0204, 0x0205, 0x027E)


@dataclass
class SheetFacts:
    errors: int = 0
    blank_formulas: int = 0


def ole_streams(content: bytes) -> dict[str, tuple[int, int]]:
    """Stream name -> first sector and size, from the container's own directory."""
    directory = _chain(content, struct.unpack_from("<I", content, 48)[0], _sectors(content))
    found = {}
    for at in range(0, len(directory) - 127, 128):
        length, kind = struct.unpack_from("<HB", directory, at + 64)
        if kind in (1, 2, 5) and 2 <= length <= 64:
            name = directory[at : at + length - 2].decode("utf-16-le")
            if name in found and name in ("Workbook", "Book"):
                raise ValueError("two workbooks in one file")
            found[name] = struct.unpack_from("<II", directory, at + 116)
    return found


def _size(content: bytes) -> int:
    shift = struct.unpack_from("<H", content, 30)[0]
    if shift not in (9, 12):
        raise ValueError("sector size")
    return 1 << shift


def _sector(content: bytes, number: int) -> bytes:
    size = _size(content)
    data = content[(number + 1) * size : (number + 2) * size]
    if not data:
        raise EOFError
    return data.ljust(size, b"\0")


def _sectors(content: bytes) -> list[int]:
    """The table that says which sector follows which."""
    numbers = list(struct.unpack_from("<109I", content, 76))
    following, width = struct.unpack_from("<I", content, 68)[0], _size(content) // 4
    while following < _LAST:
        *more, following = struct.unpack(f"<{width}I", _sector(content, following))
        numbers += more
        if len(numbers) * _size(content) > len(content) + 110 * _size(content):
            raise ValueError("sector loop")
    return [n for number in numbers if number < _LAST for n in struct.unpack(f"<{width}I", _sector(content, number))]


def _chain(content: bytes, number: int, table: list[int]) -> bytes:
    out: list[bytes] = []
    while number < _LAST:
        out.append(_sector(content, number))
        if len(out) > len(table):
            raise ValueError("sector loop")
        number = table[number]
    return b"".join(out)


def check_workbook(content: bytes, start: int, size: int) -> list[SheetFacts]:
    """What each sheet holds, in workbook order. Refuses passwords and sheets that would unpack too large."""
    if size < struct.unpack_from("<I", content, 56)[0]:
        raise ValueError("a workbook this small is never written")
    data = _chain(content, start, _sectors(content))[:size]
    order: list[int] = []
    sheets: dict[int, SheetFacts] = {}
    at, depth, here, box, area, before = 0, 0, SheetFacts(), [0, 0, 0, 0], 0, 0
    while at + 4 <= len(data):
        kind, length = struct.unpack_from("<HH", data, at)
        body = at + 4
        if kind == 0x0809:
            depth += 1
            if depth == 1:
                here, box = sheets.setdefault(at, SheetFacts()), [1 << 32, 1 << 16, -1, -1]
                area, before = 0, before + area
        elif kind == 0x000A:
            depth -= 1
        elif kind == 0x002F:
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This workbook is protected with a password. Save a copy without one and upload that.")
        elif kind == 0x0085:
            order.append(struct.unpack_from("<I", data, body)[0])
        elif kind == 0x0200:
            top, bottom, left, right = struct.unpack_from("<IIHH" if length >= 14 else "<4H", data, body)
            if bottom < top or right < left:  # calamine would take this for an enormous sheet
                raise ValueError("sheet size")
            area = max(area, _area(bottom - top, right - left, before))
        elif kind in _CELLS:
            row, column = struct.unpack_from("<HH", data, body)
            last = struct.unpack_from("<H", data, body + length - 2)[0] if kind == 0x00BD else column
            if row < box[0] or column < box[1] or row > box[2] or last > box[3]:
                box = [min(box[0], row), min(box[1], column), max(box[2], row), max(box[3], last)]
                area = max(area, _area(box[2] - box[0] + 1, box[3] - box[1] + 1, before))
            if kind == 0x0205:
                here.errors += data[body + 7]
            elif kind == 0x0006 and data[body + 12 : body + 14] == b"\xff\xff":
                here.errors += data[body + 6] == 2
                here.blank_formulas += data[body + 6] == 3
        at = body + length
    return [sheets[offset] for offset in order]


def _area(rows: int, columns: int, before: int) -> int:
    if before + rows * columns > MAX_AREA:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This older .xls workbook is too large to open, or its filled cells are too far apart. Save it as .xlsx and upload that.")
    return rows * columns
