"""Measures the parts of this installation. The dispatcher does it, so the figures exist when nobody is looking.

A check returns what it measured or raises; the exception's text is never kept, because drivers quote addresses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest, DescribeTaskQueueRequest, GetSystemInfoRequest
from temporalio.client import Client

from luna_workflows.messages import CONNECT_QUEUE, ORCHESTRATION_QUEUE, QUEUES

from . import telemetry
from .db import tx
from .scanner import signatures
from .settings import settings
from .storage import storage

log = logging.getLogger("luna.health")
EVERY = 20  # seconds between measurements
TIMEOUT = 10
SILENT = timedelta(seconds=45)  # workers announce themselves every 10 seconds
KEEP_SAMPLES = timedelta(days=8)
WORK_QUEUES = {"orchestration": ORCHESTRATION_QUEUE} | QUEUES | {"connect": CONNECT_QUEUE}
_REQUESTS = "SELECT count(*) AS waiting, extract(epoch FROM now() - min(created_at))::float AS oldest_seconds FROM luna_requests WHERE status = 'queued' AND kind "
# Services that take their work from PostgreSQL, with the query for what waits.
ROW_QUEUES = {
    "memory": "SELECT count(*) AS waiting, NULL::float AS oldest_seconds FROM memories WHERE vector IS NULL",
    "agent": _REQUESTS + "<> 'tool'",
    "tools": _REQUESTS + "= 'tool'",
}


@dataclass
class Checked:
    state: str = "ok"  # ok | down | off
    reason: str | None = None  # a code
    seconds: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class Down(Exception):
    def __init__(self, reason: str, detail: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail or {}


# --- the checks -------------------------------------------------------------------------------

def database() -> dict[str, Any]:
    with tx() as conn:
        return dict(conn.execute(
            "SELECT pg_database_size(current_database()) AS bytes, current_setting('max_connections')::int AS connections_allowed,"
            " (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend')::int AS connections").fetchone())


def file_storage() -> dict[str, Any]:
    storage().check()
    url = settings().storage_status_url
    if not url:
        return {}
    try:
        with urllib.request.urlopen(url, timeout=5) as answer:  # noqa: S310  an address from this installation's own settings
            disks = json.loads(answer.read(1_000_000))["DiskStatuses"]
        return {"disk_total": sum(int(d["all"]) for d in disks), "disk_free": sum(int(d["free"]) for d in disks)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}  # files work, but the disk could not be read; the page says so


def scanner() -> dict[str, Any]:
    address = settings().scanner_address
    if not address:
        raise Down("off")
    version, published = signatures(address)
    return {"version": version, "signatures_at": published.isoformat() if published else None}


async def temporal(client: Client) -> dict[str, Any]:
    service, limit = client.workflow_service, timedelta(seconds=TIMEOUT)
    info = await service.get_system_info(GetSystemInfoRequest(), timeout=limit)
    space = await service.describe_namespace(DescribeNamespaceRequest(namespace=client.namespace), timeout=limit)
    return {"version": info.server_version[:40], "history_seconds": space.config.workflow_execution_retention_ttl.ToSeconds()}


async def queue(client: Client, role: str) -> dict[str, Any]:
    """Who last asked this queue for work, and what waits in it, by Temporal's own account."""
    if role == "connect" and not settings().connections:
        raise Down("off")
    kinds = [TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY]
    answers = await asyncio.gather(*(client.workflow_service.describe_task_queue(
        DescribeTaskQueueRequest(namespace=client.namespace, task_queue=TaskQueue(name=WORK_QUEUES[role]), task_queue_type=kind, report_stats=True),
        timeout=timedelta(seconds=TIMEOUT)) for kind in kinds))
    polls = [p.last_access_time.ToDatetime(UTC) for a in answers for p in a.pollers]
    waiting = sum(a.stats.approximate_backlog_count for a in answers)
    oldest = max(a.stats.approximate_backlog_age.ToTimedelta().total_seconds() for a in answers)
    detail = {"last_poll": max(polls).isoformat() if polls else None, "waiting": waiting, "oldest_seconds": oldest if waiting else None}

    def alive() -> int:
        with tx() as conn:
            return conn.execute("SELECT count(*) AS n FROM worker_heartbeats WHERE %s = ANY(queues) AND seen_at > now() - %s", (role, SILENT)).fetchone()["n"]

    detail["workers"] = await asyncio.to_thread(alive)
    if not detail["workers"]:
        raise Down("no_worker", detail)
    return detail


