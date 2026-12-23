"""Outside vector stores: filling, switching, falling back and removing, with PostgreSQL real and the store a dictionary.

The adapters themselves are tested in tests/unit/memory/test_vector_stores.py.
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest
from memory_fakes import HashedEmbedder

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.memory import NoteFact
from luna_memory.main import Service
from luna_platform import memory as store
from luna_platform import stores
from luna_platform.db import tx
from luna_platform.sealing import unseal

HASHED = HashedEmbedder()
TEXTS = ("A blank discount means zero.", "We report by month.", "Leave out training shops.")


class Outside:
    """What a store would hold: {organization reference: {memory ID: vector}}, and everything it was ever sent."""

    dimensions = 384

    def __init__(self):
        self.held, self.sent, self.down, self.extra, self.during = {}, [], False, [], None

    def open(self, row, _seconds=10):
        self.row = row
        return self

    @property
    def mine(self):
        if self.down:
            raise LunaError(ErrorCode.SOURCE_UNREACHABLE, "down")
        return self.held.setdefault(str(self.row["tenant_ref"]), {})

    def check(self):
        assert self.mine is not None

    def upsert(self, items):
        self.mine.update(items)
        self.sent += [(str(self.row["tenant_ref"]), *item) for item in items]
        if self.during:
            self.during, hook = None, self.during
            hook()

    def search(self, vector, limit):
        ranked = sorted(self.mine, key=lambda i: -float(np.dot(self.mine[i], vector)))
        return [*self.extra, *ranked][:limit]

    def delete(self, ids):
        for id_ in list(self.mine) if ids is None else ids:
            self.mine.pop(id_, None)

    def count(self):
        return len(self.mine)


@pytest.fixture
def outside():
    return Outside()


@pytest.fixture
def service(outside):
    return Service(lambda text: np.array(HASHED([text])[0], dtype="<f4").tobytes(), HASHED.model, outside.open)


@pytest.fixture
def ask(service, monkeypatch):
    """Questions are answered at once, in this thread."""
    real = store.time.sleep
    monkeypatch.setattr(store.time, "sleep", lambda s: (service.answer(), real(0.001)))


def note(org, text):
    with tx() as conn:
        return store.remember(conn, org.id, org.project, NoteFact(topic="decision", text=text, why="It matters."), author=org.user)


def choose(org, kind="qdrant", url="http://10.0.0.9:6333", key="a-key-nobody-may-see"):
    address = stores.parse_address(kind, url)
    with tx() as conn:
        return stores.add(conn, org.id, org.user, kind=kind, address=address, key=key, collection="c", agreed=stores.statement(kind, address[0]))


def work(service, store_id=None):
    with tx() as conn:
        conn.execute("UPDATE memory_stores SET next_at = now()")
    while service.embed_missing() or service.sync():
        pass


def status(org):
    with tx() as conn:
        return {str(r["id"]): r for r in stores.overview(conn, org.id)}


def recall(org, query="blank discount means"):
    return {m.id for m in store.recall(org.id, org.project, query)}


def test_a_store_is_filled_and_then_used(world, service, outside, ask):
    ids = [note(world.home, t) for t in TEXTS]
    note(world.foreign, TEXTS[0])
    service.embed_missing()
    chosen = str(choose(world.home))
    before = status(world.home)[chosen]
    assert (before["status"], before["total"], before["to_send"]) == ("indexing", 3, 3)
    assert recall(world.home) == {ids[0]} and not outside.sent  # the built-in search answers meanwhile
    work(service)
    after = status(world.home)[chosen]
    assert (after["status"], after["to_send"], after["to_remove"], after["holds"]) == ("active", 0, 0, 3)
    assert recall(world.home) == {ids[0]}
    late = note(world.home, "A blank price means unknown.")  # found although the store has not heard of it yet
    service.embed_missing()
    assert late in recall(world.home, "blank price means")


def test_only_ids_and_vectors_leave(world, service, outside, ask):
    ids = {note(world.home, t) for t in TEXTS}
    chosen = choose(world.home)
    work(service)
    with tx() as conn:
        row = conn.execute("SELECT * FROM memory_stores WHERE id = %s", (chosen,)).fetchone()
        audit = str(conn.execute("SELECT detail FROM audit_events WHERE tenant_id = %s", (world.home.id,)).fetchall())
    sent = [(i, v) for reference, i, v in outside.sent if reference == str(row["tenant_ref"])]
    assert {i for i, _ in sent} == ids and all(len(v) == 384 and all(isinstance(x, float) for x in v) for _, v in sent)
    assert str(world.home.id) not in str(outside.held)
    assert b"a-key-nobody" not in bytes(row["secret"]) and unseal(row) == "a-key-nobody-may-see" and "a-key-nobody" not in audit
    assert stores.statement("qdrant", "10.0.0.9") in audit


def test_a_wrong_answer_from_outside_reveals_nothing(world, service, outside, ask):
    mine, theirs = note(world.home, TEXTS[0]), note(world.foreign, TEXTS[0])
    elsewhere = [note(world.home, t) for t in TEXTS[1:]]
    choose(world.home)
    work(service)
    outside.extra = [theirs, "not-an-id", "'; DROP TABLE memories; --", *elsewhere]
    assert recall(world.home) == {mine}  # closeness is worked out here again, so unrelated ones do not get in either


def test_when_the_store_is_down_the_built_in_search_answers(world, service, outside, ask):
    mine = note(world.home, TEXTS[0])
    chosen = str(choose(world.home))
    work(service)
    outside.down = True
    assert recall(world.home) == {mine} and status(world.home)[chosen]["last_error"] == "down"
    _, answer = store.find(world.home.id, world.home.project, "blank", 5)
    assert answer.store_failed and answer.store == "builtin"
    outside.down = False
    work(service)
    assert status(world.home)[chosen]["last_error"] is None
    assert store.find(world.home.id, world.home.project, "blank", 5)[1].store == "qdrant"


def test_a_deleted_memory_is_removed_outside_even_after_an_outage(world, service, outside):
    first, second = (note(world.home, t) for t in TEXTS[:2])
    chosen = str(choose(world.home))
    work(service)
    outside.down = True
    with tx() as conn:
        store.forget(conn, world.home.id, [first])
    work(service)
    waiting = status(world.home)[chosen]
    assert (waiting["to_remove"], waiting["last_error"]) == (1, "down") and waiting["next_at"] > waiting["failed_at"]
    outside.down = False
    work(service)
    assert status(world.home)[chosen]["to_remove"] == 0 and set(outside.mine) == {second}


def test_a_memory_deleted_while_it_is_being_sent_does_not_stay(world, service, outside):
    first = note(world.home, TEXTS[0])
    service.embed_missing()
    choose(world.home)

    def delete():
        with tx() as conn:
            store.forget(conn, world.home.id, [first])

    outside.during = delete
    work(service)
    assert outside.sent and outside.mine == {}


def test_switching_keeps_the_old_store_until_the_new_one_is_ready(world, service, outside, ask):
    mine = note(world.home, TEXTS[0])
    old = str(choose(world.home))
    work(service)
    new = str(choose(world.home, "pinecone", "https://index-1.svc.example.pinecone.io"))
    with pytest.raises(LunaError):
        choose(world.home)
    assert {status(world.home)[i]["status"] for i in (old, new)} == {"active", "indexing"} and recall(world.home) == {mine}
    work(service)
    assert set(status(world.home)) == {new} and status(world.home)[new]["status"] == "active"
    with tx() as conn:
        gone = conn.execute("SELECT status, secret, tenant_ref FROM memory_stores WHERE id = %s", (old,)).fetchone()
    assert (gone["status"], gone["secret"]) == ("removed", None) and outside.held[str(gone["tenant_ref"])] == {}


def test_going_back_to_built_in_empties_the_store_or_admits_it_could_not(world, service, outside):
    note(world.home, TEXTS[0])
    chosen = choose(world.home)
    work(service)
    outside.down = True
    with tx() as conn:
        stores.stop(conn, world.home.id, world.home.user, chosen)
    work(service)
    assert status(world.home)[str(chosen)]["status"] == "removing"
    with pytest.raises(LunaError), tx() as conn:
        stores.abandon(conn, world.foreign.id, world.foreign.user, chosen)
    with tx() as conn:
        stores.abandon(conn, world.home.id, world.home.user, chosen)
        left = conn.execute("SELECT detail FROM audit_events WHERE tenant_id = %s AND action = 'memory.store_abandoned'", (world.home.id,)).fetchone()["detail"]
    assert left["may_still_hold"] == 1 and status(world.home) == {}


def test_a_store_needs_the_exact_agreement(world):
    with pytest.raises(LunaError) as caught, tx() as conn:
        stores.add(conn, world.home.id, world.home.user, kind="qdrant", address=("10.0.0.9", 6333, False), key=None, collection="c", agreed="yes")
    assert caught.value.details["fields"][0]["field"] == "agreed" and status(world.home) == {}


@pytest.mark.parametrize(("kind", "url", "expected"), [
    ("qdrant", "http://10.0.0.9", ("10.0.0.9", 6333, False)), ("qdrant", "https://x.cloud.qdrant.io:6333/", ("x.cloud.qdrant.io", 6333, True)),
    ("pinecone", "idx-1.svc.region.pinecone.io", ("idx-1.svc.region.pinecone.io", 443, True)),
    ("pinecone", "https://pinecone.io.example.test", None), ("pinecone", "http://idx.svc.pinecone.io", None), ("qdrant", "https://user:pass@host", None),
    ("qdrant", "https://host/path", None), ("qdrant", "ftp://host", None), ("qdrant", "http://host:99999", None), ("qdrant", "", None),
])
def test_addresses(kind, url, expected):
    if expected:
        assert stores.parse_address(kind, url) == expected
    else:
        with pytest.raises(LunaError):
            stores.parse_address(kind, url)


def test_a_small_project_is_found_behind_many_memories_of_another(world, service, outside, ask):
    """An outside store knows no projects, so its closest matches may all belong to somebody else."""
    texts = [f"A blank discount means zero, note {chr(97 + i // 26)}{chr(97 + i % 26)}." for i in range(110)]
    with tx() as conn:
        for text in texts:
            store.remember(conn, world.home.id, world.home.other_project, NoteFact(topic="decision", text=text, why="It matters."), author=world.home.user)
    mine = note(world.home, "Every blank discount in this file means that nobody typed it.")
    choose(world.home)
    work(service)
    found, answer = store.find(world.home.id, world.home.project, "blank discount means zero", 5)
    assert answer.store == "qdrant" and [i for i, _ in found] == [mine]


def test_a_slow_store_holds_nobody_up(world, service, outside, monkeypatch):
    from luna_memory import main

    monkeypatch.setattr(main, "SEARCH_SECONDS", 0.3)
    note(world.home, TEXTS[0])
    chosen = str(choose(world.home))
    work(service)
    release = threading.Event()
    monkeypatch.setattr(outside, "search", lambda *_: release.wait(20) and [])
    with tx() as conn:
        for org in (world.home, world.home, world.foreign):
            conn.execute("INSERT INTO memory_requests (tenant_id, query) VALUES (%s, 'blank')", (org.id,))
    begun = time.monotonic()
    assert service.answer() == 3
    spent = time.monotonic() - begun
    release.set()
    with tx() as conn:
        rows = conn.execute("SELECT tenant_id, store, store_failed, vector IS NOT NULL AS searched FROM memory_requests WHERE tenant_id = ANY(%s)", ([world.home.id, world.foreign.id],)).fetchall()
        conn.execute("DELETE FROM memory_requests")
    assert spent < 5 and {(r["store"], r["searched"]) for r in rows} == {("builtin", True)}
    assert sorted(r["store_failed"] for r in rows) == [False, True, True]
    assert status(world.home)[chosen]["last_error"] == "The store did not answer in time."


def test_the_same_store_is_not_added_twice(world, service, outside):
    note(world.home, TEXTS[0])
    first = choose(world.home)
    work(service)

    def again():
        with pytest.raises(LunaError) as caught:
            choose(world.home)
        assert caught.value.code == ErrorCode.CONFLICT
        return caught.value.message

    assert "already use" in again()
    outside.down = True
    with tx() as conn:
        stores.stop(conn, world.home.id, world.home.user, first)
    assert "still being emptied" in again()
    assert choose(world.foreign)  # another organization may use the same address
    outside.down = False
    work(service)
    assert choose(world.home)


def test_the_heartbeat_tells_when_the_model_is_missing(database, monkeypatch):
    from luna_memory import main

    monkeypatch.setenv("HOSTNAME", "memory-test")
    for ready, queues in ((True, ["memory"]), (False, ["memory-without-model"])):
        stop = threading.Event()
        thread = threading.Thread(target=main.keep_beating, args=(ready, stop))
        thread.start()
        try:
            for _ in range(100):
                with tx() as conn:
                    row = conn.execute("SELECT queues FROM worker_heartbeats WHERE worker = 'memory-test'").fetchone()
                if row and row["queues"] == queues:
                    break
                time.sleep(0.05)
        finally:
            stop.set()
            thread.join(5)
        assert row["queues"] == queues
    with tx() as conn:
        conn.execute("DELETE FROM worker_heartbeats WHERE worker = 'memory-test'")
