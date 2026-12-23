"""Run lifecycle activities: begin, plan, project state changes and settle reviews."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_agent.guidance import Guidance, OwnSkill
from luna_agent.planner import PlannerSettings, propose_plan
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import Graph
from luna_domain.planning import ColumnFact, PlannerObservation, PlanOutcome, alias_map, map_columns
from luna_domain.plugin_format import Preset
from luna_domain.receipts import TERMINAL_RUN, ArtifactKind
from luna_domain.views import ProfileView
from luna_platform import conversations, explorations, telemetry, worklog
from luna_platform import guidance as own
from luna_platform.db import audit, emit, set_run_status, tx
from luna_platform.memory import LIVE
from luna_platform.models import connection_row, model_name
from luna_platform.settings import settings
from luna_platform.storage import storage
from luna_workflows.messages import MarkRequest, PlanRequest, PlanStub, ReviewSettlement, RunRef, StatusRequest

from .boundary import recorded, safe_activity
from .memory import Recalled, recall
from .records import LoadedRun, current_policy, load_run, stub, sync_nodes, validated

log = logging.getLogger("luna.runs")


@activity.defn
@safe_activity
async def begin_run(ref: RunRef) -> PlanStub:
    def work() -> PlanStub:
        with tx() as conn:
            run = load_run(conn, ref.tenant_id, ref.run_id)
            luna = run.row["mode"] == "luna"
            if not luna:
                validated(run.graph, run)
            sync_nodes(conn, ref.tenant_id, ref.run_id, run.graph)
            planned = conn.execute(
                "SELECT 1 FROM plan_revisions WHERE run_id = %s AND source IN ('luna','replan')", (ref.run_id,)
            ).fetchone()
            return stub(run.graph, run, needs_plan=luna and not planned, allow_replan=luna)

    return await asyncio.to_thread(work)


def _profile(conn: Any, ref: PlanRequest) -> ProfileView:
    row = conn.execute(
        "SELECT storage_key FROM artifacts WHERE run_id = %s AND tenant_id = %s AND kind = %s AND deleted_at IS NULL"
        " ORDER BY created_at DESC LIMIT 1", (ref.run_id, ref.tenant_id, ArtifactKind.PROFILE),
    ).fetchone()
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, "The data profile is missing.")
    return ProfileView.model_validate_json(storage().read(row["storage_key"]))


def build_observation(run: LoadedRun, profile: ProfileView, phase: str, aliases: dict[str, str],
                      finished: list[str], facts: dict[str, dict]) -> PlannerObservation:
    """Reduce the profile to opaque aliases and numbers. No names or values pass this point."""
    by_name = {name: alias for alias, name in aliases.items()}
    data, prediction = run.data_contract, run.prediction_contract
    rows = max(profile.row_count, 1)
    columns = [
        ColumnFact(
            alias=by_name[c.name], logical_type=c.logical_type, null_fraction=c.null_count / rows,
            distinct_fraction=min(1.0, c.distinct_count / rows), distinct_count=c.distinct_count,
            ambiguous_date_fraction=c.ambiguous_date_count / rows, invalid_fraction=c.invalid_count / rows,
            date_order_declared=c.name in data.date_order, sensitivity=c.sensitivity,
            is_event_id=c.name == data.event_id_column, is_order=c.name == data.order_column,
            is_target=bool(prediction and c.name == prediction.target_column),
            is_prediction_time=bool(prediction and c.name == prediction.prediction_time_column),
            is_group=bool(prediction and c.name == prediction.group_column),
            declared_feature=bool(prediction and c.name in prediction.feature_columns),
        )
        for c in profile.columns if c.name in by_name
    ]
    return PlannerObservation(
        phase=phase, row_count=profile.row_count, columns=columns, has_prediction_contract=prediction is not None,  # type: ignore[arg-type]
        task=prediction.task if prediction else None, labeled_rows=profile.labeled_rows,
        minority_rows=profile.minority_rows, undeclared_outcome_rows=profile.undeclared_outcome_rows,
        duplicate_event_rows=profile.duplicate_event_rows,
        conflicting_event_rows=profile.conflicting_event_rows, policy=run.policy, budget=run.budget,
        current_graph=map_columns(run.graph, by_name) if phase == "replan" else None,
        finished_nodes=finished, stage_facts=facts,
    )


def _guidance(tenant_id: str, chosen: list[Any] | None, aliases: dict[str, str]) -> Guidance:
    with tx() as conn:
        return Guidance([OwnSkill(skill, number) for number, skill in own.enabled_skills(conn, tenant_id, chosen)], own.enabled_presets(conn, tenant_id),
                        {name: alias for alias, name in aliases.items()})


def _earlier_presets(ref: PlanRequest, graph: Graph) -> Guidance:
    """The options plugins set in this run's first plan, with the values they have in it, so that a revision keeps them."""
    with tx() as conn:
        row = conn.execute("SELECT guidance FROM plan_revisions WHERE run_id = %s AND tenant_id = %s AND source = 'luna'", (ref.run_id, ref.tenant_id)).fetchone()
    params = {n.kind: n.params for n in graph.nodes}
    return Guidance(presets=[(p["plugin"], Preset(stage=p["stage"], option=p["option"], value=params[p["stage"]][p["option"]]))
                             for p in (row["guidance"].get("presets", []) if row else []) if p["status"] in ("applied", "limited") and p["stage"] in params])


