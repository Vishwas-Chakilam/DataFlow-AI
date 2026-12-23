"""An organization's choice of vector store, as rows in PostgreSQL. Nothing here opens a connection to a store.

Built in is the default and needs no row. Another store is filled in the background while the old one keeps answering;
the memory service switches over when nothing is left to send, and then empties the one that was replaced.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from psycopg import Connection

from luna_domain.errors import ErrorCode, LunaError

from .db import Row, audit
from .sealing import seal

Id = UUID | str
NAMES = {"qdrant": "Qdrant", "pinecone": "Pinecone"}
DEFAULT_PORT = {"qdrant": 6333, "pinecone": 443}
COLLECTION = "dataflowai-memory"


def _invalid(field: str, message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": field, "message": message}]})


def parse_address(kind: str, url: str) -> tuple[str, int, bool]:
    """(host, port, encrypted) of what an admin typed or pasted."""
    text = url.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        host, port = (parts.hostname or "").rstrip("."), parts.port or DEFAULT_PORT[kind]
    except ValueError:
        raise _invalid("url", "This is not a web address.") from None
    if parts.scheme not in ("https", "http") or not host or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise _invalid("url", "Enter only the server's address, for example https://my-server:6333.")
    if kind == "pinecone" and (parts.scheme != "https" or not host.endswith(".pinecone.io")):
        raise _invalid("url", "Paste the index host from the Pinecone console. It ends with .pinecone.io.")
    return host, port, parts.scheme == "https"


def statement(kind: str, host: str) -> str:
    """What an admin agrees to, word for word. It is stored with the store and in the audit log."""
    return (
        f"{NAMES[kind]} at {host} will receive three things for every memory: a list of 384 numbers worked out here from the memory's text, the memory's random ID, "
        "and one random ID that stands for our organization. It also receives such numbers for each search. It never receives the text, column names, people's names or files. "
        "Someone who has the numbers could still guess roughly what a memory is about. Everything stored there is deleted when we stop using it.")


def add(conn: Connection[Row], tenant_id: Id, user_id: Id, *, kind: str, address: tuple[str, int, bool], key: str | None, collection: str, agreed: str) -> Any:
    host, port, tls = address
    if agreed != statement(kind, host):
        raise _invalid("agreed", "Read and confirm what this store will receive.")
    if kind == "pinecone" and not key:
        raise _invalid("api_key", "Pinecone needs an API key.")
    # Waits for changes to memories that are under way and holds new ones back for a moment, so none is missed in between.
    conn.execute("LOCK TABLE memories IN SHARE MODE")
    if conn.execute("SELECT 1 FROM memory_stores WHERE tenant_id = %s AND status = 'indexing'", (tenant_id,)).fetchone():
        raise LunaError(ErrorCode.CONFLICT, "Another store is still being filled. Wait for it, or cancel it first.")
    collection = collection if kind == "qdrant" else ""
    same = conn.execute("SELECT status FROM memory_stores WHERE tenant_id = %s AND host = %s AND port = %s AND collection = %s AND status IN ('active', 'removing')",
                        (tenant_id, host, port, collection)).fetchone()
    if same:
        raise LunaError(ErrorCode.CONFLICT, "You already use this store." if same["status"] == "active" else
                        "This store is still being emptied. Wait until that is done, or choose another collection.")
    row = conn.execute(
        "INSERT INTO memory_stores (tenant_id, kind, host, port, tls, collection, statement, agreed_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (tenant_id, kind, host, port, tls, collection, agreed, user_id)).fetchone()
    assert row
    if key:
        _seal(conn, row, key)
    conn.execute("INSERT INTO memory_sync (store_id, memory_id) SELECT %s, id FROM memories WHERE tenant_id = %s AND vector IS NOT NULL", (row["id"], tenant_id))
    audit(conn, tenant_id, user_id, "memory.store_added", "memory_store", row["id"], {"kind": kind, "host": host, "port": port, "agreed": agreed})
    _wake(conn)
    return row["id"]


def _seal(conn: Connection[Row], row: Row, key: str) -> None:
    secret, key_id = seal(key, row)
    conn.execute("UPDATE memory_stores SET secret = %s, key_id = %s WHERE id = %s", (secret, key_id, row["id"]))


def _wake(conn: Connection[Row]) -> None:
    conn.execute("SELECT pg_notify('luna_memory', '')")


def _store(conn: Connection[Row], tenant_id: Id, store_id: Id, *states: str) -> Row:
    row = conn.execute("SELECT * FROM memory_stores WHERE id = %s AND tenant_id = %s FOR UPDATE", (store_id, tenant_id)).fetchone()
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This store was not found.")
    if row["status"] not in states:
        raise LunaError(ErrorCode.CONFLICT, "This store has moved on in the meantime. Look at it again.")
    return row


def renew_key(conn: Connection[Row], tenant_id: Id, user_id: Id, store_id: Id, key: str) -> None:
    row = _store(conn, tenant_id, store_id, "indexing", "active", "removing")
    _seal(conn, row, key)
    conn.execute("UPDATE memory_stores SET next_at = now(), attempts = 0 WHERE id = %s", (store_id,))
    audit(conn, tenant_id, user_id, "memory.store_key_changed", "memory_store", store_id)
    _wake(conn)


def stop(conn: Connection[Row], tenant_id: Id, user_id: Id, store_id: Id) -> None:
    """Stop using a store, or stop filling it. What it holds of ours is then deleted there."""
    row = _store(conn, tenant_id, store_id, "indexing", "active")
    conn.execute("UPDATE memory_stores SET status = 'removing', stopped_at = now(), next_at = now(), attempts = 0 WHERE id = %s", (store_id,))
    audit(conn, tenant_id, user_id, "memory.store_stopped", "memory_store", store_id, {"kind": row["kind"], "host": row["host"]})
    _wake(conn)


def abandon(conn: Connection[Row], tenant_id: Id, user_id: Id, store_id: Id) -> None:
    """Give up deleting from a store that is gone for good. The key is destroyed, and what was left there is on record."""
    row = _store(conn, tenant_id, store_id, "removing")
    conn.execute("UPDATE memory_stores SET status = 'abandoned', secret = NULL, key_id = NULL, ended_at = now() WHERE id = %s", (store_id,))
    conn.execute("DELETE FROM memory_sync WHERE store_id = %s", (store_id,))
    audit(conn, tenant_id, user_id, "memory.store_abandoned", "memory_store", store_id, {"kind": row["kind"], "host": row["host"], "may_still_hold": row["holds"]})


def copies(conn: Connection[Row], tenant_id: Id, dataset_version_id: Id) -> Row:
    """How many memories of a dataset have a copy outside: `to_remove` where it will still be deleted, `may_remain` where an
    admin gave up on that. Call this before the memories are deleted."""
    row = conn.execute(
        """SELECT count(DISTINCT m.id) FILTER (WHERE s.status <> 'abandoned') AS to_remove, count(DISTINCT m.id) FILTER (WHERE s.status = 'abandoned') AS may_remain
             FROM memory_sources x JOIN memories m ON m.id = x.memory_id
             JOIN memory_stores s ON s.tenant_id = m.tenant_id AND s.status <> 'removed' AND m.created_at < coalesce(s.stopped_at, 'infinity')
            WHERE x.tenant_id = %s AND x.dataset_version_id = %s""", (tenant_id, dataset_version_id)).fetchone()
    assert row
    return row


def overview(conn: Connection[Row], tenant_id: Id) -> list[Row]:
    """Stores in use or still being emptied, with how much is left to do in each."""
    return conn.execute(
        """SELECT s.*, u.display_name AS agreed_by_name,
                  (SELECT count(*) FROM memories m WHERE m.tenant_id = s.tenant_id) AS total,
                  (SELECT count(*) FROM memories m WHERE m.tenant_id = s.tenant_id AND (m.vector IS NULL
                     OR EXISTS (SELECT 1 FROM memory_sync y WHERE y.store_id = s.id AND y.memory_id = m.id))) AS to_send,
                  (SELECT count(*) FROM memory_sync y WHERE y.store_id = s.id AND NOT EXISTS (SELECT 1 FROM memories m WHERE m.id = y.memory_id)) AS to_remove
             FROM memory_stores s JOIN users u ON u.id = s.agreed_by
            WHERE s.tenant_id = %s AND s.status IN ('indexing', 'active', 'removing') ORDER BY s.agreed_at DESC""", (tenant_id,)).fetchall()
