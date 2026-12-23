"""The key for an organization's language model, encrypted with a key that signs nothing else.

    python -m luna_platform.modelkey rotate     seal every stored key again with the first key in LUNA_SEAL_KEY

A sealed key opens only for the organization, provider and address it was entered for. Pointing the
connection at another server makes it unreadable, so a key can never be sent somewhere new.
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
from .settings import seal_keys

BOUND = ("tenant_id", "provider", "address")


def key_id(key: bytes) -> str:
    return hashlib.sha256(b"luna-model-key" + key).hexdigest()[:12]


def _context(row: Row) -> bytes:
    return json.dumps(["model", *(str(row[name]) for name in BOUND)], separators=(",", ":")).encode()


def seal(secret: str, row: Row) -> tuple[bytes, str]:
    """The sealed secret and the ID of the key that sealed it."""
    key, nonce = seal_keys()[0], os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, secret.encode(), _context(row)), key_id(key)


def unseal(row: Row) -> str | None:
    if row["secret"] is None:
        return None
    key = next((k for k in seal_keys() if key_id(k) == row["key_id"]), None)
    if key is None:
        raise LunaError(ErrorCode.CONFLICT, "The key that protects this model's API key is no longer available. Enter the API key again.")
    sealed = bytes(row["secret"])
    try:
        return AESGCM(key).decrypt(sealed[:12], sealed[12:], _context(row)).decode()
    except InvalidTag:
        raise LunaError(ErrorCode.CONFLICT, "The stored API key could not be read. Enter it again.") from None


def rotate() -> int:
    """A connection whose old key is already gone is left as it is; its API key must be entered again."""
    current, count = key_id(seal_keys()[0]), 0
    with tx() as conn:
        for row in conn.execute("SELECT * FROM model_connections WHERE key_id <> %s FOR UPDATE", (current,)).fetchall():
            try:
                sealed, used = seal(unseal(row) or "", row)
            except LunaError:
                continue
            conn.execute("UPDATE model_connections SET secret = %s, key_id = %s WHERE tenant_id = %s", (sealed, used, row["tenant_id"]))
            audit(conn, row["tenant_id"], None, "model.key_rotated", "model_connection", row["tenant_id"])
            count += 1
    return count


if __name__ == "__main__":
    if sys.argv[1:] != ["rotate"]:
        sys.exit(__doc__)
    print({"sealed_again": rotate()})
