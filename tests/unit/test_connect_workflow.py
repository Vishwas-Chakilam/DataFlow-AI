"""The connection, import and trigger workflows on Temporal's time-skipping server, with stand-in activities."""

from __future__ import annotations

import json
import uuid

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from luna_workflows.connect import ConnectionCheck, SourceImport, TriggerFiring, TriggerTick
from luna_workflows.messages import (
    CONNECT_QUEUE,
    ORCHESTRATION_QUEUE,
    QUEUES,
    CheckRef,
    FiringRef,
    ImportRef,
    TriggerRef,
)

WORKFLOWS = [ConnectionCheck, SourceImport, TriggerFiring, TriggerTick]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def env():
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        yield environment


async def play(env, workflow, ref, connector: list | None = None, answers: list | None = None):
    """Run one workflow and replay it. `connector` lists what the connector gives each time, `answers` what advancing gives."""
    log: list = []

    def give(name: str, results: list):
        async def act(_ref) -> str:
            log.append(name)
            result = results.pop(0) if len(results) > 1 else results[0]
            if isinstance(result, Exception):
                raise result
            return result
        return act

    @activity.defn(name="check_connection")
    async def check(ref: CheckRef) -> str:
        return await give("check", connector)(ref)

    @activity.defn(name="import_source")
    async def bring(ref: ImportRef) -> str:
        return await give("import", connector)(ref)

    @activity.defn(name="advance_firing")
    async def advance(ref: FiringRef) -> str:
        return await give("advance", answers)(ref)

    @activity.defn(name="begin_firing")
    async def begin(ref: FiringRef) -> None:
        log.append("begin")

    @activity.defn(name="tick_trigger")
    async def tick(ref: TriggerRef, key: str) -> None:
        log.append(("tick", key))

    def fails(name: str, kind: type):
        @activity.defn(name=name)
        async def fail(ref, code: str) -> None:
            log.append((name, code))
        fail.__annotations__["ref"] = kind
        return fail

    control = [advance, begin, tick, fails("fail_check", CheckRef), fails("fail_import", ImportRef), fails("fail_firing", FiringRef)]
    name = f"t-{uuid.uuid4()}"
    async with (Worker(env.client, task_queue=ORCHESTRATION_QUEUE, workflows=WORKFLOWS), Worker(env.client, task_queue=QUEUES["control"], activities=control),
                Worker(env.client, task_queue=CONNECT_QUEUE, activities=[check, bring])):
        handle = await env.client.start_workflow(workflow.run, ref, id=name, task_queue=ORCHESTRATION_QUEUE)
        result = await handle.result()
    history = await handle.fetch_history()
    await Replayer(workflows=WORKFLOWS).replay_workflow(history)
    return result, log, history


def error(code: str, retry: bool = False) -> ApplicationError:
    return ApplicationError(code, type=code, non_retryable=not retry)


CHECK, IMPORT, FIRING = CheckRef("t", "c", "k"), ImportRef("t", "i"), FiringRef("t", "f")


async def test_results_and_retries(env):
    assert (await play(env, ConnectionCheck, CHECK, ["ok"]))[:2] == ("ok", ["check"])
    assert (await play(env, SourceImport, IMPORT, [error("source_unreachable", retry=True), "imported"]))[:2] == ("imported", ["import", "import"])


async def test_a_crash_is_recorded(env):
    assert (await play(env, SourceImport, IMPORT, [error("internal")]))[:2] == ("failed", ["import", ("fail_import", "internal")])
    assert (await play(env, ConnectionCheck, CHECK, [error("internal", retry=True)]))[:2] == ("failed", ["check", "check", ("fail_check", "internal")])


async def test_a_firing_waits_for_its_data(env):
    result, log, _ = await play(env, TriggerFiring, FIRING, answers=["wait", "wait", "wait", "done"])
    assert result == "done" and log == ["begin", *["advance"] * 4]


async def test_a_firing_does_not_wait_forever(env):
    started = await env.get_current_time()
    result, log, _ = await play(env, TriggerFiring, FIRING, answers=["wait"])
    assert result == "failed" and log[-1] == ("fail_firing", "job_timeout") and log.count("advance") < 200
    assert 2 <= ((await env.get_current_time()) - started).total_seconds() / 3600 < 2.1


async def test_each_tick_has_its_own_key(env):
    keys = {(await play(env, TriggerTick, TriggerRef("t", "x")))[1][0][1] for _ in range(2)}
    assert len(keys) == 2


@pytest.mark.parametrize("workflow,ref", [(ConnectionCheck, CHECK), (SourceImport, IMPORT)])
async def test_history_holds_ids_and_codes_only(env, workflow, ref):
    _, _, history = await play(env, workflow, ref, [error("source_login_failed")])
    text = json.dumps(history.to_json_dict())
    assert "source_login_failed" in text and not any(word in text for word in ("password", "SELECT", "Traceback"))