def rows(role: str) -> dict[str, Any]:
    """The same figures for a service that takes its work from PostgreSQL."""
    with tx() as conn:
        seen = conn.execute("SELECT count(*) FILTER (WHERE seen_at > now() - %s) AS workers, max(seen_at) AS last FROM worker_heartbeats WHERE %s = ANY(queues)", (SILENT, role)).fetchone()
        waits = conn.execute(ROW_QUEUES[role]).fetchone()
    detail = {"workers": seen["workers"], "last_poll": seen["last"].isoformat() if seen["last"] else None, **waits}
    if not seen["workers"]:
        raise Down("no_worker", detail)
    return detail


def checks(client: Client) -> dict[str, Callable[[], Awaitable[dict[str, Any]]]]:
    found: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
        "database": lambda: asyncio.to_thread(database), "storage": lambda: asyncio.to_thread(file_storage),
        "scanner": lambda: asyncio.to_thread(scanner), "temporal": lambda: temporal(client),
    }
    found |= {f"queue.{role}": (lambda role=role: queue(client, role)) for role in WORK_QUEUES}
    return found | {f"queue.{role}": (lambda role=role: asyncio.to_thread(rows, role)) for role in ROW_QUEUES}


async def check(measure: Callable[[], Awaitable[dict[str, Any]]]) -> Checked:
    started = time.monotonic()
    try:
        async with asyncio.timeout(TIMEOUT):
            detail = await measure()
        return Checked("ok", None, time.monotonic() - started, detail)
    except Down as exc:
        return Checked("off" if exc.reason == "off" else "down", None if exc.reason == "off" else exc.reason, None, exc.detail)
    except TimeoutError:
        return Checked("down", "too_slow")
    except Exception as exc:
        log.warning("check_failed", extra={"luna": {"exception": type(exc).__name__}})
        return Checked("down", "no_answer")


# --- recording --------------------------------------------------------------------------------

def record(results: dict[str, Checked]) -> None:
    with tx() as conn:
        for component, r in results.items():
            conn.execute(
                "INSERT INTO component_checks (component, state, reason, seconds, detail) VALUES (%s, %s, %s, %s, %s)"
                " ON CONFLICT (component) DO UPDATE SET reason = excluded.reason, seconds = excluded.seconds, checked_at = now(), state = excluded.state,"
                # What an unreachable part last reported about itself no longer holds.
                " detail = excluded.detail, since = CASE WHEN component_checks.state = excluded.state THEN component_checks.since ELSE now() END",
                (component, r.state, r.reason, r.seconds, Jsonb(r.detail)))
            if r.state != "off":
                conn.execute("INSERT INTO component_samples (component, ok, seconds) SELECT %s, %s, %s WHERE NOT EXISTS (SELECT 1 FROM component_samples"
                             " WHERE component = %s AND ok = %s AND at > now() - interval '55 seconds')", (component, r.state == "ok", r.seconds, component, r.state == "ok"))
        conn.execute("DELETE FROM component_checks WHERE NOT (component = ANY(%s))", (list(results),))
        conn.execute("DELETE FROM component_samples WHERE at < now() - %s", (KEEP_SAMPLES,))
        waiting = conn.execute("SELECT count(*) AS n FROM outbox WHERE done_at IS NULL").fetchone()["n"]
    for component, r in results.items():
        if r.state != "off":
            telemetry.measure("luna.component.up", int(r.state == "ok"), component=component)
    telemetry.measure("luna.deliveries.waiting", waiting)
    if "disk_free" in (files := results["storage"].detail):
        telemetry.measure("luna.storage.disk_free", files["disk_free"])
    if published := results["scanner"].detail.get("signatures_at"):
        telemetry.measure("luna.scanner.signature_age", (datetime.now(UTC) - datetime.fromisoformat(published)).total_seconds())


async def measure_all(client: Client) -> dict[str, Checked]:
    wanted = checks(client)
    done = await asyncio.gather(*(check(c) for c in wanted.values()))
    results = dict(zip(wanted, done, strict=True))
    await asyncio.to_thread(record, results)
    return results
