"""ClamAV client (INSTREAM). Any outcome other than an explicit OK fails closed."""

from __future__ import annotations

import socket
import struct
from datetime import UTC, datetime
from pathlib import Path

from luna_domain.errors import ErrorCode, LunaError

CHUNK = 256 * 1024


def scan(path: Path, address: str) -> None:
    """Return normally only when the scanner says the file is clean."""
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=5) as conn, path.open("rb") as handle:
            # Silence is retried by the caller, so a small file must not wait as long as the largest one may need.
            conn.settimeout(20 + path.stat().st_size / 1_000_000)
            conn.sendall(b"zINSTREAM\0")
            while chunk := handle.read(CHUNK):
                conn.sendall(struct.pack("!L", len(chunk)) + chunk)
            conn.sendall(struct.pack("!L", 0))
            reply = b""
            while not reply.endswith(b"\0") and (part := conn.recv(4096)):
                reply += part
    except OSError as exc:
        raise LunaError(ErrorCode.SCANNER_UNAVAILABLE, "The malware scanner is not responding.") from exc
    verdict = reply.rstrip(b"\0").decode("ascii", "replace")
    if verdict == "stream: OK":
        return
    if verdict.endswith("FOUND"):
        raise LunaError(ErrorCode.MALWARE_DETECTED, "The malware scanner flagged this file.")
    raise LunaError(ErrorCode.SCANNER_UNAVAILABLE, "The malware scan was inconclusive.")


def signatures(address: str) -> tuple[str, datetime | None]:
    """The scanner's version and when its signatures were published. Raises OSError when it does not answer."""
    host, _, port = address.rpartition(":")
    with socket.create_connection((host, int(port)), timeout=5) as conn:
        conn.settimeout(5)
        conn.sendall(b"zVERSION\0")
        reply = b""
        while not reply.endswith(b"\0") and len(reply) < 512 and (part := conn.recv(512)):
            reply += part
    # "ClamAV 1.5.5/28210/Sun Dec 13 06:26:32 2026", or the first part alone before signatures are loaded
    version, _, rest = reply.rstrip(b"\0\n").decode("ascii", "replace").partition("/")
    if not version.startswith("ClamAV"):
        raise OSError("unexpected answer")
    try:
        return version[:40], datetime.strptime(rest.partition("/")[2], "%a %b %d %H:%M:%S %Y").replace(tzinfo=UTC)
    except ValueError:
        return version[:40], None
