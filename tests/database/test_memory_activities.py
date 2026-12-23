"""Remember, recall, plan and delete through the real activities and SQL, with files in a dictionary and a test-only embedding."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime

import pytest
from layouts import PAIRS
from memory_fakes import CANARY, COLUMNS, PREDICTION, HashedEmbedder, decision, finished
from psycopg.types.json import Jsonb
from temporalio.testing import ActivityEnvironment

from luna_activities import memory, runs
from luna_domain.contracts import DataContract
from luna_domain.memory import RECALL_LIMIT
from luna_domain.receipts import ArtifactKind
from luna_domain.skill_format import Skill
from luna_domain.views import SummaryView
from luna_platform import deletions, guidance
from luna_platform import memory as store
from luna_platform.db import tx
from luna_workflows.messages import PlanRequest, RunRef

DATA = DataContract(event_id_column="invoice_id", order_column="updated_at", date_order={"due_date": "day_first"}, units={"amount": CANARY})


class Files(dict):
    def read(self, key):
        return self[key]

    def list(self, prefix):
        return [(k, datetime.now(UTC)) for k in self if k.startswith(prefix)]

    def delete(self, key):
        self.pop(key, None)


@pytest.fixture
def files(monkeypatch, memory_service):
    from luna_api import dispatcher

    held = Files()
    for module in (memory, runs, dispatcher):
        monkeypatch.setattr(module, "storage", lambda: held)
    return held


def analyzed(world, files, org=None, columns=COLUMNS, project=None, review="approved", **changes) -> tuple[RunRef, object]:
    """A finished run with its files, receipts, plan and a decided review."""
    org = org or world.home
    data = world.dataset(org, project, columns=[n for n, _ in columns])
    run = world.run(org, data, project, **({"data_contract": DATA.model_dump(mode="json"), "prediction_contract": PREDICTION.model_dump(mode="json")} | changes))
    source = finished(columns)
    summary = SummaryView(headline=CANARY, findings=[], source_rows=2000, analyzed_rows=2000, merged_rows=0, quarantined_rows=0, rejected_rows=0,
                          model_outcome="qualified", model_reason=CANARY)
    with tx() as conn:
        for kind, view in ((ArtifactKind.PROFILE, source.profile), (ArtifactKind.MODEL_REPORT, source.model), (ArtifactKind.SUMMARY, summary)):
            key, op = f"t/{org.id}/runs/{run}/{kind}", uuid.uuid4().hex
            files[key] = view.model_dump_json().encode()
            conn.execute("INSERT INTO manifests (op_key, tenant_id, run_id, node_id, status, attempt_token) VALUES (%s, %s, %s, %s, 'committed', %s)",
                         (op, org.id, run, str(kind), uuid.uuid4()))
            conn.execute("INSERT INTO artifacts (tenant_id, run_id, node_id, op_key, name, kind, media_type, sensitivity, retention_class, storage_key, sha256, bytes)"
                         " VALUES (%s, %s, %s, %s, %s, %s, 'application/json', 'aggregate', 'run', %s, 'x', 1)", (org.id, run, str(kind), op, f"{kind}.json", kind, key))
        for receipt in source.receipts:
            conn.execute("INSERT INTO node_states (tenant_id, run_id, node_id, kind, state, receipt, started_at) VALUES (%s, %s, %s, %s, %s, %s, now())",
                         (org.id, run, receipt.node_id, receipt.node_kind, "failed" if (receipt.node_kind, review) == ("missing", "rejected") else "completed", Jsonb(receipt.model_dump(mode="json"))))
        conn.execute("INSERT INTO reviews (tenant_id, run_id, node_id, plan_digest, reason, status, decided_by, expires_at) VALUES (%s, %s, 'missing-zebra-7731', 'd', %s, %s, %s, now())",
                     (org.id, run, CANARY, review, org.user))
        conn.execute("UPDATE plan_revisions SET decisions = %s WHERE run_id = %s", (Jsonb([decision("PLAN-060", "run").model_dump(mode="json")]), run))
        conn.execute("UPDATE dataset_versions SET storage_key = %s WHERE id = %s", (f"t/{org.id}/raw/{data}", data))
    files[f"t/{org.id}/raw/{data}"] = b"raw"
    return RunRef(str(org.id), str(run)), data


def starting(world, files, org=None, columns=COLUMNS, project=None, **changes) -> RunRef:
    ref, _ = analyzed(world, files, org, columns, project, **changes)
    with tx() as conn:
        conn.execute("UPDATE runs SET status = 'running', finished_at = NULL WHERE id = %s", (ref.run_id,))
    return ref


async def remember(ref):
    await ActivityEnvironment().run(memory.remember_run, ref)


async def plan(ref):
    await ActivityEnvironment().run(runs.plan_run, PlanRequest(ref.tenant_id, ref.run_id, "initial"))
    with tx() as conn:
        return conn.execute("SELECT * FROM plan_revisions WHERE run_id = %s AND source = 'luna'", (ref.run_id,)).fetchone()


def kept(org):
    with tx() as conn:
        return store.candidates(conn, org.id)


def embedded(org):
    """The models behind this organization's vectors, once the memory service has caught up."""
    for _ in range(100):
        with tx() as conn:
            models = {r["model"] for r in conn.execute("SELECT DISTINCT model FROM memories WHERE tenant_id = %s", (org.id,)).fetchall()}
        if models and None not in models and "old/1" not in models:
            break
        time.sleep(0.1)
    return models


