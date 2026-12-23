"""Requests, answers and their events. The rows here are the only link between the API and Luna's two services."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from luna_domain.assistant import STAND_IN, Source, Step
from luna_domain.errors import ErrorCode, LunaError

from .db import Row, tx
from .identity import Principal
from .runs import one

Id = UUID | str
LEASE_SECONDS = 20
OPEN = ("waiting", "answering")
INTERRUPTED = "Luna's service restarted while answering. Ask again to retry."


def worker_name() -> str:
    return os.environ.get("HOSTNAME", "local") + f":{os.getpid()}"


# --- requests ---------------------------------------------------------------------------------

def submit(conn: Any, tenant_id: Id, kind: str, payload: Row | None = None, *, user_id: Id | None = None, session: bytes | None = None, message_id: Id | None = None) -> str:
    row = conn.execute(
        "INSERT INTO luna_requests (tenant_id, kind, payload, user_id, session_hash, message_id) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (tenant_id, kind, Jsonb(payload or {}), user_id, session, message_id)).fetchone()
    return str(row["id"])


def claim(kinds: Sequence[str]) -> Row | None:
    with tx() as conn:
        return conn.execute(
            """UPDATE luna_requests SET status = 'active', worker = %s, lease_until = now() + make_interval(secs => %s)
                WHERE id = (SELECT id FROM luna_requests WHERE status = 'queued' AND kind = ANY(%s) ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
                RETURNING *""", (worker_name(), LEASE_SECONDS, list(kinds))).fetchone()


def renew(request_id: Id) -> bool:
    """Keep the lease. False means the work was taken away or should stop."""
    with tx() as conn:
        row = conn.execute("UPDATE luna_requests SET lease_until = now() + make_interval(secs => %s) WHERE id = %s AND status = 'active' AND worker = %s RETURNING stop_requested",
                           (LEASE_SECONDS, request_id, worker_name())).fetchone()
    return row is not None and not row["stop_requested"]


def settle(conn: Any, request_id: Id, result: Row | None = None, error: LunaError | None = None) -> None:
    """Finish a request. What it was given is dropped, because it is not needed again."""
    conn.execute(
        "UPDATE luna_requests SET status = %s, result = %s, error_code = %s, error_message = %s, payload = '{}', session_hash = NULL, lease_until = NULL, finished_at = now()"
        " WHERE id = %s AND status = 'active'",
        ("failed" if error else "done", Jsonb(result) if result is not None else None, error.code if error else None, error.message if error else None, request_id))


def abandon(request_id: Id) -> None:
    """Nobody is waiting for this any more."""
    with tx() as conn:
        conn.execute("DELETE FROM luna_requests WHERE id = %s AND status = 'queued'", (request_id,))
        conn.execute("UPDATE luna_requests SET stop_requested = true WHERE id = %s AND status = 'active'", (request_id,))


def outcome(request_id: Id, tenant_id: Id) -> Row | None:
    """The finished request, or None while it is still open."""
    with tx() as conn:
        row = conn.execute("SELECT * FROM luna_requests WHERE id = %s AND tenant_id = %s", (request_id, tenant_id)).fetchone()
    return row if row is None or row["status"] in ("done", "failed") else None


def sweep() -> int:
    """Close work whose service stopped, and forget events and requests nobody can still be reading."""
    with tx() as conn:
        lost = conn.execute(
            "UPDATE luna_requests SET status = 'failed', error_code = %s, error_message = %s, payload = '{}', session_hash = NULL, finished_at = now()"
            " WHERE status = 'active' AND lease_until < now() RETURNING id, kind, message_id", (ErrorCode.JOB_CRASHED, INTERRUPTED)).fetchall()
        for row in lost:
            if row["kind"] == "answer":
                finish(conn, row["message_id"], "interrupted", error=LunaError(ErrorCode.JOB_CRASHED, INTERRUPTED))
        # Nothing has picked it up: the service is not running, and the person should hear that.
        stale = conn.execute(
            "UPDATE luna_requests SET status = 'failed', error_code = %s, error_message = 'Luna is not running.', payload = '{}', session_hash = NULL, finished_at = now()"
            " WHERE status = 'queued' AND created_at < now() - interval '10 minutes' RETURNING kind, message_id", (ErrorCode.INTERNAL,)).fetchall()
        for row in stale:
            if row["kind"] == "answer":
                finish(conn, row["message_id"], "interrupted", error=LunaError(ErrorCode.INTERNAL, "Luna is not running. Ask an admin to check the service."))
        conn.execute("DELETE FROM message_events e USING messages m WHERE m.id = e.message_id AND m.finished_at < now() - interval '1 hour'")
        conn.execute("DELETE FROM luna_requests WHERE finished_at < now() - interval '1 day'")
    return len(lost) + len(stale)


# --- answers ----------------------------------------------------------------------------------

def emit(conn: Any, message_id: Id, type_: str, data: Row) -> int:
    row = conn.execute("UPDATE messages SET last_seq = last_seq + 1 WHERE id = %s AND status IN ('waiting','answering') RETURNING last_seq", (message_id,)).fetchone()
    if row is None:
        raise LunaError(ErrorCode.CONFLICT, "This answer has already ended.")
    conn.execute("INSERT INTO message_events (message_id, seq, type, data) VALUES (%s, %s, %s, %s)", (message_id, row["last_seq"], type_, Jsonb(data)))
    return row["last_seq"]


def begin(conn: Any, message_id: Id, model: str) -> bool:
    return bool(conn.execute("UPDATE messages SET status = 'answering', model = %s WHERE id = %s AND status = 'waiting'", (model, message_id)).rowcount)


def add_text(message_id: Id, text: str) -> None:
    with tx() as conn:
        seq = emit(conn, message_id, "text", {"text": text})
        conn.execute("UPDATE messages SET content = content || %s WHERE id = %s AND last_seq = %s", (text, message_id, seq))


def replace_text(message_id: Id, text: str) -> None:
    with tx() as conn:
        emit(conn, message_id, "replace", {"text": text})
        conn.execute("UPDATE messages SET content = %s WHERE id = %s", (text, message_id))


def add_step(message_id: Id, step: Step) -> None:
    """Record a step, or its new state."""
    body = step.model_dump(mode="json")
    with tx() as conn:
        emit(conn, message_id, "step", body)
        steps = [s for s in conn.execute("SELECT steps FROM messages WHERE id = %s", (message_id,)).fetchone()["steps"] if s["id"] != step.id]
        conn.execute("UPDATE messages SET steps = %s WHERE id = %s", (Jsonb(sorted([*steps, body], key=lambda s: s["id"])), message_id))


def add_source(conn: Any, message_id: Id, source: Source, dataset_version_id: Id | None = None) -> None:
    body = source.model_dump(mode="json")
    known = conn.execute("SELECT sources FROM messages WHERE id = %s FOR UPDATE", (message_id,)).fetchone()["sources"]
    if dataset_version_id:
        conn.execute("UPDATE messages SET dataset_version_ids = array_append(dataset_version_ids, %s::uuid) WHERE id = %s AND NOT (%s::uuid = ANY(dataset_version_ids))",
                     (dataset_version_id, message_id, dataset_version_id))
    if body not in known:
        conn.execute("UPDATE messages SET sources = sources || %s WHERE id = %s", (Jsonb([body]), message_id))
        emit(conn, message_id, "source", body)


def finish(conn: Any, message_id: Id, status: str, *, error: LunaError | None = None, unverified: Sequence[str] = ()) -> bool:
    """End an answer once. The last event tells the page to load the stored answer."""
    row = conn.execute("SELECT status, steps FROM messages WHERE id = %s FOR UPDATE", (message_id,)).fetchone()
    if row is None or row["status"] not in OPEN:
        return False
    emit(conn, message_id, "end", {"status": status})
    steps = [s | {"state": "failed"} if s["state"] == "active" else s for s in row["steps"]]
    conn.execute("UPDATE messages SET status = %s, steps = %s, unverified = %s, error_code = %s, error_message = %s, finished_at = now() WHERE id = %s",
                 (status, Jsonb(steps), Jsonb(list(unverified)), error.code if error else None, error.message if error else None, message_id))
    conn.execute("UPDATE conversations SET updated_at = now() WHERE id = (SELECT conversation_id FROM messages WHERE id = %s)", (message_id,))
    return True


# --- stand-ins --------------------------------------------------------------------------------

def stand_ins(conn: Any, conversation_id: Id, dataset_version_id: Id, values: Sequence[str], *, restricted: bool = False) -> dict[str, str]:
    """A stand-in for each value, the same one every time within a conversation."""
    conn.execute("SELECT 1 FROM conversations WHERE id = %s FOR UPDATE", (conversation_id,))
    known = {r["value"]: r["number"] for r in conn.execute(
        "SELECT number, value FROM conversation_values WHERE conversation_id = %s AND dataset_version_id = %s", (conversation_id, dataset_version_id)).fetchall()}
    top = conn.execute("SELECT coalesce(max(number), 0) AS n FROM conversation_values WHERE conversation_id = %s", (conversation_id,)).fetchone()["n"]
    for value in dict.fromkeys(values):
        if value not in known:
            top += 1
            conn.execute("INSERT INTO conversation_values (conversation_id, number, value, dataset_version_id, restricted) VALUES (%s, %s, %s, %s, %s)",
                         (conversation_id, top, value, dataset_version_id, restricted))
            known[value] = top
    if restricted:  # the same word also stands in a private column
        conn.execute("UPDATE conversation_values SET restricted = true WHERE conversation_id = %s AND dataset_version_id = %s AND value = ANY(%s) AND NOT restricted",
                     (conversation_id, dataset_version_id, list(values)))
    return {value: f"value_{known[value]}" for value in values}


def seen_values(conn: Any, tenant_id: Id, project_id: Id, conversation_id: Id | None = None, *, restricted: bool | None = None) -> set[str]:
    """Categories that were shown or asked about in one conversation, or in every conversation of the project."""
    rows = conn.execute("SELECT DISTINCT v.value FROM conversation_values v JOIN conversations c ON c.id = v.conversation_id WHERE c.tenant_id = %s AND c.project_id = %s"
                        " AND (%s::uuid IS NULL OR c.id = %s) AND (%s::boolean IS NULL OR v.restricted = %s)", (tenant_id, project_id, conversation_id, conversation_id, restricted, restricted)).fetchall()
    return {r["value"] for r in rows}


def words_behind(conn: Any, conversation_id: Id, *, raw_access: bool = True) -> dict[str, str]:
    rows = conn.execute("SELECT number, value FROM conversation_values WHERE conversation_id = %s AND (%s OR NOT restricted)", (conversation_id, raw_access)).fetchall()
    return {f"value_{r['number']}": r["value"] for r in rows}


def put_words_back(value: Any, words: dict[str, str]) -> Any:
    """A model names a category by its stand-in; the question needs the category itself."""
    if isinstance(value, str) and (match := STAND_IN.fullmatch(value.strip())):
        return words.get(match.group(), value)
    return value


# --- reading ----------------------------------------------------------------------------------

def conversation(conn: Any, principal: Principal, conversation_id: Id, *, lock: bool = False) -> Row:
    """Only the person who had it can open a conversation, whatever anyone else's role."""
    query = "SELECT * FROM conversations WHERE id = %s AND tenant_id = %s AND user_id = %s"
    return one(conn.execute(f"{query} FOR UPDATE" if lock else query, (conversation_id, principal.tenant_id, principal.user_id)).fetchone(), "conversation")


def message(conn: Any, principal: Principal, message_id: Id) -> Row:
    return one(conn.execute("SELECT m.* FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE m.id = %s AND c.tenant_id = %s AND c.user_id = %s",
                            (message_id, principal.tenant_id, principal.user_id)).fetchone(), "message")


def ask(conn: Any, principal: Principal, conversation_id: Id, text: str, focus: Row) -> Row:
    """Store the question and an empty answer, and queue the work. All in the caller's transaction."""
    conversation(conn, principal, conversation_id, lock=True)
    if conn.execute("SELECT 1 FROM messages WHERE conversation_id = %s AND status IN ('waiting','answering')", (conversation_id,)).fetchone():
        raise LunaError(ErrorCode.CONFLICT, "Luna is still answering. Wait for the answer or stop it first.")
    number = conn.execute("SELECT coalesce(max(number), 0) AS n FROM messages WHERE conversation_id = %s", (conversation_id,)).fetchone()["n"]
    conn.execute("INSERT INTO messages (tenant_id, conversation_id, number, author, status, content, focus, finished_at) VALUES (%s, %s, %s, 'person', 'complete', %s, %s, now())",
                 (principal.tenant_id, conversation_id, number + 1, text, Jsonb(focus)))
    row = conn.execute("INSERT INTO messages (tenant_id, conversation_id, number, author, status, focus) VALUES (%s, %s, %s, 'luna', 'waiting', %s) RETURNING *",
                       (principal.tenant_id, conversation_id, number + 2, Jsonb(focus))).fetchone()
    submit(conn, principal.tenant_id, "answer", user_id=principal.user_id, session=principal.token_hash, message_id=row["id"])
    conn.execute("UPDATE conversations SET updated_at = now() WHERE id = %s", (conversation_id,))
    return row


def stop(conn: Any, message_id: Id) -> None:
    """Ask the service to stop. An answer nobody has started yet ends here."""
    waiting = conn.execute("DELETE FROM luna_requests WHERE message_id = %s AND kind = 'answer' AND status = 'queued' RETURNING id", (message_id,)).fetchone()
    if waiting:
        finish(conn, message_id, "stopped")
    conn.execute("UPDATE luna_requests SET stop_requested = true WHERE message_id = %s AND status = 'active'", (message_id,))


# --- deletion ---------------------------------------------------------------------------------

def forget_dataset(conn: Any, version_id: Id) -> int:
    """Remove everything conversations worked out from a dataset. The person's own words stay."""
    conn.execute("DELETE FROM answers WHERE dataset_version_id = %s", (version_id,))
    conn.execute("DELETE FROM conversation_values WHERE dataset_version_id = %s", (version_id,))
    conn.execute("DELETE FROM proposals WHERE message_id IN (SELECT id FROM messages WHERE %s::uuid = ANY(dataset_version_ids))", (version_id,))
    conn.execute("DELETE FROM message_events WHERE message_id IN (SELECT id FROM messages WHERE %s::uuid = ANY(dataset_version_ids))", (version_id,))
    conn.execute("UPDATE luna_requests SET stop_requested = true WHERE status = 'active' AND message_id IN (SELECT id FROM messages WHERE %s::uuid = ANY(dataset_version_ids))", (version_id,))
    return conn.execute(
        "UPDATE messages SET status = 'removed', content = '', steps = '[]', sources = '[]', memories = '[]', unverified = '[]', error_message = NULL, finished_at = coalesce(finished_at, now())"
        " WHERE author = 'luna' AND %s::uuid = ANY(dataset_version_ids)", (version_id,)).rowcount
