"""Save what a finished run taught, and find what earlier runs taught. Both are best effort.

Vectors are made by the memory service. While it is away, runs still remember, and files with exactly the same layout
are still recognized.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from temporalio import activity

from luna_domain import memory as rules
from luna_domain.compare import Evidence, compare
from luna_domain.contracts import DataContract, PredictionContract
from luna_domain.planning import MemoryHint
from luna_domain.receipts import ArtifactKind, Decision, Receipt
from luna_domain.views import CleaningView, MissingnessView, ModelView, ProfileView, RunLabel, SummaryView
from luna_platform import memory as store
from luna_platform.db import audit, tx
from luna_platform.storage import storage
from luna_workflows.messages import RunRef

from .boundary import safe_activity
from .records import LoadedRun

log = logging.getLogger("luna.memory")
RECALL_SECONDS = 15  # planning goes on without memories after this


# --- saving -------------------------------------------------------------------------------------

def _read(conn: Any, tenant_id: str, run_id: str, kind: ArtifactKind, view: Any) -> list[Any]:
    rows = conn.execute("SELECT storage_key FROM artifacts WHERE run_id = %s AND tenant_id = %s AND kind = %s AND deleted_at IS NULL"
                        " ORDER BY created_at DESC", (run_id, tenant_id, kind)).fetchall()
    return [view.model_validate_json(storage().read(r["storage_key"])) for r in rows]


def _evidence(conn: Any, tenant_id: str, run_id: str) -> tuple[Evidence, str] | None:
    row = conn.execute("SELECT r.*, v.number, v.status AS data_status, d.name FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id"
                       " JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id WHERE r.id = %s AND r.tenant_id = %s", (run_id, tenant_id)).fetchone()
    if row is None or row["data_status"] != "ready" or row["purged_at"]:
        return None

    def newest(kind: ArtifactKind, view: Any) -> Any:
        return next(iter(_read(conn, tenant_id, run_id, kind, view)), None)

    contract = row["prediction_contract"]
    label = RunLabel(run_id=row["id"], dataset_version_id=row["dataset_version_id"], dataset_name=row["name"], dataset_version=row["number"], finished_at=row["finished_at"])
    return Evidence(
        label, DataContract.model_validate(row["data_contract"]), PredictionContract.model_validate(contract) if contract else None,
        profile=newest(ArtifactKind.PROFILE, ProfileView), summary=newest(ArtifactKind.SUMMARY, SummaryView),
        missingness=newest(ArtifactKind.MISSINGNESS, MissingnessView), model=newest(ArtifactKind.MODEL_REPORT, ModelView),
        cleaning=_read(conn, tenant_id, run_id, ArtifactKind.CLEANING, CleaningView),
    ), str(row["dataset_version_id"])


@dataclass
class Lesson:
    project_id: str
    dataset: str
    compared_with: str | None
    seen: Any
    fingerprint: str
    layout: str
    facts: list[Any]


def _learn(ref: RunRef) -> Lesson | None:
    with tx() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = %s AND tenant_id = %s", (ref.run_id, ref.tenant_id)).fetchone()
        if run is None or run["status"] not in ("completed", "completed_partial") or not store.enabled(conn, ref.tenant_id):
            return None
        found = _evidence(conn, ref.tenant_id, ref.run_id)
        if found is None or found[0].profile is None:
            return None
        evidence, dataset = found
        earlier = _evidence(conn, ref.tenant_id, str(run["baseline_run_id"])) if run["baseline_run_id"] else None
        comparison = compare(earlier[0], evidence) if earlier else None
        nodes = conn.execute("SELECT node_id, kind, state, receipt FROM node_states WHERE run_id = %s AND tenant_id = %s AND receipt IS NOT NULL ORDER BY started_at, node_id",
                             (ref.run_id, ref.tenant_id)).fetchall()  # a stage rejected on review has failed, and its findings still count
        plans = conn.execute("SELECT decisions FROM plan_revisions WHERE run_id = %s AND tenant_id = %s ORDER BY number", (ref.run_id, ref.tenant_id)).fetchall()
        reviews = conn.execute("SELECT n.kind, r.status FROM reviews r JOIN node_states n ON n.run_id = r.run_id AND n.node_id = r.node_id"
                               " WHERE r.run_id = %s AND r.tenant_id = %s AND r.decided_by IS NOT NULL", (ref.run_id, ref.tenant_id)).fetchall()
    facts = rules.select(rules.RunFacts(
        profile=evidence.profile, data_contract=evidence.data_contract, prediction_contract=evidence.prediction_contract,
        receipts=[Receipt.model_validate(n["receipt"]) for n in nodes], stages=[n["kind"] for n in nodes if n["state"] == "completed"],
        plan_decisions=[Decision.model_validate(d) for p in plans for d in p["decisions"]], model=evidence.model, comparison=comparison,
        reviews=[(r["kind"], r["status"]) for r in reviews]))
    return Lesson(str(run["project_id"]), dataset, earlier[1] if earlier else None, run["finished_at"], evidence.profile.schema_fingerprint,
                  rules.profile_layout(evidence.profile), facts)


@activity.defn
@safe_activity
async def remember_run(ref: RunRef) -> None:
    """Runs after the result is final. The workflow ignores a failure, and a second attempt adds nothing."""
    lesson = await asyncio.to_thread(_learn, ref)
    if lesson is None:
        return

    def save() -> None:
        with tx() as conn:
            counts = store.save_run(
                conn, ref.tenant_id, lesson.project_id, ref.run_id, lesson.dataset, lesson.facts, compared_with=lesson.compared_with,
                fingerprint=lesson.fingerprint, layout=lesson.layout, seen=lesson.seen)
            if any(counts.values()):
                audit(conn, ref.tenant_id, None, "memory.saved", "run", ref.run_id, counts)

    await asyncio.to_thread(save)


# --- recalling ----------------------------------------------------------------------------------

@dataclass
class Recalled:
    hints: list[MemoryHint] = field(default_factory=list)
    ids: dict[str, str] = field(default_factory=dict)  # m1 -> memory ID
    names: frozenset[str] = frozenset()  # column names these memories hold; none may leave with a hosted request

    def used(self, decisions: list[Decision]) -> list[dict[str, Any]]:
        cited = {d.facts.get("memory") for d in decisions}
        return [{"ref": ref, "id": id_, "used": ref in cited} for ref, id_ in self.ids.items()]


def _similar(tenant: str, layout: str, rows: list[dict[str, Any]]) -> dict[str, float]:
    """How close each memory's file layout is to this one. A layout is kept once, with the memory of the file itself."""
    answer = store.ask(tenant, layout)
    with tx() as conn:
        near = store.scores(conn, tenant, answer, ["schema"])
    best: dict[str, float] = {}
    for row in rows:
        if row["id"] in near:
            best[row["fingerprint"]] = max(near[row["id"]], best.get(row["fingerprint"], -1))
    return {r["id"]: best[r["fingerprint"]] for r in rows if r["fingerprint"] in best}