async def test_a_finished_run_is_remembered_once_without_values(world, files):
    ref, _ = analyzed(world, files)
    await remember(ref)
    first = kept(world.home)
    assert {m["fact"]["kind"] for m in first} == {"contract", "outcome", "review", "plan", "schema", "check"}
    await remember(ref)
    assert kept(world.home) == first and {m["runs"] for m in first} == {1}
    with tx() as conn:
        everything = json.dumps([dict(r) for t in ("memories", "memory_sources") for r in conn.execute(f"SELECT * FROM {t} WHERE tenant_id = %s", (world.home.id,))]  # noqa: S608
                                + conn.execute("SELECT detail FROM audit_events WHERE tenant_id = %s", (world.home.id,)).fetchall(), default=str)
        assert conn.execute("SELECT count(*) AS n FROM audit_events WHERE action = 'memory.saved' AND object_id = %s", (ref.run_id,)).fetchone()["n"] == 1
    assert "zebra" not in everything.lower() and "2025-" not in everything


async def test_a_rejected_review_keeps_the_finding_behind_it(world, files):
    await remember(analyzed(world, files, review="rejected")[0])
    facts = [m["fact"] for m in kept(world.home)]
    assert next(f for f in facts if f["kind"] == "review") == {"kind": "review", "stage": "missing", "decision": "rejected", "rules": ["MISS-001"]}
    assert any(f["kind"] == "check" and f["rule_id"] == "MISS-001" for f in facts)
    assert "missing" not in next(f for f in facts if f["kind"] == "plan")["stages"]


async def test_a_run_that_did_not_finish_or_memory_switched_off_saves_nothing(world, files):
    ref, _ = analyzed(world, files)
    with tx() as conn:
        conn.execute("UPDATE runs SET status = 'failed' WHERE id = %s", (ref.run_id,))
    await remember(ref)
    other, _ = analyzed(world, files)
    with tx() as conn:
        conn.execute("INSERT INTO memory_settings (tenant_id, enabled, updated_by) VALUES (%s, false, %s)", (world.home.id, world.home.user))
    await remember(other)
    assert kept(world.home) == []


async def test_the_next_plan_says_what_luna_remembered(world, files):
    await remember(analyzed(world, files)[0])
    bare = starting(world, files, data_contract={}, prediction_contract=PREDICTION.model_dump(mode="json") | {"feature_columns": ["amount", "days_late"]})
    row = await plan(bare)
    said = {(d["rule_id"], d["subject"]) for d in row["decisions"] if "memory" in d["facts"]}
    assert said == {("PLAN-110", "invoice_id"), ("PLAN-111", "days_late")}
    assert 0 < len(row["memories"]) <= RECALL_LIMIT and {m["ref"] for m in row["memories"] if m["used"]} == {d["facts"]["memory"] for d in row["decisions"] if "memory" in d["facts"]}
    dedupe = next(n for n in row["graph"]["nodes"] if n["kind"] == "deduplicate")
    assert dedupe["params"]["key"] is None  # remembered, not declared


async def test_a_leak_is_not_repeated_for_another_outcome(world, files):
    await remember(analyzed(world, files)[0])
    other = PREDICTION.model_dump(mode="json") | {"target_column": "region", "feature_columns": ["amount", "days_late"]}
    row = await plan(starting(world, files, prediction_contract=other))
    assert row["memories"] and not {"PLAN-111", "PLAN-114"} & {d["rule_id"] for d in row["decisions"]}


