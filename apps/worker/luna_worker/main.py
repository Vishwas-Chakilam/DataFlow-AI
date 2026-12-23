"""Worker entry point. LUNA_WORKER_ROLES picks which queues this process serves."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from datetime import timedelta

from temporalio.client import Client
from temporalio.runtime import OpenTelemetryConfig, Runtime, TelemetryConfig
from temporalio.worker import Worker

from luna_platform import telemetry
from luna_platform.db import tx
from luna_platform.logs import configure
from luna_platform.settings import settings
from luna_workflows.analysis_run import AnalysisRun, DatasetIntake, Exploration
from luna_workflows.connect import ConnectionCheck, SourceImport, TriggerFiring, TriggerTick
from luna_workflows.join_files import JoinFiles
from luna_workflows.messages import CONNECT_QUEUE, ORCHESTRATION_QUEUE, QUEUES
from luna_workflows.models import SuggestModels

log = logging.getLogger("luna.worker")


def runtime() -> Runtime | None:
    """Temporal's own worker metrics: to the gRPC address if one is set, otherwise beside our own."""
    s = settings()
    config = (OpenTelemetryConfig(url=s.otel_metrics_url) if s.otel_metrics_url
              else OpenTelemetryConfig(url=f"{s.otel_url}/v1/metrics", http=True) if s.otel_url else None)
    return Runtime(telemetry=TelemetryConfig(metrics=config)) if config else None


async def connect() -> Client:
    s = settings()
    telemetry = runtime()
    for attempt in range(60):
        try:
            return await Client.connect(s.temporal_address, namespace=s.temporal_namespace, runtime=telemetry)
        except RuntimeError:
            log.info("waiting_for_temporal", extra={"luna": {"attempt": attempt}})
            await asyncio.sleep(2)
    raise RuntimeError("Temporal did not become available")


def build(client: Client, role: str) -> Worker:
    # Heartbeats carry cancellation back to the job, so a short throttle keeps Stop responsive.
    common: dict = {"graceful_shutdown_timeout": timedelta(seconds=10), "max_heartbeat_throttle_interval": timedelta(seconds=3)}
    if role == "orchestration":
        workflows = [AnalysisRun, DatasetIntake, Exploration, SuggestModels, ConnectionCheck, SourceImport, TriggerFiring, TriggerTick, JoinFiles]
        return Worker(client, task_queue=ORCHESTRATION_QUEUE, workflows=workflows, **common)
    if role == "connect":  # its image holds database drivers and nothing the other roles import below
        from luna_activities.connect import check_connection, import_source

        return Worker(client, task_queue=CONNECT_QUEUE, **common, max_concurrent_activities=2, activities=[check_connection, import_source])
    from luna_activities import triggers
    from luna_activities.explorations import answer_question, fail_exploration
    from luna_activities.intake import inspect_upload, reject_upload
    from luna_activities.joins import fail_join, run_join
    from luna_activities.memory import remember_run
    from luna_activities.models import fail_model_ideas, find_model_ideas
    from luna_activities.nodes import execute_node
    from luna_activities.runs import begin_run, mark_nodes, plan_run, set_status, settle_review

    if role == "ingest":
        return Worker(
            client, task_queue=QUEUES["ingest"], **common, max_concurrent_activities=3,  # each job may use 768 MB
            activities=[inspect_upload, find_model_ideas, plan_run, execute_node, remember_run, run_join],
        )
    if role == "control":
        return Worker(client, task_queue=QUEUES["control"], **common, max_concurrent_activities=10,
                      activities=[reject_upload, fail_model_ideas, fail_exploration, fail_join, begin_run, mark_nodes, set_status, settle_review, *triggers.CONTROL])
    if role == "train":
        return Worker(client, task_queue=QUEUES["train"], **common, max_concurrent_activities=1, activities=[execute_node])
    if role == "explore":
        return Worker(client, task_queue=QUEUES["explore"], **common, max_concurrent_activities=1, activities=[answer_question])
    raise RuntimeError(f"unknown worker role {role}")


async def announce(roles: list[str]) -> None:
    """Record liveness so Operations can show queues with no worker."""
    name = os.environ.get("HOSTNAME", "worker")

    def beat() -> None:
        with tx() as conn:
            conn.execute(
                "INSERT INTO worker_heartbeats (worker, queues) VALUES (%s, %s)"
                " ON CONFLICT (worker) DO UPDATE SET seen_at = now(), queues = excluded.queues", (name, roles),
            )

    while True:
        try:
            await asyncio.to_thread(beat)
        except Exception as exc:
            log.warning("heartbeat_failed", extra={"luna": {"exception": type(exc).__name__}})
        await asyncio.sleep(10)


async def main() -> None:
    configure()
    telemetry.configure("worker")
    roles = os.environ.get("LUNA_WORKER_ROLES", "orchestration,control,ingest,train,explore").split(",")
    client = await connect()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    workers = [build(client, role) for role in roles]
    async with asyncio.TaskGroup() as group:
        beat = group.create_task(announce(roles))
        for worker in workers:
            await worker.__aenter__()
        log.info("worker_ready", extra={"luna": {"roles": roles}})
        await stop.wait()
        for worker in workers:
            await worker.__aexit__(None, None, None)
        beat.cancel()


if __name__ == "__main__":
    asyncio.run(main())
