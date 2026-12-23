"""The memory service: the one place with the sentence model, and the only way to an outside vector store.

    python -m luna_memory.main

It answers questions left in PostgreSQL, gives every new memory its vector, and keeps outside stores in step with
PostgreSQL. It opens no port, holds no files and has neither the signing key nor the storage credentials. When it is
down, runs and searches go on: files with exactly the same layout are recognized, and memories are found by their words.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from math import sqrt
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from luna_connect.egress import resolve
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import telemetry
from luna_platform.db import Row, audit, tx
from luna_platform.logs import configure
from luna_platform.memory import LIVE, OUTSIDE_LIMIT
from luna_platform.sealing import unseal
from luna_platform.settings import settings

from .stores import BATCH, STORES, Address, Store

log = logging.getLogger("luna.memory")
SEARCH_SECONDS = 3  # for a whole search outside, looking up the address included; a question waits only a little longer than this
BEAT_SECONDS = 10
QUESTIONS = 10  # answered side by side
IDLE_SECONDS = 5
COUNT_EVERY = "5 minutes"
MAX_WAIT = 300  # seconds between attempts at a store that does not answer
DIMENSIONS = 384

Embed = Callable[[str], bytes]


def open_store(row: Row, seconds: float = 10) -> Store:
    address = Address(resolve(row["host"], row["port"]), row["tls"], unseal(row) if row["secret"] else None, str(row["tenant_ref"]), row["collection"])
    return STORES[row["kind"]](address, DIMENSIONS, seconds)


def _code(exc: Exception) -> str:
    return exc.code.value if isinstance(exc, LunaError) else ErrorCode.INTERNAL.value


def _failed(store_id: Any, exc: Exception) -> None:
    message = exc.message if isinstance(exc, LunaError) else "Something went wrong while talking to this store."  # our own words, never the server's
    with tx() as conn:
        conn.execute("UPDATE memory_stores SET last_error = %s, failed_at = now(), attempts = attempts + 1,"
                     " next_at = now() + make_interval(secs => least(5 * power(2, least(attempts, 10)), %s)) WHERE id = %s", (message, MAX_WAIT, store_id))
    log.warning("store_failed", extra={"luna": {"store": str(store_id), "code": _code(exc), "exception": type(exc).__name__}})


class Service:
    def __init__(self, embed: Embed | None, model: str, opener: Callable[..., Store] = open_store) -> None:
        self.embed, self.model, self.open = embed, model, opener
        self.searches = ThreadPoolExecutor(QUESTIONS, "search")

    # --- questions ----------------------------------------------------------------------------

    def answer(self) -> int:
        """Answer what is being asked right now. Late questions are dropped; whoever asked has gone on."""
        with tx() as conn:
            conn.execute("DELETE FROM memory_requests WHERE asked_at < now() - interval '1 minute'")
            asked = conn.execute("SELECT id, tenant_id, query FROM memory_requests WHERE NOT answered AND asked_at > now() - interval '10 seconds' ORDER BY asked_at LIMIT %s", (QUESTIONS,)).fetchall()
        under_way = []
        for request in asked:
            vector = self.embed(request["query"]) if self.embed else None
            under_way.append((request, vector, *(self._ask_outside(request["tenant_id"], vector) if vector else (None, None))))
        deadline = time.monotonic() + SEARCH_SECONDS  # for all of them together, so one slow store holds nobody else up for long
        for request, vector, chosen, search in under_way:
            store, found, failed = self._found(chosen, search, deadline) if chosen else ("builtin", None, False)
            with tx() as conn:
                conn.execute("UPDATE memory_requests SET query = '', vector = %s, model = %s, store = %s, found = %s::uuid[], store_failed = %s, answered = true WHERE id = %s",
                             (vector, self.model if vector else None, store, found, failed, request["id"]))
        return len(asked)

    def _ask_outside(self, tenant_id: Any, vector: bytes) -> tuple[Row | None, Future[list[str]] | None]:
        """The organization's own store and the search that was started there. No search when the store just failed."""
        with tx() as conn:
            row = conn.execute("SELECT *, next_at > now() AND last_error IS NOT NULL AS resting FROM memory_stores WHERE tenant_id = %s AND status = 'active'", (tenant_id,)).fetchone()
        if row is None or row["resting"]:  # it just failed; do not let everybody wait for it again
            return row, None
        return row, self.searches.submit(lambda: self.open(row, SEARCH_SECONDS).search(memoryview(vector).cast("f").tolist(), OUTSIDE_LIMIT))

    @staticmethod
    def _found(row: Row, search: Future[list[str]] | None, deadline: float) -> tuple[str, list[str] | None, bool]:
        """(which search answers, candidates, whether the chosen store failed)"""
        if search is None:
            return "builtin", None, True
        try:
            found = search.result(max(0.0, deadline - time.monotonic()))
        except Exception as exc:
            late = isinstance(exc, TimeoutError)
            _failed(row["id"], LunaError(ErrorCode.SOURCE_UNREACHABLE, "The store did not answer in time.") if late else exc)
            return "builtin", None, True
        with tx() as conn:  # memories it has not been told about yet
            found = found + [str(r["memory_id"]) for r in conn.execute("SELECT memory_id FROM memory_sync WHERE store_id = %s LIMIT %s", (row["id"], OUTSIDE_LIMIT)).fetchall()]
            conn.execute("UPDATE memory_stores SET answered_at = now(), last_error = NULL, attempts = 0 WHERE id = %s", (row["id"],))
        return row["kind"], [i for i in found if _is_id(i)], False

    # --- vectors ------------------------------------------------------------------------------

    def embed_missing(self, limit: int = 20) -> int:
        """Vectors for new and changed memories, and for all of them after the model changed."""
        if self.embed is None:
            return 0
        with tx() as conn:
            rows = conn.execute("SELECT id, embed_text FROM memories WHERE vector IS NULL OR model <> %s ORDER BY vector IS NOT NULL, seq LIMIT %s", (self.model, limit)).fetchall()
        for row in rows:
            vector = self.embed(row["embed_text"])
            with tx() as conn:
                conn.execute("UPDATE memories SET vector = %s, model = %s WHERE id = %s AND embed_text = %s", (vector, self.model, row["id"], row["embed_text"]))
        return len(rows)

    # --- outside stores -----------------------------------------------------------------------

    def sync(self) -> int:
        """One step for every store that has something to do. Only one process works on a store at a time."""
        with tx() as conn:
            rows = conn.execute(
                f"""SELECT id FROM memory_stores s WHERE next_at <= now() AND (status IN ('indexing', 'removing') OR (status = 'active' AND (
                      EXISTS (SELECT 1 FROM memory_sync y WHERE y.store_id = s.id) OR answered_at IS NULL OR last_error IS NOT NULL OR answered_at < now() - interval '{COUNT_EVERY}')))
                    ORDER BY next_at LIMIT 20""").fetchall()  # noqa: S608
        return sum(self._alone(r["id"]) for r in rows)

    def _alone(self, store_id: Any) -> bool:
        with tx() as guard:  # the lock lives as long as this transaction, which touches no row
            if not guard.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('memory-store:' || %s::text, 0)) AS mine", (str(store_id),)).fetchone()["mine"]:  # type: ignore[index]
                return False
            try:
                return self._step(store_id)
            except Exception as exc:
                _failed(store_id, exc)
                return False

    def _step(self, store_id: Any) -> bool:
        """Whether there is more to do right away."""
        with tx() as conn:
            row = conn.execute("SELECT * FROM memory_stores WHERE id = %s", (store_id,)).fetchone()
            if row is None or row["status"] not in ("indexing", "active", "removing"):
                return False
            batch = conn.execute(
                f"SELECT y.memory_id::text AS id, y.revision, m.vector FROM memory_sync y LEFT JOIN memories m"  # noqa: S608
                f" ON m.id = y.memory_id AND m.tenant_id = %s AND {LIVE} WHERE y.store_id = %s ORDER BY y.since, y.memory_id LIMIT %s",
                (row["tenant_id"], store_id, BATCH)).fetchall() if row["status"] != "removing" else []
        store = self.open(row)
        if row["status"] == "removing":
            store.delete(None)
            self._emptied(row)
            return False
        if row["status"] == "indexing" and row["answered_at"] is None:
            store.check()
        store.upsert([(r["id"], memoryview(bytes(r["vector"])).cast("f").tolist()) for r in batch if r["vector"]])
        store.delete([r["id"] for r in batch if not r["vector"]])
        holds = store.count() if len(batch) < BATCH else None
        with tx() as conn:
            for r in batch:  # a memory that changed meanwhile has another revision and stays on the list
                conn.execute("DELETE FROM memory_sync WHERE store_id = %s AND memory_id = %s AND revision = %s", (store_id, r["id"], r["revision"]))
            conn.execute("UPDATE memory_stores SET answered_at = now(), last_error = NULL, attempts = 0, holds = coalesce(%s, holds) WHERE id = %s", (holds, store_id))
            left = conn.execute("SELECT EXISTS (SELECT 1 FROM memory_sync WHERE store_id = %(s)s) OR EXISTS (SELECT 1 FROM memories WHERE tenant_id = %(t)s AND vector IS NULL) AS more",
                                {"s": store_id, "t": row["tenant_id"]}).fetchone()["more"]  # type: ignore[index]
            switched = row["status"] == "indexing" and not left and self._switch(conn, row)
        return bool(switched or (batch and left))

    @staticmethod
    def _switch(conn: Any, row: Row) -> bool:
        if conn.execute("SELECT status FROM memory_stores WHERE id = %s FOR UPDATE", (row["id"],)).fetchone()["status"] != "indexing":
            return False  # cancelled just now
        conn.execute("UPDATE memory_stores SET status = 'removing', stopped_at = now(), next_at = now(), attempts = 0 WHERE tenant_id = %s AND status = 'active'", (row["tenant_id"],))
        conn.execute("UPDATE memory_stores SET status = 'active' WHERE id = %s", (row["id"],))
        audit(conn, row["tenant_id"], None, "memory.store_in_use", "memory_store", row["id"], {"kind": row["kind"], "host": row["host"]})
        return True  # the replaced store is emptied next

    @staticmethod
    def _emptied(row: Row) -> None:
        with tx() as conn:
            conn.execute("DELETE FROM memory_sync WHERE store_id = %s", (row["id"],))
            done = conn.execute("UPDATE memory_stores SET status = 'removed', secret = NULL, key_id = NULL, holds = 0, last_error = NULL, ended_at = now()"
                                " WHERE id = %s AND status = 'removing'", (row["id"],)).rowcount
            if done:
                audit(conn, row["tenant_id"], None, "memory.store_emptied", "memory_store", row["id"], {"kind": row["kind"], "host": row["host"]})


