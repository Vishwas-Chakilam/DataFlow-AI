"""Outbox relay and reconciler.

The API records intent in the same transaction as the data. This process delivers it to Temporal
at least once; stable workflow and update IDs make repeats harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowUpdateFailedError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from luna_platform import alerts, conversations, explorations, health, stores, telemetry, triggers
from luna_platform.db import Row, audit, emit, set_run_status, tx
from luna_platform.joins import forget, sample_keys
from luna_platform.logs import bound, configure
from luna_platform.memory import forget_datasets
from luna_platform.settings import settings
from luna_platform.storage import storage
from luna_workflows.messages import (
    ORCHESTRATION_QUEUE,
    CheckRef,
    Command,
    DatasetRef,
    ExplorationRef,
    FiringRef,
    ImportRef,
    JoinRef,
    RunRef,
)

from . import schedules

log = logging.getLogger("luna.dispatcher")
TERMINAL = ("completed", "completed_partial", "failed", "cancelled")
ORPHAN_AGE = timedelta(hours=2)


async def _start(client: Client, workflow: str, ref: Any, workflow_id: str) -> None:
    # Already started means an earlier delivery succeeded but its acknowledgement was lost.
    with contextlib.suppress(WorkflowAlreadyStartedError):
        await client.start_workflow(
            workflow, ref, id=workflow_id, task_queue=ORCHESTRATION_QUEUE, rpc_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE, id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )


def _settle_command(item: Row, status: str, detail: str | None) -> None:
    with tx() as conn:
        row = conn.execute(
            "UPDATE run_commands SET status = %s, detail = %s, settled_at = now() WHERE id = %s AND status = 'accepted' RETURNING *", (status, detail, item["key"])
        ).fetchone()
        if row:
            emit(conn, row["tenant_id"], row["run_id"], "run.command", {"command_id": item["key"], "action": row["action"], "status": status})


async def _command(client: Client, item: Row) -> None:
    def load() -> Row:
        with tx() as conn:
            return conn.execute(
                "SELECT c.*, r.status AS run_status, EXISTS (SELECT 1 FROM run_commands e WHERE e.run_id = c.run_id AND e.status = 'accepted'"
                " AND e.created_at < c.created_at) AS behind FROM run_commands c JOIN runs r ON r.id = c.run_id WHERE c.id = %s", (item["key"],)).fetchone()

    row = await asyncio.to_thread(load)
    if row["status"] != "accepted":
        return
    if row["run_status"] in TERMINAL:
        await asyncio.to_thread(_settle_command, item, "rejected", "The run had already ended.")
        return
    if row["behind"] and row["action"] != "cancel":
        raise RuntimeError("an earlier command for this run has not been delivered")
    handle = client.get_workflow_handle(f"run-{row['run_id']}")
    if row["action"] == "cancel":
        def cancelling() -> None:
            with tx() as conn:
                set_run_status(conn, row["tenant_id"], row["run_id"], "cancelling")

        await handle.cancel(rpc_timeout=timedelta(seconds=10))
        await asyncio.to_thread(cancelling)
    else:
        try:
            await handle.execute_update("command", Command(item["key"], row["action"], row["node_id"]), id=item["key"], rpc_timeout=timedelta(seconds=10))
        except WorkflowUpdateFailedError as exc:
            detail = exc.cause.message if isinstance(exc.cause, ApplicationError) else "The run did not accept this."
            await asyncio.to_thread(_settle_command, item, "rejected", detail)
            return
    await asyncio.to_thread(_settle_command, item, "applied", None)


def _delete_dataset(item: Row) -> None:
    """Remove source bytes, all derivatives and stored field names. Write a deletion receipt."""
    version_id, tenant = item["key"], item["tenant_id"]
    with tx() as conn:
        source = conn.execute("SELECT storage_key, sha256 FROM dataset_versions WHERE id = %s", (version_id,)).fetchone()
        runs = [r["id"] for r in conn.execute("SELECT id FROM runs WHERE dataset_version_id = %s", (version_id,)).fetchall()]
        artifacts = conn.execute("SELECT id, storage_key, sha256, bytes FROM artifacts WHERE run_id = ANY(%s)", (runs,)).fetchall()
        samples = sample_keys(conn, version_id)
    keys = {source["storage_key"], *(a["storage_key"] for a in artifacts), *samples}
    for run_id in runs:
        keys |= {key for key, _ in storage().list(f"t/{tenant}/runs/{run_id}/")}
    for key in keys:
        storage().delete(key)
    remaining = sum(1 for run_id in runs for _ in storage().list(f"t/{tenant}/runs/{run_id}/")) + sum(1 for _ in storage().list(source["storage_key"]))
    if remaining:
        raise RuntimeError("objects remain after deletion")
    with tx() as conn:
        forget(conn, version_id)
        explorations.forget(conn, tenant, version_id)
        dataset = conn.execute("SELECT dataset_id FROM dataset_versions WHERE id = %s", (version_id,)).fetchone()
        explorations.refresh_tiles(conn, tenant, dataset["dataset_id"])  # dashboards fall back to an earlier version, if there is one
        outside = stores.copies(conn, tenant, version_id)  # the memory service removes these next
        memories = forget_datasets(conn, tenant, [version_id])  # also those confirmed by other datasets
        conn.execute("DELETE FROM library_items WHERE artifact_id IN (SELECT id FROM artifacts WHERE run_id = ANY(%s))", (runs,))
        conn.execute("UPDATE artifacts SET deleted_at = coalesce(deleted_at, now()) WHERE run_id = ANY(%s)", (runs,))
        conn.execute("UPDATE node_states SET receipt = NULL, reason = NULL WHERE run_id = ANY(%s)", (runs,))
        conn.execute("UPDATE reviews SET reason = 'Removed with the dataset.' WHERE run_id = ANY(%s)", (runs,))
        conn.execute("UPDATE manifests SET receipt = NULL WHERE run_id = ANY(%s)", (runs,))
        conn.execute("UPDATE runs SET purged_at = now(), data_contract = '{}', prediction_contract = NULL, error_message = NULL WHERE id = ANY(%s)", (runs,))
        for plan in conn.execute("SELECT id, graph FROM plan_revisions WHERE run_id = ANY(%s)", (runs,)).fetchall():
            graph = plan["graph"] | {"nodes": [n | {"params": {}} for n in plan["graph"]["nodes"]]}  # settings can name columns
            conn.execute("UPDATE plan_revisions SET graph = %s, decisions = '[]', steps = '[]', memories = '[]', guidance = '{}' WHERE id = %s", (Jsonb(graph), plan["id"]))
        conn.execute("UPDATE dataset_versions SET error_message = NULL, inspection = NULL WHERE id = %s", (version_id,))
        conn.execute("DELETE FROM model_ideas WHERE dataset_version_id = %s", (version_id,))
        conn.execute("UPDATE uploads SET dataset_name = 'deleted' WHERE id = (SELECT upload_id FROM dataset_versions WHERE id = %s)", (version_id,))
        conn.execute(  # the filename goes once no version of the dataset is left
            "UPDATE datasets d SET name = 'Deleted dataset ' || left(d.id::text, 8) WHERE id = (SELECT dataset_id FROM dataset_versions WHERE id = %s)"
            " AND NOT EXISTS (SELECT 1 FROM dataset_versions v WHERE v.dataset_id = d.id AND v.deleted_at IS NULL)", (version_id,))
        triggers.forget_dataset(conn, version_id, runs)
        conversations.forget_dataset(conn, version_id)
        receipt = {"objects_deleted": len(keys), "runs_affected": len(runs), "memories_deleted": memories, "memories_to_remove_outside": outside["to_remove"],
                   "memories_that_may_remain_outside": outside["may_remain"], "source_sha256": source["sha256"], "remaining_objects": 0}
        conn.execute("UPDATE deletions SET status = 'completed', completed_at = now(), receipt = %s WHERE dataset_version_id = %s", (Jsonb(receipt), version_id))
        audit(conn, tenant, None, "dataset.deleted", "dataset_version", version_id, receipt)


async def deliver(client: Client, item: Row) -> None:
    tenant, key = str(item["tenant_id"]), item["key"]
    match item["topic"]:
        case "start_intake":
            await _start(client, "DatasetIntake", DatasetRef(tenant, key), f"intake-{key}")
        case "suggest_models":
            version, _, attempt = key.partition(":")
            await _start(client, "SuggestModels", DatasetRef(tenant, version), f"ideas-{version}-{attempt}")
        case "start_run":
            await _start(client, "AnalysisRun", RunRef(tenant, key), f"run-{key}")
        case "start_join":
            await _start(client, "JoinFiles", JoinRef(tenant, key), f"join-{key}")
        case "start_exploration":
            await _start(client, "Exploration", ExplorationRef(tenant, key), f"explore-{key}")
        case "run_command":
            await _command(client, item)
        case "check_connection":
            await _start(client, "ConnectionCheck", CheckRef(tenant, item["payload"]["connection_id"], key), f"check-{key}")
        case "start_import":
            await _start(client, "SourceImport", ImportRef(tenant, key), f"import-{key}")
        case "fire_trigger":
            await _start(client, "TriggerFiring", FiringRef(tenant, key), f"firing-{key}")
        case "sync_schedule":
            await schedules.sync(client, key.partition(":")[0])
        case "delete_dataset":
            await asyncio.to_thread(_delete_dataset, item)
        case topic:
            raise RuntimeError(f"unknown topic {topic}")


def _claim() -> list[Row]:
    """Lease ready items for a minute, so a crash mid-delivery leads to redelivery."""
    with tx() as conn:
        return conn.execute(
            """UPDATE outbox SET attempts = attempts + 1, available_at = now() + interval '60 seconds'
                WHERE id IN (SELECT id FROM outbox WHERE done_at IS NULL AND available_at <= now() ORDER BY id LIMIT 20 FOR UPDATE SKIP LOCKED)
            RETURNING *""").fetchall()


def _finish(item: Row, error: str | None) -> None:
    with tx() as conn:
        if error is None:
            conn.execute("UPDATE outbox SET done_at = now(), last_error = NULL WHERE id = %s", (item["id"],))
        else:
            delay = min(2 ** min(item["attempts"], 6), 60)
            conn.execute("UPDATE outbox SET last_error = %s, available_at = now() + make_interval(secs => %s) WHERE id = %s", (error, delay, item["id"]))


async def relay(client: Client) -> None:
    while True:
        items = await asyncio.to_thread(_claim)
        for item in sorted(items, key=lambda i: i["id"]):
            error = None
            request_id = item["payload"].get("request_id")
            told = {"topic": item["topic"], "key": item["key"], "attempts": item["attempts"]}
            with bound(request_id=request_id):  # these lines lead from a request to the run or file it started
                try:
                    with telemetry.span("deliver", item["key"] if item["topic"] == "start_run" else request_id, topic=item["topic"], attempt=item["attempts"]):
                        await deliver(client, item)
                    telemetry.measure("luna.delivery.delay", (datetime.now(UTC) - item["created_at"]).total_seconds(), topic=item["topic"])
                    log.info("delivered", extra={"luna": told})
                except Exception as exc:
                    error = type(exc).__name__
                    log.warning("delivery_failed", extra={"luna": told | {"exception": error}})
            await asyncio.to_thread(_finish, item, error)
        if not items:
            await asyncio.sleep(0.3)


def _expire_uploads() -> int:
    with tx() as conn:
        rows = conn.execute("UPDATE uploads SET status = 'expired' WHERE status IN ('reserved','received') AND expires_at < now() RETURNING storage_key").fetchall()
    for row in rows:
        storage().delete(row["storage_key"])
    return len(rows)


def _sweep_orphans() -> int:
    """Remove blobs written by attempts and transfers that were never accepted."""
    cutoff, removed = datetime.now(UTC) - ORPHAN_AGE, 0
    for key, modified in storage().list("t/"):
        if modified > cutoff:  # type: ignore[operator]
            continue
        with tx() as conn:
            known = conn.execute(
                "SELECT 1 FROM artifacts WHERE storage_key = %(k)s UNION ALL SELECT 1 FROM dataset_versions WHERE storage_key = %(k)s"
                " UNION ALL SELECT 1 FROM uploads WHERE storage_key = %(k)s AND status IN ('reserved','received')", {"k": key},
            ).fetchone()
        if not known:
            storage().delete(key)
            removed += 1
    return removed


def _tidy_explorations() -> int:
    """Close questions nobody will answer any more, and drop old answers that no dashboard shows."""
    with tx() as conn:
        closed = conn.execute("UPDATE explorations SET status = 'failed', error_code = 'internal', error_message = 'This could not be worked out. Try again.', finished_at = now()"
                              " WHERE status IN ('queued','running') AND created_at < now() - interval '15 minutes'").rowcount
        dropped = conn.execute(
            """DELETE FROM explorations e WHERE e.kind = 'question' AND e.requested_at < now() - interval '30 days' AND e.status IN ('done','failed')
                 AND NOT EXISTS (SELECT 1 FROM dashboard_tiles t JOIN runs r ON r.id = e.run_id JOIN dataset_versions v ON v.id = r.dataset_version_id
                                  WHERE t.tenant_id = e.tenant_id AND t.dataset_id = v.dataset_id AND t.question_digest = e.question_digest)""").rowcount
    return closed + dropped


async def _ended(client: Client, workflow_id: str, topic: str, key: str) -> WorkflowExecutionStatus | None:
    """How a workflow ended, TERMINATED if its history is gone, or None while it is running or not yet started."""
    try:
        status = (await client.get_workflow_handle(workflow_id).describe(rpc_timeout=timedelta(seconds=10))).status
    except RPCError as exc:
        if exc.status != RPCStatusCode.NOT_FOUND:
            raise

        def delivered() -> bool:
            with tx() as conn:
                return conn.execute("SELECT 1 FROM outbox WHERE topic = %s AND key = %s AND done_at < now() - interval '2 minutes'", (topic, key)).fetchone() is not None

        return WorkflowExecutionStatus.TERMINATED if await asyncio.to_thread(delivered) else None
    return None if status in (WorkflowExecutionStatus.RUNNING, WorkflowExecutionStatus.CONTINUED_AS_NEW) else status


async def _close_stale_intakes(client: Client) -> int:
    """A file whose inspection ended without a recorded result is refused, never left waiting."""
    def load() -> list[Row]:
        with tx() as conn:
            return conn.execute("SELECT id FROM dataset_versions WHERE status = 'inspecting' AND created_at < now() - interval '2 minutes'").fetchall()

    closed = 0
    for version in await asyncio.to_thread(load):
        key = str(version["id"])
        if await _ended(client, f"intake-{key}", "start_intake", key) is None:
            continue

        def close(key: str = key) -> int:
            with tx() as conn:
                return conn.execute("UPDATE dataset_versions SET status = 'rejected', error_code = 'internal', error_message = %s WHERE id = %s AND status = 'inspecting'",
                                    ("This file could not be inspected, so it was not accepted. Upload it again.", key)).rowcount

        closed += await asyncio.to_thread(close)
    return closed


async def _close_stale_joins(client: Client) -> int:
    """A job whose workflow ended without recording an outcome is closed, never left waiting."""
    def load() -> list[Row]:
        with tx() as conn:
            return conn.execute("SELECT id FROM join_jobs WHERE status = 'queued' AND created_at < now() - interval '2 minutes'").fetchall()

    closed = 0
    for job in await asyncio.to_thread(load):
        key = str(job["id"])
        if await _ended(client, f"join-{key}", "start_join", key) is None:
            continue

        def close(key: str = key) -> int:
            with tx() as conn:
                return conn.execute("UPDATE join_jobs SET status = 'failed', error_code = 'internal', error_message = %s, finished_at = now() WHERE id = %s AND status = 'queued'",
                                    ("These files could not be combined because of a problem on the server. Try again.", key)).rowcount

        closed += await asyncio.to_thread(close)
    return closed


async def _close_stale_ideas(client: Client) -> int:
    def load() -> list[Row]:
        with tx() as conn:
            return conn.execute("SELECT dataset_version_id, attempt FROM model_ideas WHERE status = 'working' AND requested_at < now() - interval '2 minutes'").fetchall()

    closed = 0
    for row in await asyncio.to_thread(load):
        name = f"{row['dataset_version_id']}-{row['attempt']}"
        if await _ended(client, f"ideas-{name}", "suggest_models", f"{row['dataset_version_id']}:{row['attempt']}") is None:
            continue

        def close(row: Row = row) -> int:
            with tx() as conn:
                return conn.execute("UPDATE model_ideas SET status = 'failed', error_message = 'This stopped unexpectedly. Try again.', finished_at = now()"
                                    " WHERE dataset_version_id = %s AND attempt = %s AND status = 'working'", (row["dataset_version_id"], row["attempt"])).rowcount

        closed += await asyncio.to_thread(close)
    return closed


async def _close_stale_runs(client: Client) -> int:
    """If Temporal says a workflow ended but the projection never heard, close the run here."""
    def load() -> list[Row]:
        with tx() as conn:
            return conn.execute("SELECT id, tenant_id FROM runs WHERE status <> ALL(%s) AND created_at < now() - interval '2 minutes'", (list(TERMINAL),)).fetchall()

    closed = 0
    for run in await asyncio.to_thread(load):
        status = await _ended(client, f"run-{run['id']}", "start_run", str(run["id"]))
        if status is None:
            continue

        def close(run: Row = run, status: Any = status) -> None:
            with tx() as conn:
                final = "cancelled" if status == WorkflowExecutionStatus.CANCELED else "failed"
                conn.execute("UPDATE node_states SET state = 'cancelled', reason = 'The run ended before this stage finished.', finished_at = now()"
                             " WHERE run_id = %s AND state IN ('queued','active','waiting')", (run["id"],))
                set_run_status(conn, run["tenant_id"], run["id"], final, None if final == "cancelled" else "internal", "The run ended unexpectedly.")

        await asyncio.to_thread(close)
        closed += 1
    return closed


async def _close_stale_jobs(client: Client) -> int:
    """Imports, checks and firings whose workflow is gone must not block the next one."""
    def load() -> list[Row]:
        with tx() as conn:
            return conn.execute(
                """SELECT 'import' AS kind, id, tenant_id FROM imports WHERE status IN ('queued','running') AND created_at < now() - interval '2 minutes'
                   UNION ALL SELECT 'firing', id, tenant_id FROM trigger_firings WHERE status = 'queued' AND created_at < now() - interval '2 minutes'
                   UNION ALL SELECT 'check', c.check_id, c.tenant_id FROM connections c JOIN outbox o ON o.topic = 'check_connection' AND o.key = c.check_id::text
                    WHERE c.check_status = 'running' AND o.created_at < now() - interval '2 minutes'""").fetchall()

    closed, topics = 0, {"import": "start_import", "firing": "fire_trigger", "check": "check_connection"}
    for job in await asyncio.to_thread(load):
        if await _ended(client, f"{job['kind']}-{job['id']}", topics[job["kind"]], str(job["id"])) is None:
            continue

        def close(job: Row = job) -> None:
            message = "It ended unexpectedly. Try again."
            with tx() as conn:
                if job["kind"] == "firing":
                    triggers.fail(conn, str(job["tenant_id"]), str(job["id"]), "internal")
                elif job["kind"] == "import":
                    conn.execute("UPDATE imports SET status = 'failed', error_code = 'internal', error_message = %s, finished_at = now()"
                                 " WHERE id = %s AND status IN ('queued','running')", (message, job["id"]))
                else:
                    conn.execute("UPDATE connections SET check_status = 'failed', check_code = 'internal', check_message = %s, checked_at = now()"
                                 " WHERE check_id = %s AND check_status = 'running'", (message, job["id"]))

        await asyncio.to_thread(close)
        closed += 1
    return closed


async def reconcile(client: Client) -> None:
    while True:
        try:
            result = {"expired_uploads": await asyncio.to_thread(_expire_uploads), "orphans_removed": await asyncio.to_thread(_sweep_orphans),
                      "explorations_tidied": await asyncio.to_thread(_tidy_explorations),
                      "stale_runs_closed": await _close_stale_runs(client), "stale_intakes_closed": await _close_stale_intakes(client),
                      "stale_joins_closed": await _close_stale_joins(client), "stale_ideas_closed": await _close_stale_ideas(client),
                      "stale_jobs_closed": await _close_stale_jobs(client), "schedules_repaired": await schedules.repair(client)}
            if any(result.values()):
                log.info("reconciled", extra={"luna": result})
        except Exception as exc:
            log.warning("reconcile_failed", extra={"luna": {"exception": type(exc).__name__}})
        await asyncio.sleep(60)


async def watch(client: Client) -> None:
    """Measure every part of the installation and raise or close alerts."""
    while True:
        started = time.monotonic()
        try:
            await health.measure_all(client)
            await asyncio.to_thread(alerts.evaluate)
        except Exception as exc:
            log.warning("watch_failed", extra={"luna": {"exception": type(exc).__name__}})
        await asyncio.sleep(max(1.0, health.EVERY - (time.monotonic() - started)))


async def close_lost_answers() -> None:
    """An answer whose service stopped is marked soon, so the person can ask again."""
    while True:
        try:
            await asyncio.to_thread(conversations.sweep)
        except Exception as exc:
            log.warning("sweep_failed", extra={"luna": {"exception": type(exc).__name__}})
        await asyncio.sleep(5)


async def main() -> None:
    configure()
    telemetry.configure("dispatcher")
    while True:
        try:
            client = await Client.connect(settings().temporal_address, namespace=settings().temporal_namespace)
            break
        except RuntimeError:
            await asyncio.sleep(2)
    log.info("dispatcher_ready")
    async with asyncio.TaskGroup() as group:
        group.create_task(relay(client))
        group.create_task(reconcile(client))
        group.create_task(watch(client))
        group.create_task(close_lost_answers())


if __name__ == "__main__":
    asyncio.run(main())
