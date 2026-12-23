"""AnalysisRun interprets whatever validated graph is pinned to the run.

There is no fixed stage list here. After the mandatory inspect and profile stages, Luna's
planner (an activity) supplies the rest; a template run starts with its published graph.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, is_cancelled_exception

with workflow.unsafe.imports_passed_through():
    from .messages import (
        QUEUES,
        Command,
        DatasetRef,
        ExplorationRef,
        LiveStatus,
        MarkRequest,
        NodeMark,
        NodeOutcome,
        NodeRequest,
        NodeStub,
        PlanRequest,
        PlanStub,
        ReviewSettlement,
        RunRef,
        StatusRequest,
    )

INGEST = QUEUES["ingest"]
SHORT = {
    "task_queue": QUEUES["control"],  # record keeping never waits behind data jobs
    "start_to_close_timeout": timedelta(seconds=30),
    "schedule_to_close_timeout": timedelta(hours=2),
    "retry_policy": RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=20)),
}
HEARTBEAT = timedelta(seconds=15)
DONE = {"completed"}
ENDED = {"completed", "failed", "skipped", "cancelled"}
MAX_PARALLEL = 3


def _error_code(exc: BaseException) -> str:
    cause = exc.cause if isinstance(exc, ActivityError) else exc
    if isinstance(cause, ApplicationError) and cause.type:
        return cause.type
    return "job_timeout" if type(cause).__name__ == "TimeoutError" else "internal"


@workflow.defn
class DatasetIntake:
    """Scan and inspect one uploaded file. Fails closed: no verdict means not ready."""

    @workflow.run
    async def run(self, ref: DatasetRef) -> str:
        try:
            return await workflow.execute_activity(
                "inspect_upload", ref, task_queue=INGEST, result_type=str,
                start_to_close_timeout=timedelta(minutes=4), heartbeat_timeout=HEARTBEAT,
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=5),
            )
        except ActivityError as exc:
            await workflow.execute_activity("reject_upload", args=[ref, _error_code(exc)], **SHORT)
            return "rejected"


@workflow.defn
class Exploration:
    """One question about a finished run. It has its own queue, so people exploring never hold up a run."""

    @workflow.run
    async def run(self, ref: ExplorationRef) -> str:
        try:
            return await workflow.execute_activity(
                "answer_question", ref, task_queue=QUEUES["explore"], result_type=str,
                start_to_close_timeout=timedelta(minutes=2), schedule_to_close_timeout=timedelta(minutes=6), heartbeat_timeout=HEARTBEAT,
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=3),
            )
        except ActivityError as exc:
            await workflow.execute_activity("fail_exploration", args=[ref, _error_code(exc)], **SHORT)
            return "failed"


@workflow.defn
class AnalysisRun:
    def __init__(self) -> None:
        self._nodes: dict[str, NodeStub] = {}
        self._states: dict[str, str] = {}
        self._status = "pending"
        self._paused = False
        self._reviews: dict[str, str | None] = {}  # node -> None while open, then the decision
        self._commands: dict[str, str] = {}
        self._ref: RunRef | None = None
        self._deadline = 0.0  # waiting on people does not consume the time budget
        self._paused_at: float | None = None

    # --- messages -------------------------------------------------------------------------

    @workflow.query
    def live_status(self) -> LiveStatus:
        return LiveStatus(status=self._status, paused=self._paused, states=dict(self._states))

    @workflow.update
    async def command(self, cmd: Command) -> str:
        """Acknowledge immediately. Repeats of a command ID return the first result."""
        if cmd.command_id in self._commands:
            return self._commands[cmd.command_id]
        if cmd.action == "pause":
            self._paused = True
            self._paused_at = self._paused_at or workflow.time()
        elif cmd.action == "resume":
            self._paused = False
            if self._paused_at is not None:
                self._deadline += workflow.time() - self._paused_at
                self._paused_at = None
        elif cmd.node_id is not None:
            self._reviews[cmd.node_id] = "approved" if cmd.action == "approve" else "rejected"
        self._commands[cmd.command_id] = "applied"
        return "applied"

    @command.validator
    def _validate_command(self, cmd: Command) -> None:
        if cmd.command_id in self._commands:
            return
        if self._status in ("completed", "completed_partial", "failed", "cancelled"):
            raise ApplicationError("The run has already ended.", type="conflict")
        if cmd.action not in ("pause", "resume", "approve", "reject"):
            raise ApplicationError("Unknown action.", type="validation_failed")
        if cmd.action in ("approve", "reject") and (
            cmd.node_id not in self._reviews or self._reviews[cmd.node_id] is not None
        ):
            raise ApplicationError("There is no open review for this stage.", type="conflict")

    # --- orchestration --------------------------------------------------------------------

    @workflow.run
    async def run(self, ref: RunRef) -> str:
        self._ref = ref
        active: dict[str, asyncio.Task[None]] = {}
        try:
            plan = await workflow.execute_activity("begin_run", ref, result_type=PlanStub, **SHORT)
            self._deadline = workflow.time() + plan.max_seconds
            self._adopt(plan)
            await self._set_status("running")
            if plan.needs_plan:
                await self._drain(active)
                if all(s in DONE for s in self._states.values()):
                    self._adopt(await self._plan("initial"))
            await self._drain(active, replan=plan.allow_replan)
            final = self._final_status()
            await self._set_status(final)
        except BaseException as exc:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
            if is_cancelled_exception(exc):
                await self._wind_down("cancelled", "cancelled", None)
                raise
            if isinstance(exc, ActivityError):
                code = _error_code(exc)
                await self._wind_down("failed", "skipped", code)
                return "failed"
            raise
        await self._remember(final)
        return final

    async def _remember(self, final: str) -> None:
        """Let Luna learn from the finished run. The result is already recorded, so nothing here may change it."""
        if final not in ("completed", "completed_partial") or not workflow.patched("remember-run"):
            return
        try:
            await workflow.execute_activity(
                "remember_run", self._ref, task_queue=INGEST, start_to_close_timeout=timedelta(minutes=2), heartbeat_timeout=HEARTBEAT,
                schedule_to_close_timeout=timedelta(minutes=10),
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=3),
            )
        except (ActivityError, asyncio.CancelledError) as exc:
            workflow.logger.warning("memory_not_saved", extra={"luna": {"code": _error_code(exc)}})

    def _adopt(self, plan: PlanStub) -> None:
        """Take a new plan. Finished stages keep their state; removed ones disappear."""
        started = {i: n for i, n in self._nodes.items() if self._states[i] != "queued"}
        self._nodes = {n.id: n for n in plan.nodes}
        self._nodes |= {i: n for i, n in started.items() if i not in self._nodes}  # work already begun is never forgotten
        self._states = {i: self._states.get(i, "queued") for i in self._nodes}

    async def _plan(self, phase: str) -> PlanStub:
        assert self._ref
        return await workflow.execute_activity(
            "plan_run", PlanRequest(self._ref.tenant_id, self._ref.run_id, phase), task_queue=INGEST,
            result_type=PlanStub, start_to_close_timeout=timedelta(minutes=3), heartbeat_timeout=HEARTBEAT,
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=4),
        )

    async def _drain(self, active: dict[str, asyncio.Task[None]], replan: bool = False) -> None:
        """Run every reachable stage, honouring pause, dependencies and the time budget."""
        while True:
            for node_id in [n for n, t in active.items() if t.done()]:
                active.pop(node_id).result()
                if replan and self._nodes[node_id].kind == "missing" and self._states[node_id] == "completed":
                    replan = False
                    self._adopt(await self._plan("replan"))
            await self._skip_unreachable()
            if not self._paused:
                if workflow.time() > self._deadline:
                    late = [n.id for n in self._ready(active) if n.kind != "publish"]
                    if late:
                        await self._mark([NodeMark(i, "skipped", "The run's time budget was used up.") for i in late])
                        continue  # stages after these are now unreachable, and publishing may be ready
                for node in self._ready(active):
                    if len(active) >= MAX_PARALLEL:
                        break
                    self._states[node.id] = "active"
                    active[node.id] = asyncio.create_task(self._run_node(node))
            await self._sync_status(active)
            if not active and not self._paused and not self._ready(active):
                return
            await workflow.wait_condition(
                lambda: any(t.done() for t in active.values())
                or (not self._paused and len(active) < MAX_PARALLEL and bool(self._ready(active)))
                or self._desired_status(active) != self._status
            )

    def _ready(self, active: dict[str, asyncio.Task[None]]) -> list[NodeStub]:
        ready = []
        for node in self._nodes.values():
            if self._states[node.id] != "queued" or node.id in active:
                continue
            parents = [self._states[p] for p in node.parents]
            # Publishing summarizes whatever evidence exists, so it only waits for parents to end.
            if all(p in (ENDED if node.kind == "publish" else DONE) for p in parents):
                ready.append(node)
        return ready

    async def _skip_unreachable(self) -> None:
        marks = []
        changed = True
        while changed:
            changed = False
            for node in self._nodes.values():
                if self._states[node.id] != "queued" or node.kind == "publish":
                    continue
                if any(self._states[p] in ENDED - DONE for p in node.parents):
                    self._states[node.id] = "skipped"
                    marks.append(NodeMark(node.id, "skipped", "An earlier stage it depends on did not finish."))
                    changed = True
        if marks:
            await self._mark(marks)

    async def _run_node(self, node: NodeStub) -> None:
        assert self._ref
        attempt = timedelta(seconds=node.timeout_seconds + 60)
        try:
            outcome = await workflow.execute_activity(
                "execute_node", NodeRequest(self._ref.tenant_id, self._ref.run_id, node.id),
                task_queue=QUEUES[node.queue], result_type=NodeOutcome,
                start_to_close_timeout=attempt, heartbeat_timeout=HEARTBEAT,
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=1), backoff_coefficient=2.0,
                    maximum_interval=timedelta(seconds=20), maximum_attempts=5,
                ),
            )
        except ActivityError as exc:
            if is_cancelled_exception(exc):
                raise
            await self._mark([NodeMark(node.id, "failed", None, _error_code(exc))])
            return
        self._deadline += outcome.queued_seconds  # waiting for a worker does not consume the time budget
        if outcome.status == "review":
            self._states[node.id] = "waiting"
            self._reviews.setdefault(node.id, None)
            opened = workflow.time()
            try:
                await workflow.wait_condition(
                    lambda: self._reviews[node.id] is not None, timeout=timedelta(seconds=outcome.review_seconds)
                )
            except TimeoutError:
                self._reviews[node.id] = "expired"
            self._deadline += workflow.time() - opened
            decision = self._reviews[node.id] or "expired"
            await self._settle(node.id, decision)
            self._states[node.id] = "completed" if decision == "approved" else "failed"
        else:
            self._states[node.id] = "failed" if outcome.status == "block" else "completed"

    def _desired_status(self, active: dict[str, asyncio.Task[None]]) -> str:
        working = any(self._states.get(n) == "active" for n in active)
        if self._paused:
            return "pausing" if working else "paused"
        if not working and any(self._states.get(n) == "waiting" for n in active):
            return "waiting_review"
        return "running"

    async def _sync_status(self, active: dict[str, asyncio.Task[None]]) -> None:
        desired = self._desired_status(active)
        if desired != self._status and (active or self._paused):
            await self._set_status(desired)

    def _final_status(self) -> str:
        published = [s for i, s in self._states.items() if self._nodes[i].kind == "publish"]
        if published != ["completed"]:
            return "failed"
        return "completed" if all(s in DONE for s in self._states.values()) else "completed_partial"

    async def _wind_down(self, status: str, node_state: str, code: str | None) -> None:
        assert self._ref
        for node_id, decision in self._reviews.items():
            if decision is None:
                await self._settle(node_id, "cancelled")
        open_nodes = [n for n, s in self._states.items() if s not in ENDED]
        if open_nodes:
            reason = "The run was stopped." if status == "cancelled" else "The run could not continue."
            await self._mark([NodeMark(n, node_state, reason) for n in open_nodes])
        await self._set_status(status, code)

    async def _settle(self, node_id: str, outcome: str) -> None:
        assert self._ref
        await workflow.execute_activity(
            "settle_review", ReviewSettlement(self._ref.tenant_id, self._ref.run_id, node_id, outcome), **SHORT
        )

    async def _mark(self, marks: list[NodeMark]) -> None:
        assert self._ref
        for mark in marks:
            self._states[mark.node_id] = mark.state
        await workflow.execute_activity("mark_nodes", MarkRequest(self._ref.tenant_id, self._ref.run_id, marks), **SHORT)

    async def _set_status(self, status: str, code: str | None = None) -> None:
        assert self._ref
        self._status = status
        await workflow.execute_activity(
            "set_status", StatusRequest(self._ref.tenant_id, self._ref.run_id, status, code), **SHORT
        )