CONNECTED_SECONDS = 110  # less than the activity's own limit, so the built-in rules still have time


async def plan_with_connected_model(tenant_id: str, observation: PlannerObservation, forbidden: frozenset[str], guidance: Guidance) -> tuple[PlanOutcome, str] | None:
    """The plan and the model that was asked, when an admin switched this on. None means planning continues as before."""
    def ask() -> tuple[str, str] | None:
        with tx() as conn:
            row = connection_row(conn, tenant_id)
            if row is None or not (row["enabled"] and row["use_for_planning"]):
                return None
            return model_name(row), conversations.submit(conn, tenant_id, "plan", {"observation": observation.model_dump(mode="json"), "forbidden": sorted(forbidden), "guidance": guidance.pack()})

    asked = await asyncio.to_thread(ask)
    if asked is None:
        return None
    model, request_id = asked
    deadline, reason = time.monotonic() + CONNECTED_SECONDS, "provider_timeout"
    while time.monotonic() < deadline:
        done = await asyncio.to_thread(conversations.outcome, request_id, tenant_id)
        if done:
            if done["status"] == "done":
                return PlanOutcome.model_validate(done["result"]), model
            reason = "provider_unavailable"
            break
        await asyncio.sleep(0.5)
    await asyncio.to_thread(conversations.abandon, request_id)
    local = await propose_plan(observation, PlannerSettings(), forbidden, guidance)
    # What the agent service sent before it stopped answering is not known, and the record says so
    skills = [s | {"status": "maybe_sent"} for s in local.guidance.get("skills", [])]
    return local.model_copy(update={"fallback_reason": reason, "guidance": local.guidance | ({"skills": skills} if skills else {})}), model


@activity.defn
@safe_activity
async def plan_run(ref: PlanRequest) -> PlanStub:
    async with recorded(f"plan_{ref.phase}", ref.tenant_id, ref.run_id, ref.run_id):
        return await _plan(ref)


