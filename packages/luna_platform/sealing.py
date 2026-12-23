"""Credentials for customers' data stores, encrypted with a key that signs nothing else.

    python -m luna_platform.sealing rotate     seal every stored credential again with the first key

A sealed value only opens for the tenant, connection and address it was entered for, so moving it
to another row, or pointing the row at another server, makes it unreadable.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from luna_domain.errors import ErrorCode, LunaError

from .db import Row, audit, tx
from .settings import connector_settings

BOUND = ("tenant_id", "id", "kind", "host", "port", "username", "tls")
TABLES = {"connections": "connection", "memory_stores": "memory_store"}  # where sealed credentials are kept


def key_id(key: bytes) -> str:
    return hashlib.sha256(b"luna-connection-key" + key).hexdigest()[:12]


def _context(row: Row) -> bytes:
    return json.dumps([str(row.get(name, "")) for name in BOUND], separators=(",", ":")).encode()


def seal(secret: str, row: Row) -> tuple[bytes, str]:
    """The sealed secret and the ID of the key that sealed it."""
    keys = connector_settings().keys
    if not keys:
        raise LunaError(ErrorCode.CONNECTOR_OFF, "Connections are switched off.")
    nonce = os.urandom(12)
    return nonce + AESGCM(keys[0]).encrypt(nonce, secret.encode(), _context(row)), key_id(keys[0])


def unseal(row: Row) -> str:
    key = next((k for k in connector_settings().keys if key_id(k) == row["key_id"]), None)
    if key is None:
        raise LunaError(ErrorCode.SOURCE_LOGIN_FAILED, "The key that protects this password is no longer available. Enter the password again.")
    sealed = bytes(row["secret"])
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], _context(row)).decode()
    except InvalidTag:
        raise LunaError(ErrorCode.SOURCE_LOGIN_FAILED, "The stored password could not be read. Enter it again.") from None


def rotate() -> int:
    """Connections whose old key is already gone are left as they are; their password must be entered again."""
    current, count = key_id(connector_settings().keys[0]), 0
    with tx() as conn:
        for table, kind in TABLES.items():
            if conn.execute("SELECT to_regclass(%s) AS it", (table,)).fetchone()["it"] is None:  # type: ignore[index]
                continue
            for row in conn.execute(f"SELECT * FROM {table} WHERE key_id <> %s FOR UPDATE", (current,)).fetchall():  # noqa: S608
                try:
                    sealed, used = seal(unseal(row), row)
                except LunaError:
                    continue
                conn.execute(f"UPDATE {table} SET secret = %s, key_id = %s WHERE id = %s", (sealed, used, row["id"]))  # noqa: S608
                audit(conn, row["tenant_id"], None, f"{kind}.key_rotated", kind, row["id"])
                count += 1
    return count


if __name__ == "__main__":
    if sys.argv[1:] != ["rotate"]:
        sys.exit(__doc__)
    print({"sealed_again": rotate()})
