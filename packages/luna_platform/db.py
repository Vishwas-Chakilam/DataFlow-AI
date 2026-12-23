"""PostgreSQL access and the record helpers used by both the API and activities."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .logs import current_id
from .settings import settings

Row = dict[str, Any]
ENDED = {"completed": "succeeded", "completed_partial": "succeeded", "failed": "failed", "cancelled": "stopped"}  # run status -> how its trigger fared


@lru_cache
def pool() -> ConnectionPool:
    return ConnectionPool(
        settings().database_url, min_size=1, max_size=12, open=True, timeout=15,
        kwargs={"row_factory": dict_row}, check=ConnectionPool.check_connection,
    )


@contextmanager
def tx() -> Iterator[Connection[Row]]:
    """One transaction: commits on success, rolls back on any exception."""
    with pool().connection() as conn:
        yield conn  # type: ignore[misc]


def emit(conn: Connection[Row], tenant_id: UUID | str, run_id: UUID | str, type_: str, data: Row | None = None) -> int:
    """Append a run event. The row lock on `runs` makes sequence numbers gap-free and ordered."""
    row = conn.execute(
        "UPDATE runs SET last_seq = last_seq + 1 WHERE id = %s AND tenant_id = %s RETURNING last_seq",
        (run_id, tenant_id),
    ).fetchone()
    if row is None:
        raise LookupError("run not found")
    conn.execute(
        "INSERT INTO run_events (run_id, seq, tenant_id, type, data) VALUES (%s, %s, %s, %s, %s)",
        (run_id, row["last_seq"], tenant_id, type_, Jsonb(data or {})),
    )
    return row["last_seq"]


def audit(
    conn: Connection[Row], tenant_id: UUID | str, actor_id: UUID | str | None, action: str,
    object_type: str, object_id: UUID | str, detail: Row | None = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_events (tenant_id, actor_id, action, object_type, object_id, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (tenant_id, actor_id, action, object_type, str(object_id), Jsonb(detail or {})),
    )


def enqueue(conn: Connection[Row], tenant_id: UUID | str, topic: str, key: str, payload: Row | None = None) -> None:
    request_id = current_id("request_id")
    conn.execute(
        "INSERT INTO outbox (tenant_id, topic, key, payload) VALUES (%s, %s, %s, %s) ON CONFLICT (topic, key) DO NOTHING",
        (tenant_id, topic, key, Jsonb((payload or {}) | ({"request_id": request_id} if request_id else {}))),
    )


def set_run_status(
    conn: Connection[Row], tenant_id: UUID | str, run_id: UUID | str, status: str,
    error_code: str | None = None, error_message: str | None = None,
) -> bool:
    """Move a run to a status unless it already ended. Returns whether anything changed."""
    changed = conn.execute(
        """UPDATE runs SET status = %(s)s, revision = revision + 1,
                  error_code = coalesce(%(c)s, error_code), error_message = coalesce(%(m)s, error_message),
                  started_at = coalesce(started_at, CASE WHEN %(s)s = 'running' THEN now() END),
                  finished_at = CASE WHEN %(s)s IN ('completed','completed_partial','failed','cancelled') THEN now() END
            WHERE id = %(r)s AND tenant_id = %(t)s AND status <> %(s)s
              AND status NOT IN ('completed','completed_partial','failed','cancelled')""",
        {"s": status, "c": error_code, "m": error_message, "r": run_id, "t": tenant_id},
    ).rowcount
    if changed:
        emit(conn, tenant_id, run_id, "run.status", {"status": status, "error_code": error_code})
        if status in ENDED:
            from .triggers import settle  # it uses this module

            settle(conn, run_id, status)
    return bool(changed)