async def _plan(ref: PlanRequest) -> PlanStub:
    source = "luna" if ref.phase == "initial" else "replan"

    def load() -> tuple[LoadedRun, ProfileView | None, list[str], dict]:
        with tx() as conn:
            run = load_run(conn, ref.tenant_id, ref.run_id)
            if conn.execute("SELECT 1 FROM plan_revisions WHERE run_id = %s AND source = %s", (ref.run_id, source)).fetchone():
                return run, None, [], {}  # an earlier attempt already recorded this plan
            nodes = conn.execute("SELECT node_id, state, receipt FROM node_states WHERE run_id = %s", (ref.run_id,)).fetchall()
            finished = sorted(n["node_id"] for n in nodes if n["state"] != "queued")
            facts = {
                n["node_id"]: {k: v for k, v in (n["receipt"].get("metrics") or {}).items() if isinstance(v, int | float)}
                for n in nodes if n["receipt"]
            }
            return run, _profile(conn, ref), finished, facts

    run, profile, finished, facts = await asyncio.to_thread(load)
    if profile is None:
        return stub(run.graph, run)
    aliases = alias_map(run.columns)
    policy = await asyncio.to_thread(current_policy, ref.tenant_id)  # a provider switched off after the run started stays off
    allowed = run.policy.allow_external_provider and policy.allow_external_provider
    run.policy = run.policy.model_copy(update={"allow_external_provider": allowed})
    first = ref.phase == "initial"  # a revision only reacts to this run's own results
    remembered = await recall(run, profile, aliases) if first else Recalled()
    guidance = await asyncio.to_thread(_guidance, ref.tenant_id, run.row["skills"], aliases) if first else await asyncio.to_thread(_earlier_presets, ref, run.graph)
    observation = build_observation(run, profile, ref.phase, aliases, finished, facts).model_copy(update={"memories": remembered.hints})
    forbidden = frozenset({*run.columns, run.dataset["dataset_name"], *remembered.names})
    planned = await plan_with_connected_model(ref.tenant_id, observation, forbidden, guidance)
    if planned:
        outcome, model = planned
    else:
        model = settings().planner_model or ""
        outcome = await propose_plan(observation, PlannerSettings(model=settings().planner_model), forbidden, guidance)
    graph = validated(map_columns(outcome.graph, aliases), run)

    def save() -> PlanStub:
        decisions = [
            d.model_copy(update={"subject": aliases.get(d.subject, d.subject)}).model_dump(mode="json")
            for d in outcome.decisions
        ]
        digest = graph.digest()
        with tx() as conn:
            conn.execute("SELECT 1 FROM runs WHERE id = %s FOR UPDATE", (ref.run_id,))
            worklog.model_calls(conn, ref.tenant_id, "plan", model, outcome.calls, ref.run_id)
            if conn.execute("SELECT 1 FROM plan_revisions WHERE run_id = %s AND source = %s", (ref.run_id, source)).fetchone():
                current = load_run(conn, ref.tenant_id, ref.run_id)
                return stub(current.graph, current)
            unchanged = digest == run.digest
            # A memory deleted or corrected while the plan was made leaves with everything the plan said because of it
            kept = {str(r["id"]) for r in conn.execute(f"SELECT id FROM memories m WHERE tenant_id = %s AND id = ANY(%s::uuid[]) AND correction IS NULL AND {LIVE} FOR SHARE",  # noqa: S608
                                                       (ref.tenant_id, list(remembered.ids.values()))).fetchall()}
            memories = [m for m in remembered.used(outcome.decisions) if m["id"] in kept]
            gone = {r for r, id_ in remembered.ids.items() if id_ not in kept}
            revision = conn.execute(
                """INSERT INTO plan_revisions (tenant_id, source, run_id, number, graph, digest, previous_digest, reason,
                                               planner, fallback_reason, decisions, steps, memories, guidance)
                   SELECT %s, %s, %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                     FROM plan_revisions WHERE run_id = %s RETURNING id, number""",
                (ref.tenant_id, source, ref.run_id, Jsonb(graph.model_dump(mode="json")), digest, run.digest,
                 "Planned from the data profile" if source == "luna" else
                 ("Checked after cleaning; no change needed" if unchanged else "Revised after cleaning"),
                 outcome.planner, outcome.fallback_reason, Jsonb([d for d in decisions if d["facts"].get("memory") not in gone]),
                 Jsonb([s.model_dump(mode="json") for s in outcome.steps]), Jsonb(memories), Jsonb(outcome.guidance), ref.run_id),
            ).fetchone()
            assert revision
            conn.execute("UPDATE runs SET plan_revision_id = %s, revision = revision + 1 WHERE id = %s", (revision["id"], ref.run_id))
            sync_nodes(conn, ref.tenant_id, ref.run_id, graph)
            emit(conn, ref.tenant_id, ref.run_id, "plan.created",
                 {"number": revision["number"], "source": source, "changed": not unchanged})
            audit(conn, ref.tenant_id, None, f"plan.{source}", "run", ref.run_id,
                  {"previous": run.digest, "digest": digest, "planner": outcome.planner, "prompt": outcome.prompt_version, "fallback": outcome.fallback_reason})
        return stub(graph, run)

    return await asyncio.to_thread(save)