async def test_recall_stays_inside_the_organization_and_can_be_switched_off(world, files):
    await remember(analyzed(world, files, world.foreign)[0])
    assert (await plan(starting(world, files)))["memories"] == []
    await remember(analyzed(world, files)[0])
    with tx() as conn:
        conn.execute("INSERT INTO memory_settings (tenant_id, enabled, updated_by) VALUES (%s, false, %s)", (world.home.id, world.home.user))
    assert (await plan(starting(world, files)))["memories"] == [] and kept(world.home)


async def test_a_similar_file_is_recognized_and_an_unrelated_one_is_not(world, files):
    before, _ = PAIRS["weather"]
    await remember(analyzed(world, files, columns=before, data_contract={}, prediction_contract=None)[0])
    embedded(world.home)
    grown = starting(world, files, columns=[*before, ("cloud_cover", "number")], data_contract={}, prediction_contract=None)
    assert (await plan(grown))["memories"]
    assert (await plan(starting(world, files, columns=PAIRS["loans"][0], data_contract={}, prediction_contract=None)))["memories"] == []


@pytest.mark.parametrize("broken", ["candidates", "slow"])
async def test_planning_goes_on_when_memory_fails(world, files, monkeypatch, caplog, broken):
    await remember(analyzed(world, files, columns=PAIRS["weather"][0], data_contract={}, prediction_contract=None)[0])

    def slow(*_):
        time.sleep(2)
        raise RuntimeError(CANARY)

    monkeypatch.setattr(memory, "RECALL_SECONDS", 0.5)
    monkeypatch.setattr(store, *(("candidates", lambda *_: 1 / 0) if broken == "candidates" else ("ask", slow)))
    with caplog.at_level(logging.WARNING):
        row = await plan(starting(world, files))
    assert row["memories"] == [] and row["graph"]["nodes"] and "recall_failed" in caplog.text and CANARY not in caplog.text


async def test_without_the_memory_service_the_same_layout_is_still_recognized(world, files, monkeypatch):
    monkeypatch.setattr(store, "ask", lambda *_: store.Answer())
    await remember(analyzed(world, files)[0])
    assert (await plan(starting(world, files)))["memories"]


async def test_a_new_model_replaces_the_old_vectors(world, files):
    await remember(analyzed(world, files, columns=PAIRS["weather"][0], data_contract={}, prediction_contract=None)[0])
    with tx() as conn:
        conn.execute("UPDATE memories SET vector = %s, model = 'old/1' WHERE tenant_id = %s", (b"\0" * 1536, world.home.id))
        conn.execute("SELECT pg_notify('luna_memory', '')")
    assert embedded(world.home) == {HashedEmbedder.model}
    grown = starting(world, files, columns=[*PAIRS["weather"][0], ("cloud_cover", "number")], data_contract={}, prediction_contract=None)
    assert (await plan(grown))["memories"]


async def test_a_comparison_belongs_to_both_datasets(world, files):
    earlier, old = analyzed(world, files)
    later, _ = analyzed(world, files, columns=[*COLUMNS, ("channel", "category")], baseline_run_id=uuid.UUID(earlier.run_id))
    await remember(later)
    assert [m["fact"]["added"] for m in kept(world.home) if m["fact"]["kind"] == "change"] == [["channel"]]
    with tx() as conn:
        store.forget_datasets(conn, world.home.id, [old])
    assert "change" not in {m["fact"]["kind"] for m in kept(world.home)} and kept(world.home)


