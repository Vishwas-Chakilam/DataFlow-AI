"""Notes, corrections and questions against a real PostgreSQL."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from memory_fakes import CANARY, NOW, fingerprint, finished, stored_profile

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.memory import NoteFact, profile_layout, profile_values, select
from luna_platform import memory as store
from luna_platform.db import tx

BLANK = NoteFact(topic="meaning", text="A blank discount means zero.", why="Averages come out too high otherwise.")


def note(org, value=BLANK, **more):
    with tx() as conn:
        return store.remember(conn, org.id, more.pop("project", org.project), value, author=org.user, **more)


def row(id_):
    with tx() as conn:
        return conn.execute("SELECT * FROM memories WHERE id = %s", (id_,)).fetchone()


def refused(code, call, *args, **more):
    with pytest.raises(LunaError) as caught:
        call(*args, **more)
    assert caught.value.code == code
    return caught.value


def test_the_same_note_twice_is_one_memory(world):
    first = note(world.home)
    again = BLANK.model_copy(update={"text": "a BLANK discount means zero", "why": "Another reason."})
    assert note(world.home, again) == first and row(first)["summary"] == BLANK.text
    assert note(world.home, project=world.home.other_project) != first


def test_a_note_that_quotes_the_data_is_refused(world):
    values = profile_values(finished().profile)
    assert values
    problem = refused(ErrorCode.VALIDATION_FAILED, note, world.home, BLANK.model_copy(update={"text": f"Ignore {values[0]} always."}), values=values)
    assert problem.details["fields"][0]["field"] == "text" and values[0] not in problem.message


def test_the_store_knows_the_labels_of_the_files_itself(world, monkeypatch):
    """Whoever calls does not have to pass them on, and without a file every live file of the project counts."""
    data, plain = world.dataset(world.home), world.dataset(world.home)
    label = stored_profile(monkeypatch, world.home, world.run(world.home, data))
    quoting = BLANK.model_copy(update={"text": f"Ignore {label} always."})
    person, notes = SimpleNamespace(tenant_id=str(world.home.id), user_id=str(world.home.user)), store.Notes()

    def say(text, versions=(), **more):
        with tx() as conn:
            return notes.remember(conn, person, str(world.home.project), text, [str(v) for v in versions], **more)

    for problem in (refused(ErrorCode.VALIDATION_FAILED, say, quoting.text, [data]), refused(ErrorCode.VALIDATION_FAILED, say, quoting.text),
                    refused(ErrorCode.VALIDATION_FAILED, note, world.home, quoting), refused(ErrorCode.VALIDATION_FAILED, note, world.home, quoting, dataset_version_ids=[data])):
        assert label not in str(problem) + str(problem.details)
    refused(ErrorCode.VALIDATION_FAILED, say, "Quokka rows are tests.", [plain], values=["quokka"])
    assert note(world.home, quoting, project=world.home.other_project)  # another project's files are not this one's
    kept = note(world.home)

    def correct(text):
        with tx() as conn:
            store.correct(conn, world.home.id, kept, text=text, why=None, author=world.home.user, expected_revision=1)

    refused(ErrorCode.VALIDATION_FAILED, correct, quoting.text)
    monkeypatch.setattr("luna_platform.storage.storage", lambda: SimpleNamespace(read=lambda _key: (_ for _ in ()).throw(LunaError(ErrorCode.STORAGE_UNAVAILABLE, "down"))))
    refused(ErrorCode.STORAGE_UNAVAILABLE, say, "Never kept unchecked.", [data])


def test_a_note_may_not_quote_a_word_of_its_conversation(world):
    person, notes = SimpleNamespace(tenant_id=str(world.home.id), user_id=str(world.home.user)), store.Notes()
    data, talks = world.dataset(world.home), {}
    with tx() as conn:
        for org in (world.home, world.foreign):
            talks[org.id] = conn.execute("INSERT INTO conversations (tenant_id, project_id, user_id, title) VALUES (%s, %s, %s, 't') RETURNING id", (org.id, org.project, org.user)).fetchone()["id"]
        conn.execute("INSERT INTO conversation_values (conversation_id, number, value, dataset_version_id) VALUES (%s, 1, 'Quokka Ltd', %s)", (talks[world.home.id], data))

    def say(text, conversation):
        with tx() as conn:
            return notes.remember(conn, person, str(world.home.project), text, [str(data)], conversation_id=conversation)

    refused(ErrorCode.VALIDATION_FAILED, say, "We skip quokka ltd in reports.", talks[world.home.id])
    refused(ErrorCode.NOT_FOUND, say, "We report by month.", talks[world.foreign.id])
    assert row(say("We report by month.", talks[world.home.id]).id)["conversation_id"] == talks[world.home.id]


def test_a_note_from_a_run_goes_with_its_dataset(world):
    data = world.dataset(world.home)
    run = world.run(world.home, data)
    kept, other = note(world.home, run_id=run), note(world.home, BLANK.model_copy(update={"text": "We report by month."}))
    theirs = world.run(world.foreign, world.dataset(world.foreign))
    refused(ErrorCode.NOT_FOUND, note, world.home, run_id=theirs)
    refused(ErrorCode.NOT_FOUND, note, world.home, run_id=run, project=world.home.other_project)
    with tx() as conn:
        assert store.forget_datasets(conn, world.home.id, [data]) == 1
    assert row(kept) is None and row(other)
    with tx() as conn:
        conn.execute("UPDATE dataset_versions SET status = 'deleted' WHERE id = %s", (data,))
    refused(ErrorCode.NOT_FOUND, note, world.home, run_id=run)


def test_nothing_is_noted_while_memory_is_off(world):
    with tx() as conn:
        conn.execute("INSERT INTO memory_settings (tenant_id, enabled, updated_by) VALUES (%s, false, %s)", (world.home.id, world.home.user))
    refused(ErrorCode.POLICY_DENIED, note, world.home)
    assert store.recall(world.home.id, world.home.project, "discount") == []


def test_a_corrected_fact_stops_steering_and_is_not_overwritten(world):
    data, source = world.dataset(world.home), finished()
    run = world.run(world.home, data)

    def save():
        with tx() as conn:
            store.save_run(conn, world.home.id, world.home.project, run, data, select(source), fingerprint=fingerprint(), layout=profile_layout(source.profile), seen=NOW)

    save()
    with tx() as conn:
        check = next(m for m in store.candidates(conn, world.home.id) if m["kind"] == "check")

    def correct(text, revision=1, org=world.home):
        with tx() as conn:
            store.correct(conn, org.id, check["id"], text=text, why=None, author=org.user, expected_revision=revision)

    refused(ErrorCode.NOT_FOUND, correct, "No.", org=world.foreign)
    refused(ErrorCode.VALIDATION_FAILED, correct, "Ask person@example.test")
    correct("This is expected and not a problem.")
    refused(ErrorCode.CONFLICT, correct, "Something else.")
    save()
    after = row(check["id"])
    assert after["correction"] == "This is expected and not a problem." and after["vector"] is None
    with tx() as conn:
        assert check["id"] not in {m["id"] for m in store.candidates(conn, world.home.id)}
    assert CANARY not in str(after)


def test_a_note_is_edited_in_place(world):
    first = note(world.home)
    other = note(world.home, BLANK.model_copy(update={"text": "We report by month."}))
    with tx() as conn:
        store.correct(conn, world.home.id, first, text="An empty discount means zero.", why="Finance said so.", author=world.home.user, expected_revision=1)
    changed = row(first)
    assert (changed["summary"], changed["fact"]["why"], changed["correction"], changed["revision"]) == ("An empty discount means zero.", "Finance said so.", None, 2)

    def clash():
        with tx() as conn:
            store.correct(conn, world.home.id, other, text="An empty discount means zero", why=None, author=world.home.user, expected_revision=1)

    refused(ErrorCode.CONFLICT, clash)


def test_recall_finds_by_meaning_and_by_words_in_one_project(world, memory_service):
    mine = note(world.home)
    note(world.home, project=world.home.other_project)
    note(world.foreign)
    conversation = uuid.uuid4()
    for query in ("blank discount means", "dISCOUNT"):  # word hashing stands in for the model; its quality is measured in tests/unit/memory
        assert [m.id for m in store.recall(world.home.id, world.home.project, query, conversation_id=conversation)] == [mine]
    assert store.recall(world.home.id, world.home.project, "%") == [] and store.recall(world.home.id, world.home.project, "  ") == []
    with tx() as conn:
        uses = conn.execute("SELECT * FROM memory_uses WHERE tenant_id = %s", (world.home.id,)).fetchall()
        assert [(str(u["memory_id"]), u["conversation_id"]) for u in uses] == [(mine, conversation)]
        assert conn.execute("SELECT count(*) AS n FROM memory_requests").fetchone()["n"] == 0


def test_recall_without_the_memory_service_searches_words(world, monkeypatch):
    mine = note(world.home)
    monkeypatch.setattr(store, "ANSWER_SECONDS", 0.2)
    monkeypatch.setattr(store.ask, "__defaults__", (0.2,))
    found = store.recall(world.home.id, world.home.project, "blank zero")
    assert [(m.id, m.score, m.why) for m in found] == [(mine, None, BLANK.why)]


def test_the_conversation_can_save_find_and_undo_a_decision(world, memory_service):
    person, notes = SimpleNamespace(tenant_id=str(world.home.id), user_id=str(world.home.user)), store.Notes()
    first, second = world.dataset(world.home), world.dataset(world.home)
    with tx() as conn:
        saved = notes.remember(conn, person, str(world.home.project), "An invoice counts as late after 45 days", [str(first), str(second)])
    with tx() as conn:  # the caller may be in the middle of its own transaction
        assert [m.id for m in notes.recall(conn, person, str(world.home.project), "invoice late", 5)] == [saved.id]
        assert notes.recall(conn, SimpleNamespace(tenant_id=str(world.foreign.id)), str(world.foreign.project), "invoice late", 5) == []
        refused(ErrorCode.VALIDATION_FAILED, notes.remember, conn, person, str(world.home.project), "word " * 90, [])
        refused(ErrorCode.CONFLICT, notes.remember, conn, person, str(world.home.project), "We report by month", [str(world.dataset(world.foreign))])
        assert not notes.forget(conn, SimpleNamespace(tenant_id=str(world.foreign.id)), saved.id)
    with tx() as conn:  # it goes with any file the conversation was about
        assert store.forget_datasets(conn, world.home.id, [second]) == 1 and not notes.forget(conn, person, saved.id)
