"""The agent service. It takes requests from the database and is the only service that talks to a language model."""

from __future__ import annotations

import asyncio
import importlib
import logging
import signal
from collections.abc import Awaitable, Callable

from luna_domain.errors import ErrorCode, LunaError
from luna_platform import conversations, telemetry
from luna_platform.db import Row, tx
from luna_platform.logs import configure
from luna_platform.settings import seal_keys

from . import setup, turn
from .planning import plan

log = logging.getLogger("luna.agent")
AT_ONCE, POLL, WATCH, BEAT = 4, 0.25, 1.0, 10
KINDS: dict[str, Callable[[Row], Awaitable[Row | None]]] = {"answer": turn.answer, "models": setup.list_models, "test": setup.test, "plan": plan}
STOPPED = LunaError(ErrorCode.JOB_CRASHED, conversations.INTERRUPTED)

# ADK imports about 500 modules during its first run. Loading them here keeps the first answer quick.
for _module in ("flows.llm_flows.auto_flow", "tools.agent_tool", "workflow._workflow", "agents._agent_router"):
    importlib.import_module(f"google.adk.{_module}")


async def handle(request: Row) -> None:
    """Do one request while keeping its lease. Losing the lease, or a person pressing Stop, ends the work."""
    work = asyncio.ensure_future(KINDS[request["kind"]](request))
    result, error = None, None
    try:
        while not work.done():
            await asyncio.wait({work}, timeout=WATCH)
            if not work.done() and not await asyncio.to_thread(conversations.renew, request["id"]):
                work.cancel()
                await asyncio.wait({work}, timeout=10)
                if request["kind"] == "answer":
                    await turn.close(str(request["message_id"]), "stopped")
                error = LunaError(ErrorCode.CONFLICT, "Stopped.")
                break
        else:
            result = work.result()
    except asyncio.CancelledError:  # the service is shutting down
        work.cancel()
        await asyncio.wait({work}, timeout=5)
        if request["kind"] == "answer":
            await turn.close(str(request["message_id"]), "interrupted", STOPPED)
        error = STOPPED
    except LunaError as exc:
        error = exc
    except Exception as exc:
        log.error("request_failed", extra={"luna": {"kind": request["kind"], "exception": type(exc).__name__}})
        error = LunaError(ErrorCode.INTERNAL, "Something went wrong. Try again.")

    def save() -> None:
        with tx() as conn:
            conversations.settle(conn, request["id"], result, error)

    await asyncio.to_thread(save)


def announce() -> None:
    with tx() as conn:
        conn.execute("INSERT INTO worker_heartbeats (worker, queues) VALUES (%s, %s) ON CONFLICT (worker) DO UPDATE SET seen_at = now(), queues = excluded.queues",
                     (conversations.worker_name(), ["agent"]))


async def serve(stop: asyncio.Event) -> None:
    active: set[asyncio.Task[None]] = set()
    beaten = 0.0
    while not stop.is_set():
        request, now = None, asyncio.get_running_loop().time()
        try:
            if now - beaten > BEAT:
                await asyncio.to_thread(announce)
                beaten = now
            if len(active) < AT_ONCE:
                request = await asyncio.to_thread(conversations.claim, list(KINDS))
        except Exception as exc:
            log.warning("database_unavailable", extra={"luna": {"exception": type(exc).__name__}})
            await asyncio.sleep(1)
        if request:
            task = asyncio.create_task(handle(request))
            active.add(task)
            task.add_done_callback(active.discard)
            continue
        try:
            await asyncio.wait_for(stop.wait(), POLL)
        except TimeoutError:
            continue
    for task in active:
        task.cancel()
    if active:
        await asyncio.wait(active, timeout=8)


async def main() -> None:
    configure()
    telemetry.configure("agent")
    seal_keys()  # refuse to start without the key that opens stored API keys
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    log.info("agent_ready")
    await serve(stop)


if __name__ == "__main__":
    asyncio.run(main())
