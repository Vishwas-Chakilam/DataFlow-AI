"""Keeps Temporal schedules in line with the triggers recorded in PostgreSQL, which decide."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
)
from temporalio.service import RPCError, RPCStatusCode

from luna_domain.schedule import Schedule as Times
from luna_platform.db import Row, tx
from luna_workflows.messages import ORCHESTRATION_QUEUE, TriggerRef

PREFIX = "trigger-"
RPC = timedelta(seconds=10)


def build(trigger: Row) -> Schedule:
    times = Times.model_validate(trigger["schedule"])
    schedule_id = f"{PREFIX}{trigger['id']}"
    return Schedule(
        action=ScheduleActionStartWorkflow("TriggerTick", TriggerRef(str(trigger["tenant_id"]), str(trigger["id"])), id=schedule_id, task_queue=ORCHESTRATION_QUEUE),
        spec=ScheduleSpec(cron_expressions=[times.expression], time_zone_name=times.time_zone),
        # Every tick must reach the trigger, which records the ones it skips; ticks missed in a long outage are let go.
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.ALLOW_ALL, catchup_window=timedelta(minutes=10)),
        state=ScheduleState(paused=trigger["status"] == "paused"),
    )


def _load(trigger_id: str) -> Row | None:
    with tx() as conn:
        return conn.execute("SELECT * FROM triggers WHERE id = %s AND schedule IS NOT NULL", (trigger_id,)).fetchone()


async def sync(client: Client, trigger_id: str) -> None:
    """Bring one schedule in line with the trigger as it is now, so a late or repeated delivery does no harm."""
    trigger = await asyncio.to_thread(_load, trigger_id)
    handle = client.get_schedule_handle(PREFIX + trigger_id)
    if trigger is None:
        try:
            await handle.delete(rpc_timeout=RPC)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
        return
    wanted = build(trigger)
    try:
        await client.create_schedule(PREFIX + trigger_id, wanted, rpc_timeout=RPC)
    except ScheduleAlreadyRunningError:
        await handle.update(lambda _: ScheduleUpdate(wanted), rpc_timeout=RPC)


async def repair(client: Client) -> int:
    """Create schedules that orchestration lost, and remove those whose trigger is gone."""
    def expected() -> dict[str, Any]:
        with tx() as conn:
            return {str(r["id"]): r["status"] for r in conn.execute("SELECT id, status FROM triggers WHERE schedule IS NOT NULL").fetchall()}

    have = {}
    async for item in await client.list_schedules(rpc_timeout=RPC):
        if item.id.startswith(PREFIX):
            have[item.id.removeprefix(PREFIX)] = "paused" if item.schedule and item.schedule.state.paused else "active"
    want = await asyncio.to_thread(expected)
    wrong = [i for i in want.keys() | have.keys() if want.get(i) != have.get(i)]
    for trigger_id in wrong:
        await sync(client, trigger_id)
    return len(wrong)