def _is_id(text: str) -> bool:


    with contextlib.suppress(ValueError):
        return str(UUID(text)) == text
    return False


def load_model() -> tuple[Embed | None, str]:
    from luna_models.embed import MODEL_ID, Embedder

    try:
        embedder = Embedder(Path(settings().embedder_dir))
    except Exception as exc:
        log.error("embedder_missing", extra={"luna": {"exception": type(exc).__name__}})
        return None, MODEL_ID

    def embed(text: str) -> bytes:
        vector = embedder.embed(text)
        assert vector.shape == (DIMENSIONS,) and abs(sqrt(float(vector @ vector)) - 1) < 1e-3
        return vector.tobytes()

    return embed, MODEL_ID


def beat(ready: bool) -> None:
    """Say that this service runs. Without its model it still empties stores, but nothing can be searched by meaning, so it does not count as `memory`."""
    with tx() as conn:
        conn.execute("INSERT INTO worker_heartbeats (worker, queues) VALUES (%s, %s) ON CONFLICT (worker) DO UPDATE SET seen_at = now(), queues = excluded.queues",
                     (os.environ.get("HOSTNAME", "memory"), ["memory" if ready else "memory-without-model"]))


def keep_beating(ready: bool, stop: threading.Event) -> None:
    """On a thread of its own, so that slow work elsewhere does not look like a service that is down."""
    while not stop.is_set():
        try:
            beat(ready)
        except Exception as exc:
            log.warning("heartbeat_failed", extra={"luna": {"exception": type(exc).__name__}})
        stop.wait(BEAT_SECONDS)


