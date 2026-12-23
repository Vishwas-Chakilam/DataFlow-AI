"""Record keeping for imports and triggers, on the control queue."""

from __future__ import annotations

import asyncio

from temporalio import activity

from luna_domain.errors import ErrorCode
from luna_platform import triggers
from luna_platform.db import audit, tx
from luna_workflows.messages import CheckRef, FiringRef, ImportRef, TriggerRef

from .boundary import safe_activity

NO_ANSWER = "The connector service did not answer in time. Try again, or ask an admin to check it."
STOPPED = "Something went wrong while reading the source. Try again, or ask an admin to check the service."


def _known(code: str) -> tuple[ErrorCode, str]:
    known = ErrorCode(code) if code in list(ErrorCode) else ErrorCode.INTERNAL
    return known, NO_ANSWER if known is ErrorCode.JOB_TIMEOUT else STOPPED


@activity.defn
@safe_activity
async def fail_check(ref: CheckRef, code: str) -> None:
    """Only when the connector could not record a result itself."""
    known, message = _known(code)

    def work() -> None:
        with tx() as conn:
            conn.execute("UPDATE connections SET check_status = 'failed', check_code = %s, check_message = %s, checked_at = now()"
                         " WHERE id = %s AND tenant_id = %s AND check_id = %s AND check_status = 'running'",
                         (known, message, ref.connection_id, ref.tenant_id, ref.check_id))

    await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def fail_import(ref: ImportRef, code: str) -> None:
    known, message = _known(code)

    def work() -> None:
        with tx() as conn:
            changed = conn.execute("UPDATE imports SET status = 'failed', error_code = %s, error_message = %s, finished_at = now()"
                                   " WHERE id = %s AND tenant_id = %s AND status IN ('queued','running')", (known, message, ref.import_id, ref.tenant_id)).rowcount
            conn.execute("UPDATE uploads SET expires_at = now() WHERE id = %s AND tenant_id = %s AND status = 'reserved'", (ref.import_id, ref.tenant_id))
            if changed:
                audit(conn, ref.tenant_id, None, "import.failed", "import", ref.import_id, {"error_code": known})

    await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def tick_trigger(ref: TriggerRef, key: str) -> None:
    def work() -> None:
        with tx() as conn:
            trigger = triggers.lock(conn, ref.tenant_id, ref.trigger_id)
            if trigger is None or trigger["status"] == "paused":  # its schedule is about to be removed or paused
                triggers.sync(conn, ref.tenant_id, ref.trigger_id, key)
                return
            triggers.fire(conn, trigger, "arrival" if trigger["kind"] == "arrival" else "schedule", key)

    await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def begin_firing(ref: FiringRef) -> None:
    def work() -> None:
        with tx() as conn:
            triggers.begin(conn, ref.tenant_id, ref.firing_id)

    await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def advance_firing(ref: FiringRef) -> str:
    def work() -> str:
        with tx() as conn:
            return triggers.advance(conn, ref.tenant_id, ref.firing_id)

    return await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def fail_firing(ref: FiringRef, code: str) -> None:
    def work() -> None:
        with tx() as conn:
            triggers.fail(conn, ref.tenant_id, ref.firing_id, code)

    await asyncio.to_thread(work)


CONTROL = [fail_check, fail_import, tick_trigger, begin_firing, advance_firing, fail_firing]