def request_deletion(org, data):
    with tx() as conn:
        conn.execute("UPDATE dataset_versions SET status = 'deleted', deleted_at = now() WHERE id = %s", (data,))
        conn.execute("INSERT INTO deletions (tenant_id, dataset_version_id, requested_by) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (org.id, data, org.user))


async def test_deleting_a_dataset_deletes_its_memories_and_what_was_said_from_them(world, files):
    from luna_api.dispatcher import _delete_dataset

    ref, data = analyzed(world, files)
    await remember(ref)
    count = len(kept(world.home))
    later = starting(world, files, data_contract={})
    assert any("memory" in d["facts"] for d in (await plan(later))["decisions"])
    with tx() as conn:  # an outside store holds a vector for each of them
        conn.execute("UPDATE memories SET vector = '\\x00000000', model = 'm' WHERE tenant_id = %s", (world.home.id,))
        for port, status, stopped in ((1, "active", "NULL"), (2, "removing", "now()"), (3, "abandoned", "now()"), (4, "abandoned", "now() - interval '1 day'"), (5, "removed", "now()")):
            conn.execute(f"INSERT INTO memory_stores (tenant_id, kind, host, port, tls, statement, agreed_by, status, stopped_at) VALUES (%s, 'qdrant', 'q', %s, true, 's', %s, %s, {stopped})",  # noqa: S608
                         (world.home.id, port, world.home.user, status))
        conn.execute("INSERT INTO memory_sync (store_id, memory_id) SELECT id, gen_random_uuid() FROM memory_stores WHERE status = 'active'")  # somebody else's deletion
    request_deletion(world.home, data)
    _delete_dataset({"key": str(data), "tenant_id": str(world.home.id)})
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM memories WHERE tenant_id = %s", (world.home.id,)).fetchone()["n"] == 0
        receipt = conn.execute("SELECT receipt FROM deletions WHERE dataset_version_id = %s", (data,)).fetchone()["receipt"]
        row = conn.execute("SELECT memories, decisions FROM plan_revisions WHERE run_id = %s AND source = 'luna'", (later.run_id,)).fetchone()
        own = conn.execute("SELECT memories, decisions, guidance FROM plan_revisions WHERE run_id = %s", (ref.run_id,)).fetchall()
    assert receipt["memories_deleted"] == receipt["memories_to_remove_outside"] == receipt["memories_that_may_remain_outside"] == count and row["memories"] == [] and not any("memory" in d["facts"] for d in row["decisions"])
    assert all(p == {"memories": [], "decisions": [], "guidance": {}} for p in own)
    await remember(ref)  # a retry that arrives after the deletion
    assert kept(world.home) == []


async def test_a_restored_backup_does_not_bring_memories_back(world, files):
    """The restored copy has the dataset, its runs and its memories, as before the deletion."""
    ref, data = analyzed(world, files)
    await remember(ref)
    ledger = [{"tenant_id": str(world.home.id), "dataset_version_id": str(data), "requested_by": str(world.home.user)}]
    assert kept(world.home) and deletions.reapply(ledger) == 1
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM memories WHERE tenant_id = %s", (world.home.id,)).fetchone()["n"] == 0
    assert deletions.reapply(ledger) == 1


async def test_a_memory_deleted_while_planning_is_not_quoted(world, files, monkeypatch):
    await remember(analyzed(world, files)[0])
    real = runs.propose_plan

    async def propose(*args):
        outcome = await real(*args)
        with tx() as conn:
            store.forget(conn, world.home.id, [m["id"] for m in store.candidates(conn, world.home.id)])
        return outcome

    monkeypatch.setattr(runs, "propose_plan", propose)
    row = await plan(starting(world, files, data_contract={}))
    assert row["memories"] == [] and not any("memory" in d["facts"] for d in row["decisions"])


async def test_a_receipt_mentions_only_stores_that_got_a_copy(world, files):
    from luna_api.dispatcher import _delete_dataset

    for number, (status, expected) in enumerate((("removing", (True, False)), ("abandoned", (False, True)), ("removed", (False, False)))):
        ref, data = analyzed(world, files)
        await remember(ref)
        with tx() as conn:
            conn.execute("DELETE FROM memory_stores WHERE tenant_id = %s", (world.home.id,))
            conn.execute("INSERT INTO memory_stores (tenant_id, kind, host, port, tls, statement, agreed_by, status, stopped_at) VALUES (%s, 'qdrant', 'q', %s, true, 's', %s, %s, now())",
                         (world.home.id, number + 1, world.home.user, status))
        request_deletion(world.home, data)
        _delete_dataset({"key": str(data), "tenant_id": str(world.home.id)})
        with tx() as conn:
            receipt = conn.execute("SELECT receipt FROM deletions WHERE dataset_version_id = %s", (data,)).fetchone()["receipt"]
        assert (receipt["memories_to_remove_outside"] > 0, receipt["memories_that_may_remain_outside"] > 0) == expected and receipt["memories_deleted"]


async def test_a_memory_corrected_or_hidden_while_planning_is_not_quoted(world, files, monkeypatch):
    real = runs.propose_plan
    for change in ("UPDATE memories SET correction = 'No.' WHERE tenant_id = %s", "UPDATE dataset_versions v SET status = 'deleted' WHERE v.tenant_id = %s AND v.id = (SELECT min(x.dataset_version_id::text)::uuid FROM memory_sources x WHERE x.tenant_id = v.tenant_id)"):
        await remember(analyzed(world, files)[0])
        begun = starting(world, files, data_contract={})

        async def propose(*args, change=change):
            outcome = await real(*args)
            with tx() as conn:
                conn.execute(change, (world.home.id,))
            return outcome

        monkeypatch.setattr(runs, "propose_plan", propose)
        row = await plan(begun)
        assert row["memories"] == [] and not any("memory" in d["facts"] for d in row["decisions"])
        with tx() as conn:
            conn.execute("DELETE FROM memories WHERE tenant_id = %s", (world.home.id,))


async def test_a_skill_that_may_have_been_sent_is_not_called_unused(monkeypatch):
    from agent_fakes import observe

    from luna_agent.guidance import Guidance, OwnSkill

    monkeypatch.setattr(runs, "connection_row", lambda *_: {"enabled": True, "use_for_planning": True, "provider": "openai", "model": "m"})
    for name, answer in (("submit", "r"), ("outcome", {"status": "failed"}), ("abandon", None)):
        monkeypatch.setattr(runs.conversations, name, lambda *_, answer=answer: answer)
    out, _model = await runs.plan_with_connected_model("t", observe(), frozenset(), Guidance([OwnSkill(Skill(name="ours", description="d", body="b"), 1)]))
    assert out.fallback_reason == "provider_unavailable" and out.guidance["skills"][0]["status"] == "maybe_sent"


async def test_a_revision_is_told_what_plugins_set_in_the_first_plan(world, files, monkeypatch):
    with tx() as conn:
        manifest = {"presets": [{"stage": "explore", "option": "max_charts", "value": 3}, {"stage": "segment", "option": "max_clusters", "value": 3}]}
        conn.execute("INSERT INTO plugins (tenant_id, name, manifest, digest, installed_by) VALUES (%s, 'ours', %s, 'd', %s)", (world.home.id, Jsonb(manifest), world.home.user))
    ref, seen, real = starting(world, files), [], runs.propose_plan

    async def propose(observation, settings, forbidden, guidance):
        seen.append([(n, p.stage, p.option, p.value) for n, p in guidance.presets])
        return await real(observation, settings, forbidden, guidance)

    monkeypatch.setattr(runs, "propose_plan", propose)
    row = await plan(ref)
    kinds = {n["kind"] for n in row["graph"]["nodes"]}
    with tx() as conn:  # switched off since, which changes no run under way
        conn.execute("UPDATE plugins SET enabled = false WHERE tenant_id = %s", (world.home.id,))
    await ActivityEnvironment().run(runs.plan_run, PlanRequest(ref.tenant_id, ref.run_id, "replan"))
    assert seen[1] == [p for p in seen[0] if p[1] in kinds] and ("ours", "explore", "max_charts", 3) in seen[1]


async def test_plans_use_this_organizations_skills_and_presets_only(world, files):
    for org, name, value in ((world.home, "ours", 3), (world.foreign, "theirs", 5)):
        with tx() as conn:
            manifest = {"presets": [{"stage": "explore", "option": "max_charts", "value": value}]}
            conn.execute("INSERT INTO plugins (tenant_id, name, manifest, digest, installed_by) VALUES (%s, %s, %s, 'd', %s)", (org.id, name, Jsonb(manifest), org.user))
            skill = conn.execute("INSERT INTO skills (tenant_id, name, created_by) VALUES (%s, %s, %s) RETURNING id", (org.id, name, org.user)).fetchone()["id"]
            guidance.add_version(conn, org.id, skill, 1, Skill(name=name, description="d", body="b"), org.user)
    row = await plan(starting(world, files))
    assert next(n for n in row["graph"]["nodes"] if n["kind"] == "explore")["params"]["max_charts"] == 3
    assert row["guidance"] == {"skills": [{"name": "ours", "version": 1, "status": "not_used"}],
                               "presets": [{"plugin": "ours", "stage": "explore", "option": "max_charts", "status": "applied"}]}
    with tx() as conn:
        conn.execute("UPDATE plugins SET enabled = false WHERE tenant_id = %s", (world.home.id,))
        conn.execute("UPDATE skills SET enabled = false WHERE tenant_id = %s", (world.home.id,))
    assert (await plan(starting(world, files)))["guidance"] == {}


