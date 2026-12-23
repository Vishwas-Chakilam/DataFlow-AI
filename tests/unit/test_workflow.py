"""AnalysisRun behaviour on Temporal's time-skipping server, with recorded stand-in activities."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowFailureError, WorkflowUpdateFailedError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from luna_workflows.analysis_run import AnalysisRun, Exploration
from luna_workflows.messages import (
    ORCHESTRATION_QUEUE,
    QUEUES,
    Command,
    DatasetRef,
    ExplorationRef,
    MarkRequest,
    NodeOutcome,
    NodeRequest,
    NodeStub,
    PlanRequest,
    PlanStub,
    ReviewSettlement,
    RunRef,
    StatusRequest,
)
from luna_workflows.models import SuggestModels

BOOT = [("inspect", []), ("profile", ["inspect"])]
FULL = BOOT + [("standardize", ["inspect"]), ("deduplicate", ["standardize"]), ("missing", ["deduplicate"]), ("explore", ["deduplicate"]),
               ("train", ["missing"]), ("export", ["train"]), ("publish", ["profile", "explore", "missing", "export"])]


def plan(nodes, **kw) -> PlanStub:
    return PlanStub("d", [NodeStub(k, k, "train" if k in ("train", "export") else "ingest", 30, p) for k, p in nodes], **kw)


@dataclass
class World:
    template: bool = False
    outcomes: dict = field(default_factory=dict)  # kind -> NodeOutcome or Exception
    gates: dict = field(default_factory=dict)  # kind -> asyncio.Event
    replanned: list = field(default_factory=lambda: FULL)
    max_seconds: int = 900
    ran: list = field(default_factory=list)
    log: list = field(default_factory=list)
    memory: Exception | asyncio.Event | None = None  # fail, or wait for the event

    def activities(self):
        @activity.defn(name="begin_run")
        async def begin(_: RunRef) -> PlanStub:
            return plan(FULL if self.template else BOOT, needs_plan=not self.template, allow_replan=not self.template, max_seconds=self.max_seconds)

        @activity.defn(name="plan_run")
        async def planner(request: PlanRequest) -> PlanStub:
            self.log.append(("plan", request.phase))
            return plan(FULL if request.phase == "initial" else self.replanned)

        @activity.defn(name="execute_node")
        async def execute(request: NodeRequest) -> NodeOutcome:
            self.ran.append(request.node_id)
            if gate := self.gates.get(request.node_id):
                while not gate.is_set():
                    activity.heartbeat()
                    await asyncio.sleep(0.02)
            result = self.outcomes.get(request.node_id, NodeOutcome("pass"))
            if isinstance(result, Exception):
                raise result
            return result

        @activity.defn(name="mark_nodes")
        async def mark(request: MarkRequest) -> None:
            self.log += [(m.node_id, m.state) for m in request.marks]

        @activity.defn(name="set_status")
        async def status(request: StatusRequest) -> None:
            self.log.append(("status", request.status))

        @activity.defn(name="settle_review")
        async def settle(request: ReviewSettlement) -> None:
            self.log.append(("review", request.outcome))

        @activity.defn(name="remember_run")
        async def remember(_: RunRef) -> None:
            self.log.append(("remember", self.log[-1]))
            if isinstance(self.memory, Exception):
                raise self.memory
            while self.memory and not self.memory.is_set():
                activity.heartbeat()
                await asyncio.sleep(0.02)

        return [begin, planner, execute, mark, status, settle, remember]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def env():
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        yield environment


class Harness:
    def __init__(self, env, world: World):
        self.env, self.world, self.id = env, world, f"run-{uuid.uuid4()}"

    async def __aenter__(self):
        client, activities = self.env.client, self.world.activities()
        self.workers = [Worker(client, task_queue=ORCHESTRATION_QUEUE, workflows=[AnalysisRun])]
        self.workers += [Worker(client, task_queue=q, activities=activities, max_heartbeat_throttle_interval=timedelta(seconds=1)) for q in QUEUES.values()]
        for worker in self.workers:
            await worker.__aenter__()
        self.handle = await client.start_workflow(AnalysisRun.run, RunRef("t", "r"), id=self.id, task_queue=ORCHESTRATION_QUEUE)
        return self

    async def __aexit__(self, *_):
        for worker in self.workers:
            await worker.__aexit__(None, None, None)

    async def command(self, action, node=None, command_id=None):
        return await self.handle.execute_update(AnalysisRun.command, Command(command_id or str(uuid.uuid4()), action, node))

    async def until(self, check):
        for _ in range(400):
            if check(await self.handle.query(AnalysisRun.live_status)):
                return
            await asyncio.sleep(0.02)
        raise AssertionError(await self.handle.query(AnalysisRun.live_status))


async def replay(harness: Harness) -> None:
    await Replayer(workflows=[AnalysisRun]).replay_workflow(await harness.handle.fetch_history())


async def test_luna_run_plans_then_executes_every_stage_once(env):
    async with Harness(env, World()) as h:
        assert await h.handle.result() == "completed"
        assert sorted(h.world.ran) == sorted(k for k, _ in FULL)
        assert ("plan", "initial") in h.world.log and ("plan", "replan") in h.world.log
        assert h.world.ran.index("train") > h.world.ran.index("missing")
        await replay(h)


async def test_memory_is_saved_once_after_the_result_is_final(env):
    async with Harness(env, World()) as h:
        assert await h.handle.result() == "completed"
        assert [e for e in h.world.log if e[0] == "remember"] == [("remember", ("status", "completed"))]
        await replay(h)


@pytest.mark.parametrize("retry", [True, False])
async def test_a_memory_failure_never_changes_the_result(env, retry):
    async with Harness(env, World(memory=ApplicationError("no", type="internal", non_retryable=not retry))) as h:
        assert await h.handle.result() == "completed"
        assert len([e for e in h.world.log if e[0] == "remember"]) == (3 if retry else 1)
        assert [e for e in h.world.log if e[0] == "status"][-1] == ("status", "completed")
        await replay(h)


async def test_a_failed_run_teaches_nothing(env):
    failure = ApplicationError("no", type="resource_exhausted", non_retryable=True)
    async with Harness(env, World(outcomes={k: failure for k, _ in FULL})) as h:
        assert await h.handle.result() == "failed"
        assert not [e for e in h.world.log if e[0] == "remember"]


async def test_template_run_never_calls_the_planner(env):
    async with Harness(env, World(template=True)) as h:
        assert await h.handle.result() == "completed"
        assert not [e for e in h.world.log if e[0] == "plan"]


async def test_replan_can_drop_unfinished_stages(env):
    fewer = [(k, [p for p in parents if p != "export"]) for k, parents in FULL if k not in ("train", "export")]
    async with Harness(env, World(replanned=fewer)) as h:
        assert await h.handle.result() == "completed"
        assert not {"train", "export"} & set(h.world.ran)


async def test_failed_training_still_publishes_the_evidence(env):
    failure = ApplicationError("no", type="resource_exhausted", non_retryable=True)
    async with Harness(env, World(outcomes={"train": failure})) as h:
        assert await h.handle.result() == "completed_partial"
        assert ("train", "failed") in h.world.log and ("export", "skipped") in h.world.log and "publish" in h.world.ran
        await replay(h)


async def test_used_up_time_budget_skips_the_rest_but_still_publishes(env):
    gate = asyncio.Event()
    async with Harness(env, World(template=True, max_seconds=1, gates={"standardize": gate})) as h:
        await h.until(lambda s: s.states.get("standardize") == "active")
        await asyncio.sleep(1.2)
        gate.set()
        assert await h.handle.result() == "completed_partial"
        skipped = {n for n, state in h.world.log if state == "skipped"}
        assert skipped == {"deduplicate", "missing", "explore", "train", "export"}
        assert h.world.ran[-1] == "publish"
        await replay(h)


async def test_failed_inspection_ends_the_run(env):
    failure = ApplicationError("no", type="too_many_rejected_rows", non_retryable=True)
    async with Harness(env, World(outcomes={"inspect": failure})) as h:
        assert await h.handle.result() in ("failed", "completed_partial")
        assert "standardize" not in h.world.ran


@pytest.mark.parametrize(("action", "final"), [("approve", "completed"), ("reject", "completed_partial")])
async def test_review_holds_only_dependent_stages(env, action, final):
    async with Harness(env, World(outcomes={"missing": NodeOutcome("review", review_seconds=259200)})) as h:
        with env.auto_time_skipping_disabled():
            await h.until(lambda s: s.states.get("missing") == "waiting" and s.states.get("explore") == "completed")
            assert "train" not in h.world.ran
            with pytest.raises(WorkflowUpdateFailedError):
                await h.command("approve", "train")
            command_id = str(uuid.uuid4())
            assert await h.command(action, "missing", command_id) == "applied"
            assert await h.command(action, "missing", command_id) == "applied"  # duplicate delivery
        assert await h.handle.result() == final
        assert ("train" in h.world.ran) == (action == "approve")
        await replay(h)


async def test_abandoned_review_expires_on_a_durable_timer(env):
    async with Harness(env, World(outcomes={"missing": NodeOutcome("review", review_seconds=259200)})) as h:
        assert await h.handle.result() == "completed_partial"
        assert ("review", "expired") in h.world.log and "train" not in h.world.ran


async def test_pause_takes_effect_between_stages(env):
    gate = asyncio.Event()
    async with Harness(env, World(gates={"standardize": gate})) as h:
        with env.auto_time_skipping_disabled():
            await h.until(lambda s: s.states.get("standardize") == "active")
            await h.command("pause")
            await h.until(lambda s: s.status == "pausing")
            gate.set()
            await h.until(lambda s: s.status == "paused")
            assert "deduplicate" not in h.world.ran
            await h.command("resume")
        assert await h.handle.result() == "completed"
        await replay(h)


async def test_cancel_stops_work_and_records_it(env):
    async with Harness(env, World(gates={"train": asyncio.Event()})) as h:
        with env.auto_time_skipping_disabled():
            await h.until(lambda s: s.states.get("train") == "active")
            await h.handle.cancel()
            with pytest.raises(WorkflowFailureError):
                await h.handle.result()
        assert ("status", "cancelled") in h.world.log and ("train", "cancelled") in h.world.log
        assert "export" not in h.world.ran


async def test_cancel_during_open_review(env):
    async with Harness(env, World(outcomes={"missing": NodeOutcome("review", review_seconds=259200)})) as h:
        with env.auto_time_skipping_disabled():
            # The time-skipping server mishandles cancelling an activity that is mid-flight, so wait for the
            # status write to land. tests/e2e covers the same case on a real server.
            await h.until(lambda _: ("status", "waiting_review") in h.world.log)
            await asyncio.sleep(0.3)
            await h.handle.cancel()
            with pytest.raises(WorkflowFailureError):
                await h.handle.result()
        assert ("review", "cancelled") in h.world.log and ("status", "cancelled") in h.world.log


@pytest.mark.parametrize("broken", [False, True])
async def test_suggesting_models_records_a_failure_instead_of_waiting_forever(env, broken):
    told = []

    @activity.defn(name="find_model_ideas")
    async def find(ref: DatasetRef) -> str:
        if broken:
            raise ApplicationError("no", type="JOB_TIMEOUT", non_retryable=True)
        return "done"

    @activity.defn(name="fail_model_ideas")
    async def fail(ref: DatasetRef, code: str) -> None:
        told.append((ref.dataset_version_id, code))

    workers = [Worker(env.client, task_queue=ORCHESTRATION_QUEUE, workflows=[SuggestModels])]
    workers += [Worker(env.client, task_queue=q, activities=[find, fail]) for q in QUEUES.values()]
    for worker in workers:
        await worker.__aenter__()
    result = await env.client.execute_workflow(SuggestModels.run, DatasetRef("t", "v"), id=f"ideas-{uuid.uuid4()}", task_queue=ORCHESTRATION_QUEUE)
    for worker in workers:
        await worker.__aexit__(None, None, None)
    assert (result, told) == (("failed", [("v", "JOB_TIMEOUT")]) if broken else ("done", []))


# Kept last: a cancelled activity leaves the time-skipping server's clock locked for the tests after it.
async def test_stopping_a_finished_run_while_it_is_remembered_changes_nothing(env):
    async with Harness(env, World(memory=asyncio.Event())) as h:
        with env.auto_time_skipping_disabled():
            await h.until(lambda _: any(e[0] == "remember" for e in h.world.log))
            await asyncio.sleep(0.3)  # as in test_cancel_during_open_review
            await h.handle.cancel()
            assert await h.handle.result() == "completed"
        assert ("status", "cancelled") not in h.world.log
        await replay(h)


@pytest.mark.parametrize(("failure", "told"), [
    (None, None), (ApplicationError("x", type="validation_failed", non_retryable=True), "validation_failed"), (ApplicationError("x", type="storage_unavailable"), "storage_unavailable"),
], ids=["answered", "refused", "keeps-failing"])
async def test_a_question_is_answered_or_closed_with_a_reason(env, failure, told):
    tries, closed = [], []

    @activity.defn(name="answer_question")
    async def answer(ref: ExplorationRef) -> str:
        tries.append(ref.exploration_id)
        if failure:
            raise failure
        return "done"

    @activity.defn(name="fail_exploration")
    async def close(ref: ExplorationRef, code: str) -> None:
        closed.append((ref.tenant_id, ref.exploration_id, code))

    client = env.client
    async with (Worker(client, task_queue=ORCHESTRATION_QUEUE, workflows=[Exploration]), Worker(client, task_queue=QUEUES["explore"], activities=[answer]),
                Worker(client, task_queue=QUEUES["control"], activities=[close])):
        handle = await client.start_workflow(Exploration.run, ExplorationRef("t", "e"), id=f"explore-{uuid.uuid4()}", task_queue=ORCHESTRATION_QUEUE)
        assert await handle.result() == ("failed" if failure else "done")
    assert len(tries) == (3 if told == "storage_unavailable" else 1)
    assert closed == ([("t", "e", told)] if failure else [])
    await Replayer(workflows=[Exploration]).replay_workflow(await handle.fetch_history())
