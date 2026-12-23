"""The service that carries out Luna's abilities.

It has the data and no way out; the agent service reaches the model and has no data. Every call loads
the person's session again, so signing out or losing a role takes effect at the next step.
"""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from luna_domain.assistant import Step
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import conversations, telemetry
from luna_platform.db import Row, tx
from luna_platform.identity import load_principal
from luna_platform.logs import configure
from luna_platform.models import connection_row

from . import ask, propose, read, remember, studio  # noqa: F401  each registers its abilities
from .registry import Context, declaration, offered, parse

log = logging.getLogger("luna.tools")
AT_ONCE, POLL, MOST_CHARS = 3, 0.2, 40_000
LIST = "__list__"


def context_for(request: Row) -> Context:
    person = load_principal(bytes(request["session_hash"])) if request["session_hash"] else None
    if person is None or person.user_id != str(request["user_id"]) or person.tenant_id != str(request["tenant_id"]):
        raise LunaError(ErrorCode.UNAUTHENTICATED, "You are no longer signed in.")
    with tx() as conn:
        message = conversations.message(conn, person, request["message_id"])
        if message["status"] != "answering":
            raise LunaError(ErrorCode.CONFLICT, "This answer has already ended.")
        conversation = conversations.conversation(conn, person, message["conversation_id"])
        connection = connection_row(conn, person.tenant_id)
    return Context(person, conversation, str(message["id"]), share_categories=bool(connection and connection["share_categories"]))


def carry_out(request: Row) -> dict[str, Any]:
    context, payload = context_for(request), request["payload"]
    available = {a.name: a for a in offered(context)}
    if payload["name"] == LIST:
        return {"abilities": [declaration(a) for a in available.values()]}
    ability = available.get(payload["name"])
    if ability is None:
        raise LunaError(ErrorCode.FORBIDDEN, "This is not something you can do here. It may need a different role.")
    form = parse(ability, payload["arguments"])
    step = Step(id=payload["step"], text=ability.saying(context, form)[:300])
    conversations.add_step(context.message_id, step)
    try:
        result = ability.run(context, form)
        if len(json.dumps(result, default=str)) > MOST_CHARS:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This is too much to read at once. Ask for a smaller part.")
    except LunaError as exc:
        conversations.add_step(context.message_id, step.model_copy(update={"state": "failed", "detail": exc.message[:300]}))
        raise
    except Exception:
        conversations.add_step(context.message_id, step.model_copy(update={"state": "failed", "detail": "Something went wrong."}))
        raise
    conversations.add_step(context.message_id, step.model_copy(update={"state": "done"}))
    return json.loads(json.dumps(result, default=str))


def handle(request: Row) -> None:
    result, error = None, None
    try:
        result = carry_out(request)
    except LunaError as exc:
        error = exc
    except Exception as exc:  # a driver's message can quote a value, so only its type is logged
        log.error("ability_failed", extra={"luna": {"ability": str(request["payload"].get("name"))[:40], "exception": type(exc).__name__}})
        error = LunaError(ErrorCode.INTERNAL, "This step did not work. Try another way.")
    with tx() as conn:
        conversations.settle(conn, request["id"], result, error)


class Service:
    """Claims work, keeps its leases, and says it is alive."""

    def __init__(self, name: str, kinds: tuple[str, ...], work: Any, at_once: int):
        self.name, self.kinds, self.work = name, kinds, work
        self.slots, self.stop = threading.Semaphore(at_once), threading.Event()
        self.active: set[str] = set()
        self.pool = ThreadPoolExecutor(at_once, thread_name_prefix=name)

    def _run(self, request: Row) -> None:
        try:
            self.work(request)
        except Exception as exc:
            log.error("request_lost", extra={"luna": {"exception": type(exc).__name__}})
        finally:
            self.active.discard(str(request["id"]))
            self.slots.release()

    def _beat(self) -> None:
        while not self.stop.wait(5):
            try:
                for request_id in list(self.active):
                    conversations.renew(request_id)
                announce(self.name)
            except Exception as exc:
                log.warning("heartbeat_failed", extra={"luna": {"exception": type(exc).__name__}})

    def serve(self) -> None:
        threading.Thread(target=self._beat, daemon=True).start()
        while not self.stop.is_set():
            if not self.slots.acquire(timeout=1):
                continue
            try:
                request = conversations.claim(self.kinds)
            except Exception as exc:
                log.warning("database_unavailable", extra={"luna": {"exception": type(exc).__name__}})
                request = None
                time.sleep(1)
            if request is None:
                self.slots.release()
                self.stop.wait(POLL)
                continue
            self.active.add(str(request["id"]))
            self.pool.submit(self._run, request)
        self.pool.shutdown(wait=True, cancel_futures=True)


def announce(name: str) -> None:
    with tx() as conn:
        conn.execute("INSERT INTO worker_heartbeats (worker, queues) VALUES (%s, %s) ON CONFLICT (worker) DO UPDATE SET seen_at = now(), queues = excluded.queues",
                     (conversations.worker_name(), [name]))


def main() -> None:
    configure()
    telemetry.configure("tools")
    service = Service("tools", ("tool",), handle, AT_ONCE)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: service.stop.set())
    announce("tools")
    log.info("tools_ready")
    service.serve()


if __name__ == "__main__":
    main()
