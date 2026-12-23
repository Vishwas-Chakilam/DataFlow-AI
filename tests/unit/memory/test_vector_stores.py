"""One set of expectations for every outside store, run against servers that accept only documented requests.

To run it against a real Qdrant as well, start one of your own and set LUNA_TEST_QDRANT_URL and LUNA_TEST_QDRANT_KEY:

    docker run -d --rm --name luna-test-qdrant --memory 256m -p 127.0.0.1:56333:6333 -e QDRANT__SERVICE__API_KEY=test-key qdrant/qdrant
    LUNA_TEST_QDRANT_URL=http://127.0.0.1:56333 LUNA_TEST_QDRANT_KEY=test-key uv run pytest tests/unit/memory/test_vector_stores.py
"""

from __future__ import annotations

import os
import uuid
from dataclasses import replace
from urllib.parse import urlsplit

import pytest
from fake_stores import KEY, FakePinecone, FakeQdrant, serving

from luna_connect.egress import Target
from luna_domain.errors import ErrorCode, LunaError
from luna_memory.stores import ANSWER_BYTES, Address, Pinecone, Qdrant

REAL = os.environ.get("LUNA_TEST_QDRANT_URL")
FAKES = {"qdrant": (Qdrant, FakeQdrant), "pinecone": (Pinecone, FakePinecone)}
A, B, C = (str(uuid.UUID(int=i)) for i in (1, 2, 3))


def address(port, key=KEY, collection="c", host="127.0.0.1"):
    return Address(Target(host, port, "127.0.0.1"), False, key, str(uuid.uuid4()), collection)


@pytest.fixture(params=["qdrant", "pinecone", *(["real qdrant"] if REAL else [])])
def place(request):
    """(adapter class, address, the fake or None)"""
    if request.param == "real qdrant":
        parts = urlsplit(REAL)
        yield Qdrant, address(parts.port, os.environ.get("LUNA_TEST_QDRANT_KEY"), f"luna-test-{uuid.uuid4().hex}", parts.hostname), None
        return
    adapter, fake = FAKES[request.param]
    fake = fake()
    with serving(fake) as port:
        yield adapter, address(port), fake


def test_what_goes_in_can_be_found_counted_and_removed(place):
    adapter, where, _ = place
    store = adapter(where, 4)
    store.check()
    store.check()  # again, with everything in place
    assert store.count() == 0 and store.search([1, 0, 0, 0], 5) == []
    store.upsert([(A, [1, 0, 0, 0]), (B, [0.6, 0.8, 0, 0]), (C, [0, 0, 1, 0])])
    assert store.search([1, 0, 0, 0], 2) == [A, B] and store.count() == 3
    store.upsert([(A, [0, 0, 0, 1])])  # the same memory again replaces its vector
    assert store.count() == 3 and store.search([0, 0, 0, 1], 1) == [A]
    store.delete([A, str(uuid.uuid4())])
    store.delete([A])
    assert store.count() == 2 and A not in store.search([0, 0, 0, 1], 5)
    store.delete(None)
    store.delete(None)
    assert store.count() == 0
    store.upsert([])
    store.delete([])


def test_organizations_sharing_a_store_do_not_see_each_other(place):
    adapter, where, _ = place
    ours, theirs = adapter(where, 4), adapter(replace(where, tenant=str(uuid.uuid4())), 4)
    ours.check()
    ours.upsert([(A, [1, 0, 0, 0])])
    theirs.upsert([(B, [1, 0, 0, 0])])
    assert ours.search([1, 0, 0, 0], 5) == [A] and theirs.search([1, 0, 0, 0], 5) == [B]
    theirs.delete([A])
    theirs.delete(None)
    assert ours.search([1, 0, 0, 0], 5) == [A] and theirs.count() == 0


def code(call, *args):
    with pytest.raises(LunaError) as caught:
        call(*args)
    assert KEY not in caught.value.message
    return caught.value.code


def test_a_wrong_key_and_a_store_for_other_vectors_are_refused(place):
    adapter, where, fake = place
    adapter(where, 4).check()
    assert code(adapter(replace(where, key="wrong"), 4).check) == ErrorCode.SOURCE_LOGIN_FAILED
    assert code(adapter(where, 5).check) == ErrorCode.SOURCE_FAILED


@pytest.mark.parametrize("kind", FAKES)
@pytest.mark.parametrize(("reply", "expected"), [
    ((302, "", {"Location": "http://127.0.0.1:1/"}), ErrorCode.SOURCE_FAILED), ((429, "{}", {}), ErrorCode.SOURCE_UNREACHABLE), ((503, "{}", {}), ErrorCode.SOURCE_UNREACHABLE),
    ((400, '{"message": "secret details"}', {}), ErrorCode.SOURCE_FAILED), ((200, "<html>", {}), ErrorCode.SOURCE_FAILED), ((200, "[1]", {}), ErrorCode.SOURCE_FAILED),
    ((200, '{"result": {"points": [1]}, "matches": 7}', {}), ErrorCode.SOURCE_FAILED), ((200, b" " * (ANSWER_BYTES + 1), {}), ErrorCode.SOURCE_FAILED),
])
def test_odd_answers_become_plain_errors(kind, reply, expected):
    adapter, fake = FAKES[kind][0], FAKES[kind][1]()
    fake.reply = reply
    with serving(fake) as port:
        with pytest.raises(LunaError) as caught:
            adapter(address(port), 4).search([1, 0, 0, 0], 5)
        assert caught.value.code == expected and "secret details" not in caught.value.message
        assert len(fake.requests) == 1  # a redirect is not followed


def test_work_that_is_only_acknowledged_does_not_count_as_done():
    fake = FakeQdrant()
    with serving(fake) as port:
        store = Qdrant(address(port), 4)
        store.check()
        for state in ("acknowledged", "wait_timeout"):
            fake.result = state
            assert code(store.upsert, [(A, [1, 0, 0, 0])]) == code(store.delete, [A]) == ErrorCode.SOURCE_UNREACHABLE


def test_an_unencrypted_public_address_and_a_closed_port_are_refused():
    public = Address(Target("store.example.test", 6333, "93.184.216.34"), False, KEY, "t", "c")
    assert code(Qdrant, public, 4) == ErrorCode.SOURCE_TLS_FAILED and KEY not in repr(public)
    assert code(Qdrant(address(1), 4, seconds=2).count) == ErrorCode.SOURCE_UNREACHABLE


def test_nothing_but_ids_vectors_and_the_reference_is_sent():
    for adapter, fake in ((a, f()) for a, f in FAKES.values()):
        with serving(fake) as port:
            where = address(port)
            store = adapter(where, 4)
            store.check()
            store.upsert([(A, [1, 0, 0, 0])])
            store.search([1, 0, 0, 0], 5)
            store.delete([A])
        allowed = {A, where.tenant, "tenant", "Cosine", "keyword"}
        words = {v for _, _, _, body in fake.requests for v in _strings(body)}
        assert words <= allowed
        assert {h.lower() for _, _, headers, _ in fake.requests for h in headers} <= {
            "host", "accept-encoding", "content-length", "content-type", "user-agent", "api-key", "x-pinecone-api-version"}


def _strings(body):
    if isinstance(body, dict):
        return {s for v in body.values() for s in _strings(v)}
    if isinstance(body, list):
        return {s for v in body for s in _strings(v)}
    return {body} if isinstance(body, str) else set()