@activity.defn
@safe_activity
async def mark_nodes(request: MarkRequest) -> None:
    def work() -> None:
        with tx() as conn:
            for mark in request.marks:
                changed = conn.execute(
                    """UPDATE node_states SET state = %s, reason = coalesce(%s, reason), finished_at = now()
                        WHERE run_id = %s AND tenant_id = %s AND node_id = %s AND state <> %s
                          AND state NOT IN ('completed','failed','skipped','cancelled')""",
                    (mark.state, mark.reason, request.run_id, request.tenant_id, mark.node_id, mark.state),
                ).rowcount
                if changed:
                    emit(conn, request.tenant_id, request.run_id, "node.state",
                         {"node_id": mark.node_id, "state": mark.state, "error_code": mark.error_code})

    await asyncio.to_thread(work)


def _trace_run(conn: Any, request: StatusRequest) -> None:
    """The span the whole trace of this run hangs from, once its length is known."""
    row = conn.execute("SELECT created_at, finished_at FROM runs WHERE id = %s", (request.run_id,)).fetchone()
    started, ended = row["created_at"].timestamp(), row["finished_at"].timestamp()
    failed = request.error_code or "internal" if request.status == "failed" else None
    telemetry.past("run", request.run_id, started, ended, root=True, failed=failed, run_id=request.run_id, outcome=request.status)
    telemetry.measure("luna.run.duration", ended - started, outcome=request.status)


@activity.defn
@safe_activity
async def set_status(request: StatusRequest) -> None:
    def work() -> None:
        with tx() as conn:
            message = None
            if request.status in ("failed", "cancelled"):
                conn.execute(  # a run that has ended has no stage still waiting its turn
                    "UPDATE node_states SET state = 'skipped', reason = coalesce(reason, 'The run ended first.'), finished_at = now()"
                    " WHERE run_id = %s AND tenant_id = %s AND state IN ('queued', 'active', 'waiting')", (request.run_id, request.tenant_id))
            if request.status == "failed":
                first = conn.execute("SELECT reason FROM node_states WHERE run_id = %s AND tenant_id = %s AND state = 'failed' AND reason IS NOT NULL"
                                     " ORDER BY finished_at LIMIT 1", (request.run_id, request.tenant_id)).fetchone()
                message = first["reason"] if first else "The run could not continue. Start it again, or ask an admin to check the service."
            if set_run_status(conn, request.tenant_id, request.run_id, request.status, request.error_code, message):
                audit(conn, request.tenant_id, None, f"run.{request.status}", "run", request.run_id)
                if request.status in explorations.FINISHED:  # dashboards of this dataset move to the new run
                    try:
                        with conn.transaction():
                            dataset = conn.execute("SELECT v.dataset_id FROM runs r JOIN dataset_versions v ON v.id = r.dataset_version_id WHERE r.id = %s", (request.run_id,)).fetchone()
                            explorations.refresh_tiles(conn, request.tenant_id, dataset["dataset_id"])
                    except Exception as exc:  # a dashboard must never keep a run from finishing
                        log.warning("dashboard_refresh_failed", extra={"luna": {"run_id": request.run_id, "exception": type(exc).__name__}})
                if request.status in TERMINAL_RUN:
                    _trace_run(conn, request)

    await asyncio.to_thread(work)


@activity.defn
@safe_activity
async def settle_review(request: ReviewSettlement) -> None:
    states = {"approved": "completed", "rejected": "failed", "expired": "failed", "cancelled": "cancelled"}
    reasons = {
        "approved": "Approved on review.", "rejected": "Rejected on review.",
        "expired": "No one reviewed this in time.", "cancelled": "The run was stopped.",
    }

    def work() -> None:
        with tx() as conn:
            conn.execute(
                "UPDATE reviews SET status = %s, decided_at = coalesce(decided_at, now())"
                " WHERE run_id = %s AND node_id = %s AND tenant_id = %s AND status = 'open'",
                (request.outcome, request.run_id, request.node_id, request.tenant_id),
            )
            changed = conn.execute(
                "UPDATE node_states SET state = %s, reason = %s, finished_at = now()"
                " WHERE run_id = %s AND node_id = %s AND tenant_id = %s AND state = 'waiting'",
                (states[request.outcome], reasons[request.outcome], request.run_id, request.node_id, request.tenant_id),
            ).rowcount
            if changed:
                emit(conn, request.tenant_id, request.run_id, "node.state",
                     {"node_id": request.node_id, "state": states[request.outcome], "review": request.outcome})
                audit(conn, request.tenant_id, None, f"review.{request.outcome}", "run", request.run_id, {"node_id": request.node_id})

    await asyncio.to_thread(work)

