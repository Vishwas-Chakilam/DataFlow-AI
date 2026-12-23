"""Small, safe and reproducible ZIP files."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from luna_domain.errors import ErrorCode, LunaError

MAX_ENTRY_BYTES = 256 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
_EPOCH = (1980, 1, 1, 0, 0, 0)


def write_zip(files: dict[str, bytes]) -> bytes:
    """Same content in, same bytes out: fixed order, timestamps, permissions and platform."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, _EPOCH)
            info.create_system = 3
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name])
    return buffer.getvalue()


def read_zip(path: Path, allowed: re.Pattern[str]) -> dict[str, bytes]:
    """Read the members into memory, provided every name is an expected one. Nothing is extracted by name."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = [e.filename for e in entries]
            if len(set(names)) != len(names) or not names or not all(allowed.fullmatch(n) for n in names):
                raise LunaError(ErrorCode.STRUCTURE_INVALID, "The model file does not have the expected contents.")
            if any(e.file_size > MAX_ENTRY_BYTES for e in entries) or sum(e.file_size for e in entries) > MAX_TOTAL_BYTES:
                raise LunaError(ErrorCode.LIMIT_EXCEEDED, "The model file is too large.")
            return {e.filename: archive.read(e) for e in entries}  # read() enforces the declared size and CRC
    except (zipfile.BadZipFile, OSError, EOFError):
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "The model file could not be read.") from None
