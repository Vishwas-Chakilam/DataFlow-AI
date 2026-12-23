"""Schedules on a real Temporal server: created, changed, repaired and removed, and what they do when clocks change."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import needs
from servers import SERVERS
from temporalio.client import Client, ScheduleBackfill, ScheduleOverlapPolicy
from temporalio.worker import Worker

from luna_api import schedules
from luna_domain.schedule import Schedule
from luna_platform.db import tx
from luna_workflows.messages import ORCHESTRATION_QUEUE, QUEUES, CheckRef

pytestmark = needs("temporal")


@pytest.fixture
async def client() -> Client:
    return await Client.connect(f"127.0.0.1:{SERVERS['temporal'][0]}")


def trigger(people: dict, project: str, schedule: Schedule) -> str:
    from psycopg.types.json import Jsonb

    who = people["developer"].principal
    with tx() as conn:
        dataset = conn.execute("INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s) RETURNING id", (who.tenant_id, project, uuid.uuid4().hex)).fetchone()["id"]
        return str(conn.execute("INSERT INTO triggers (tenant_id, project_id, name, kind, dataset_id, schedule, owner_id)"
                                " VALUES (%s, %s, 'x', 'schedule', %s, %s, %s) RETURNING id",
                                (who.tenant_id, project, dataset, Jsonb(schedule.model_dump(mode="json")), who.user_id)).fetchone()["id"])


async def test_a_schedule_follows_its_trigger(people, project, client):
    made = trigger(people, project, Schedule(every="day", hour=8, time_zone="Europe/Paris"))
    handle = client.get_schedule_handle(schedules.PREFIX + made)
    await schedules.sync(client, made)
    await schedules.sync(client, made)  # a repeated delivery
    seen = (await handle.describe()).info.next_action_times[:3]
    assert [t.astimezone(UTC) for t in seen] == [t for t, _ in zip(Schedule(every="day", hour=8, time_zone="Europe/Paris").after(datetime.now(UTC)), range(3), strict=False)]
    with tx() as conn:
        conn.execute("UPDATE triggers SET status = 'paused' WHERE id = %s", (made,))
    await schedules.sync(client, made)
    assert (await handle.describe()).schedule.state.paused
    with tx() as conn:
        conn.execute("UPDATE triggers SET status = 'active' WHERE id = %s", (made,))
    await handle.delete()  # orchestration lost it
    await until(lambda: schedules.repair(client), lambda n: n >= 1)
    assert not (await handle.describe()).schedule.state.paused
    with tx() as conn:
        conn.execute("DELETE FROM triggers WHERE id = %s", (made,))
    await until(lambda: schedules.repair(client), lambda n: n >= 1)  # the trigger is gone, so its schedule goes too
    with pytest.raises(Exception, match="not found"):
        await handle.describe()
    await schedules.sync(client, made)  # deleting again does no harm


async def until(call, check) -> None:
    for _ in range(40):
        if check(await call()):
            return
        await asyncio.sleep(0.5)
    raise AssertionError("it did not happen")


@pytest.mark.parametrize("start,schedule", [
    (datetime(2026, 3, 28, 12, tzinfo=UTC), Schedule(every="day", hour=2, minute=30, time_zone="Europe/Paris")),  # skipped on the 29th
    (datetime(2026, 10, 24, 12, tzinfo=UTC), Schedule(every="day", hour=2, minute=30, time_zone="Europe/Paris")),  # comes twice on the 25th
    (datetime(2026, 10, 31, 12, tzinfo=UTC), Schedule(every="hour", time_zone="America/New_York")),
    (datetime(2026, 4, 4, 6, tzinfo=UTC), Schedule(every="cron", cron="0,30 1-2 * * *", time_zone="Australia/Lord_Howe")),
])
async def test_clock_changes_match_what_we_show(people, project, client, start, schedule):
    made = trigger(people, project, schedule)
    with tx() as conn:
        row = conn.execute("SELECT * FROM triggers WHERE id = %s", (made,)).fetchone()
    handle = await client.create_schedule(f"past-{made}", schedules.build(row | {"status": "paused", "id": f"past-{made}"}))
    end = start + timedelta(hours=36)
    await handle.backfill(ScheduleBackfill(start, end, overlap=ScheduleOverlapPolicy.ALLOW_ALL))
    zone, stamp = ZoneInfo(schedule.time_zone), "%Y-%m-%dT%H:%M:%SZ"
    ours = [t for t in schedule.after(start - timedelta(seconds=1)) if t <= end]
    # A clock time that comes twice may start once or twice, depending on the zone. Every other time starts exactly as shown.
    clock = [t.astimezone(zone).replace(tzinfo=None) for t in ours]
    certain = {t.strftime(stamp) for t, local in zip(ours, clock, strict=True) if clock.count(local) == 1}
    found: set[str] = set()

    async def listed() -> set[str]:
        found.update([w.id.rpartition(f"{made}-")[2] async for w in client.list_workflows(f"WorkflowId STARTS_WITH 'trigger-past-{made}'")])
        return found

    await until(listed, lambda ids: ids >= certain and len(ids) >= len(set(clock)))
    await asyncio.sleep(1)
    started = await listed()
    assert certain <= started <= {t.strftime(stamp) for t in ours}
    assert {datetime.strptime(s, stamp).replace(tzinfo=UTC).astimezone(zone).replace(tzinfo=None) for s in started} == set(clock)
    await handle.delete()


async def test_a_connector_that_is_not_running_is_reported(client):
    """Takes three minutes: the time-skipping server does not skip while a job waits for a worker."""
    from temporalio import activity

    from luna_workflows.connect import ConnectionCheck

    seen = []

    @activity.defn(name="fail_check")
    async def fail(ref: CheckRef, code: str) -> None:
        seen.append(code)

    async with Worker(client, task_queue=ORCHESTRATION_QUEUE, workflows=[ConnectionCheck]), Worker(client, task_queue=QUEUES["control"], activities=[fail]):
        handle = await client.start_workflow(ConnectionCheck.run, CheckRef("t", "c", "k"), id=f"check-{uuid.uuid4()}", task_queue=ORCHESTRATION_QUEUE)
        for _ in range(50):
            await asyncio.sleep(5)
            if (await handle.describe()).close_time:
                break
    assert seen == ["job_timeout"]
