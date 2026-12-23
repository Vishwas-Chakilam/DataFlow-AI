"""Works out which models one accepted dataset supports. Payloads hold IDs and codes only."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from .analysis_run import HEARTBEAT, INGEST, SHORT, _error_code
    from .messages import DatasetRef


@workflow.defn
class SuggestModels:
    @workflow.run
    async def run(self, ref: DatasetRef) -> str:
        try:
            return await workflow.execute_activity(
                "find_model_ideas", ref, task_queue=INGEST, result_type=str,
                start_to_close_timeout=timedelta(minutes=6), heartbeat_timeout=HEARTBEAT,
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=3),
            )
        except ActivityError as exc:
            await workflow.execute_activity("fail_model_ideas", args=[ref, _error_code(exc)], **SHORT)
            return "failed"