def run(step: Callable[[], int], stop: threading.Event) -> None:
    """Repeat a step while it finds work, then sleep until PostgreSQL says there is more. Starts over after any failure."""
    while not stop.is_set():
        try:
            with psycopg.connect(settings().database_url, autocommit=True) as listener:
                listener.execute("LISTEN luna_memory")
                while not stop.is_set():
                    if not step():
                        for _ in listener.notifies(timeout=IDLE_SECONDS, stop_after=1):
                            pass
        except Exception as exc:
            log.warning("memory_step_failed", extra={"luna": {"exception": type(exc).__name__}})
            stop.wait(2)


def main() -> None:
    configure()
    telemetry.configure("memory")
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    embed, model = load_model()
    service = Service(embed, model)

    def upkeep() -> int:
        return service.embed_missing() + service.sync()

    # Questions have a thread of their own, so a slow store or a long list of new memories does not hold them up
    threads = [threading.Thread(target=run, args=(step, stop)) for step in (service.answer, upkeep)]
    threads.append(threading.Thread(target=keep_beating, args=(embed is not None, stop)))
    for thread in threads:
        thread.start()
    log.info("memory_ready", extra={"luna": {"model": model, "loaded": embed is not None}})
    for thread in threads:
        thread.join()


if __name__ == "__main__":
    main()