def _recall(run: LoadedRun, profile: ProfileView, aliases: dict[str, str]) -> Recalled:
    tenant, project = str(run.row["tenant_id"]), str(run.row["project_id"])
    with tx() as conn:
        rows = store.candidates(conn, tenant) if store.enabled(conn, tenant) else []
    layout, target = rules.profile_layout(profile), run.prediction_contract.target_column if run.prediction_contract else None
    others = any(r["fingerprint"] != profile.schema_fingerprint for r in rows)
    similar = _similar(tenant, layout, rows) if others and layout else {}
    stored = [rules.Stored(r["id"], r["project_id"], r["last_seen"], r["runs"], r["fingerprint"], rules.FACT.validate_python(r["fact"])) for r in rows]
    result, names = Recalled(), set()
    for memory in rules.rank(stored, similar, profile.schema_fingerprint, project):
        shown = rules.hint(f"m{len(result.hints) + 1}", memory, {name: alias for alias, name in aliases.items()},
                           same_columns=memory.fingerprint == profile.schema_fingerprint, target=target)
        if shown:
            result.hints.append(shown)
            result.ids[shown.id] = memory.id
            names |= rules.named_columns(memory.fact)
    result.names = frozenset(names)
    return result


async def recall(run: LoadedRun, profile: ProfileView, aliases: dict[str, str]) -> Recalled:
    """Never fails and never holds planning up for long."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_recall, run, profile, aliases), RECALL_SECONDS)
    except Exception as exc:
        log.warning("recall_failed", extra={"luna": {"exception": type(exc).__name__}})
        return Recalled()
