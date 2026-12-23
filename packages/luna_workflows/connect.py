"""Reading a customer's data store, and starting runs from triggers.

These workflows only order the steps and wait. What was read and what was decided stays in PostgreSQL;
history holds opaque IDs and error codes.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from .analysis_run import HEARTBEAT, SHORT, _error_code
    from .messages import CONNECT_QUEUE, CheckRef, FiringRef, ImportRef, TriggerRef

DATA_WAIT = timedelta(hours=2)


@workflow.defn
class ConnectionCheck:
    """Sign in to a data store and list what the account may read."""

    @workflow.run
    async def run(self, ref: CheckRef) -> str:
        try:
            return await workflow.execute_activity(
                "check_connection", ref, task_queue=CONNECT_QUEUE, result_type=str, start_to_close_timeout=timedelta(minutes=2),
                schedule_to_close_timeout=timedelta(minutes=3), heartbeat_timeout=HEARTBEAT, retry_policy=RetryPolicy(maximum_attempts=2),
            )
        except ActivityError as exc:
            await workflow.execute_activity("fail_check", args=[ref, _error_code(exc)], **SHORT)
            return "failed"


@workflow.defn
class SourceImport:
    """Copy new rows, or the newest file, into a dataset version. Its checks then start as for any upload."""

    @workflow.run
    async def run(self, ref: ImportRef) -> str:
        try:
            return await workflow.execute_activity(
                "import_source", ref, task_queue=CONNECT_QUEUE, result_type=str, start_to_close_timeout=timedelta(minutes=20),
                schedule_to_close_timeout=timedelta(minutes=50), heartbeat_timeout=HEARTBEAT,
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=10), maximum_attempts=3),
            )
        except ActivityError as exc:
            await workflow.execute_activity("fail_import", args=[ref, _error_code(exc)], **SHORT)
            return "failed"


@workflow.defn
class TriggerTick:
    """Started by a schedule. Records the firing; the work follows as it does for every other cause."""

    @workflow.run
    async def run(self, ref: TriggerRef) -> None:
        await workflow.execute_activity("tick_trigger", args=[ref, workflow.info().workflow_id], **SHORT)


@workflow.defn
class TriggerFiring:
    """Bring in fresh data if the trigger reads from a connection, wait for its checks, then start the run."""

    @workflow.run
    async def run(self, ref: FiringRef) -> str:
        code = "job_timeout"
        try:
            await workflow.execute_activity("begin_firing", ref, **SHORT)
            deadline, pause = workflow.time() + DATA_WAIT.total_seconds(), 2.0
            while await workflow.execute_activity("advance_firing", ref, result_type=str, **SHORT) == "wait":
                if workflow.time() > deadline:
                    break
                await workflow.sleep(pause)
                pause = min(pause * 1.5, 60)
            else:
                return "done"
        except ActivityError as exc:
            code = _error_code(exc)
        await workflow.execute_activity("fail_firing", args=[ref, code], **SHORT)
        return "failed"
