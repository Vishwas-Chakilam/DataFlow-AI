"""Pausing, resuming, stopping and reviewing a run. A click and a confirmed proposal pass through the same checks."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import TERMINAL_RUN

from .db import Row, audit, enqueue
from .identity import EDIT, REVIEW, Principal, require
from .runs import one


def command_run(conn: Any, principal: Principal, run_id: UUID | str, command_id: UUID | str, action: str, *,
                expected_revision: int, node_id: str | None = None) -> Row:
    """Record a command and queue it. Repeating a command ID returns the first one."""
    require(principal, *(REVIEW if action in ("approve", "reject") else EDIT))
    tenant = principal.tenant_id
    run = one(conn.execute("SELECT * FROM runs WHERE id = %s AND tenant_id = %s FOR UPDATE", (run_id, tenant)).fetchone(), "run")
    seen = conn.execute("SELECT * FROM run_commands WHERE id = %s", (command_id,)).fetchone()
    if seen:
        if str(seen["tenant_id"]) != tenant or str(seen["run_id"]) != str(run_id):
            raise LunaError(ErrorCode.CONFLICT, "This command ID was already used.")
        return seen
    if run["status"] in TERMINAL_RUN:
        raise LunaError(ErrorCode.CONFLICT, "This run has already ended.")
    if action in ("approve", "reject"):
        review = conn.execute(
            "SELECT * FROM reviews WHERE run_id = %s AND node_id = %s AND status = 'open' AND expires_at > now() FOR UPDATE", (run_id, node_id)
        ).fetchone()
        if review is None:
            raise LunaError(ErrorCode.CONFLICT, "This review is no longer open.")
        if review["decided_by"] is not None:
            raise LunaError(ErrorCode.CONFLICT, "Someone has already decided this review.")
        conn.execute("UPDATE reviews SET decided_by = %s, decided_at = now() WHERE id = %s", (principal.user_id, review["id"]))
    elif action == "resume" and run["revision"] != expected_revision:  # Stop and Pause work on whatever is running now
        raise LunaError(ErrorCode.CONFLICT, "The run changed since you loaded it. Check its status and try again.", details={"revision": run["revision"]})
    row = conn.execute("INSERT INTO run_commands (id, tenant_id, run_id, action, node_id, requested_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                       (command_id, tenant, run_id, action, node_id, principal.user_id)).fetchone()
    enqueue(conn, tenant, "run_command", str(command_id))
    audit(conn, tenant, principal.user_id, f"run.command.{action}", "run", run_id, {"node_id": node_id, "command_id": str(command_id)})
    return row
