"""Saving, strengthening, evicting and deleting memories against a real PostgreSQL."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

import psycopg
import pytest
from memory_fakes import CANARY, NOW, fingerprint, finished
from psycopg.types.json import Jsonb

from luna_domain import memory as rules
from luna_domain.contracts import DataContract
from luna_domain.memory import MAX_FACTS, profile_layout, select
from luna_platform import memory as store
from luna_platform.db import tx

FP = fingerprint()


def save(org, run, dataset, *, compared_with=None, facts=None, seen=NOW, project=None, conn=None):
    source = finished()
    layout = profile_layout(source.profile)
    arguments = (org.id, project or org.project, run, dataset, facts if facts is not None else select(source))
    keywords = {"compared_with": compared_with, "fingerprint": FP, "layout": layout, "seen": seen}
    if conn is not None:
        return store.save_run(conn, *arguments, **keywords)
    with tx() as own:
        return store.save_run(own, *arguments, **keywords)


def kept(org):
    with tx() as conn:
        return store.candidates(conn, org.id)


def test_a_repeated_save_changes_nothing(world):
    data = world.dataset(world.home)
    run, total = world.run(world.home, data), len(select(finished()))
    assert save(world.home, run, data) == {"added": total, "confirmed": 0, "replaced": 0, "evicted": 0}
    before = kept(world.home)
    assert save(world.home, run, data)["added"] == 0
    assert kept(world.home) == before and {m["runs"] for m in before} == {1}
    assert CANARY.lower() not in str(before).lower()


def test_another_run_strengthens_and_a_new_answer_replaces(world):
    data, later = world.dataset(world.home), world.dataset(world.home)
    save(world.home, world.run(world.home, data), data)
    contract = [f for f in select(finished(data_contract=DataContract(event_id_column="region"))) if f.kind == "contract"]
    second = world.run(world.home, later)
    assert save(world.home, second, later, seen=NOW + timedelta(days=1))["added"] == 0
    assert {m["runs"] for m in kept(world.home)} == {2}
    assert save(world.home, world.run(world.home, later), later, facts=contract, seen=NOW + timedelta(days=2))["replaced"] == 1
    changed = {m["fact"]["kind"]: m for m in kept(world.home)}["contract"]
    assert changed["runs"] == 1 and changed["fact"]["roles"][0] == {"name": "region", "role": "event_id"}
    # a slow save of an older run does not bring the old answer back
    assert save(world.home, second, later, seen=NOW + timedelta(days=1))["replaced"] == 0
    assert {m["fact"]["kind"]: m for m in kept(world.home)}["contract"]["fact"] == changed["fact"]


def test_organizations_and_projects_do_not_mix(world):
    data = world.dataset(world.home)
    run = world.run(world.home, data)
    save(world.home, run, data)
    assert kept(world.foreign) == []
    ids = [m["id"] for m in kept(world.home)]
    with tx() as conn:
        assert store.forget(conn, world.foreign.id, ids) == 0
        assert store.forget_datasets(conn, world.foreign.id, [data]) == 0
    assert len(kept(world.home)) == len(ids)
    assert save(world.foreign, run, data)["added"] == 0  # another organization's dataset is not a source
    theirs = world.dataset(world.foreign)
    with pytest.raises(psycopg.errors.ForeignKeyViolation), tx() as conn:
        conn.execute("INSERT INTO memory_sources VALUES (%s, %s, %s, %s)", (world.foreign.id, ids[0], world.run(world.foreign, theirs), theirs))
    assert save(world.home, run, data, project=world.home.other_project)["added"] == len(ids)


def test_caps_evict_the_oldest_and_never_the_neighbour(world, monkeypatch):
    monkeypatch.setattr(store, "to_evict", lambda rows: rules.to_evict(rows, project_cap=5, tenant_cap=8))
    old = world.dataset(world.home)
    save(world.home, world.run(world.home, old), old, facts=select(finished())[:4], seen=NOW - timedelta(days=90))
    other = world.dataset(world.foreign)
    save(world.foreign, world.run(world.foreign, other), other, facts=select(finished())[:3], seen=NOW - timedelta(days=900))
    result = save(world.home, world.run(world.home, old), old, facts=select(finished())[4:8])
    assert result["added"] == 4 and result["evicted"] == 3 and len(kept(world.home)) == 5 and len(kept(world.foreign)) == 3
    assert {m["last_seen"] for m in kept(world.home)} == {NOW, NOW - timedelta(days=90)}


def test_memory_can_be_switched_off(world):
    data = world.dataset(world.home)
    with tx() as conn:
        assert store.enabled(conn, world.home.id)
        conn.execute("INSERT INTO memory_settings (tenant_id, enabled, updated_by) VALUES (%s, false, %s)", (world.home.id, world.home.user))
    assert save(world.home, world.run(world.home, data), data)["added"] == 0 and kept(world.home) == []


def test_deleting_either_dataset_of_a_comparison_removes_it(world):
    first, second, third = (world.dataset(world.home) for _ in range(3))
    change = [rules.ChangeFact(added=["channel"])]
    save(world.home, world.run(world.home, second), second, compared_with=first, facts=[*change, *select(finished())[:1]])
    save(world.home, world.run(world.home, third), third, facts=select(finished()))
    with tx() as conn:
        assert store.forget_datasets(conn, world.home.id, [first]) == 1
    assert {m["fact"]["kind"] for m in kept(world.home)} == {f.kind for f in select(finished())}  # what the other run taught stays
    save(world.home, world.run(world.home, second), second, facts=select(finished()), seen=NOW + timedelta(days=1))
    with tx() as conn:  # confirmed by two datasets, and still removed with one of them
        assert store.forget_datasets(conn, world.home.id, [third]) == len(select(finished()))
    assert kept(world.home) == []


def test_memories_are_hidden_as_soon_as_deletion_is_requested(world):
    data = world.dataset(world.home)
    run = world.run(world.home, data)
    save(world.home, run, data)
    with tx() as conn:
        conn.execute("UPDATE dataset_versions SET status = 'deleted' WHERE id = %s", (data,))
    assert kept(world.home) == []
    assert save(world.home, run, data)["added"] == 0


def test_a_save_that_races_a_deletion_leaves_nothing(world):
    data = world.dataset(world.home)
    run, saved, deleted = world.run(world.home, data), threading.Event(), []

    def delete():
        saved.wait(10)
        with tx() as conn:
            conn.execute("UPDATE dataset_versions SET status = 'deleted' WHERE id = %s", (data,))  # waits for the save
            deleted.append(store.forget_datasets(conn, world.home.id, [data]))

    thread = threading.Thread(target=delete)
    thread.start()
    with tx() as conn:
        assert save(world.home, run, data, conn=conn)["added"] == len(select(finished()))
        saved.set()
        thread.join(0.5)
        assert thread.is_alive() and not deleted
    thread.join(10)
    assert deleted == [len(select(finished()))]
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM memories WHERE tenant_id = %s", (world.home.id,)).fetchone()["n"] == 0


def test_forgetting_also_clears_what_other_plans_said(world):
    data, other = world.dataset(world.home), world.dataset(world.home)
    save(world.home, world.run(world.home, data), data)
    gone = kept(world.home)[0]["id"]
    run = world.run(world.home, other)
    decisions = [{"rule_id": "PLAN-111", "subject": "x", "outcome": "noted", "reason": "r", "facts": {"memory": "m1"}},
                 {"rule_id": "PLAN-090", "subject": "publish", "outcome": "added", "reason": "r", "facts": {}}]
    stays = str(uuid.uuid4())
    with tx() as conn:
        conn.execute("UPDATE plan_revisions SET memories = %s, decisions = %s WHERE run_id = %s", (
            Jsonb([{"ref": "m1", "id": gone, "used": True}, {"ref": "m2", "id": stays, "used": False}]), Jsonb(decisions), run))
        assert store.forget_datasets(conn, world.home.id, [data]) == len(select(finished()))
        plan = conn.execute("SELECT memories, decisions FROM plan_revisions WHERE run_id = %s", (run,)).fetchone()
    assert plan == {"memories": [{"ref": "m2", "id": stays, "used": False}], "decisions": decisions[1:]}


def test_a_replaced_or_evicted_memory_leaves_no_trace_in_plans(world, monkeypatch):
    data = world.dataset(world.home)
    run = world.run(world.home, data)
    contract = [f for f in select(finished()) if f.kind == "contract"]
    save(world.home, run, data, facts=contract)

    def cite():
        with tx() as conn:
            conn.execute("UPDATE plan_revisions SET memories = %s, decisions = %s WHERE run_id = %s", (
                Jsonb([{"ref": "m1", "id": kept(world.home)[0]["id"], "used": True}]),
                Jsonb([{"rule_id": "PLAN-111", "subject": "x", "outcome": "noted", "reason": "r", "facts": {"memory": "m1"}}]), run))

    def said():
        with tx() as conn:
            return conn.execute("SELECT memories, decisions FROM plan_revisions WHERE run_id = %s", (run,)).fetchone()

    cite()
    old = kept(world.home)[0]["id"]
    other = [f for f in select(finished(data_contract=DataContract(event_id_column="region"))) if f.kind == "contract"]
    assert save(world.home, run, data, facts=other, seen=NOW + timedelta(days=1))["replaced"] == 1
    assert kept(world.home)[0]["id"] != old and said() == {"memories": [], "decisions": []}
    cite()
    monkeypatch.setattr(store, "to_evict", lambda rows: [r.id for r in rows])
    assert save(world.home, run, data, facts=[], seen=NOW)["evicted"] == 1
    assert said() == {"memories": [], "decisions": []}


def test_a_vector_is_made_again_only_when_the_words_changed(world):
    data = world.dataset(world.home)
    run = world.run(world.home, data)
    save(world.home, run, data)

    def vectors():
        with tx() as conn:
            return {r["kind"]: r["model"] for r in conn.execute("SELECT kind, model FROM memories WHERE tenant_id = %s", (world.home.id,)).fetchall()}

    with tx() as conn:
        conn.execute("UPDATE memories SET vector = %s, model = 'm/1' WHERE tenant_id = %s", (b"\1" * 8, world.home.id))
    outcome = next(f for f in select(finished()) if f.kind == "outcome")
    save(world.home, run, data, facts=[*select(finished()), outcome.model_copy(update={"score": 0.99})], seen=NOW + timedelta(days=1))
    assert vectors().pop("outcome") is None and {m for k, m in vectors().items() if k != "outcome"} == {"m/1"}


def test_facts_are_checked_again_before_they_are_written(world):
    data = world.dataset(world.home)
    planted = rules.CheckFact.model_construct(kind="check", rule_id="MISS-001", column="person@example.test", share=0.5)
    with pytest.raises(ValueError):
        save(world.home, world.run(world.home, data), data, facts=[planted])
    assert kept(world.home) == [] and MAX_FACTS == 16
