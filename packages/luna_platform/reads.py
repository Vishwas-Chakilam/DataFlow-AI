"""Tenant-scoped reads of runs, workflows and result views. A foreign ID is simply not found."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from luna_domain.compare import Evidence, compare
from luna_domain.contracts import DataContract, PredictionContract, Strict
from luna_domain.graph import Graph
from luna_domain.views import (
    CleaningView,
    ComparisonView,
    ForecastPoint,
    InsightsView,
    MissingnessView,
    ModelView,
    ProfileView,
    RunLabel,
    SummaryView,
)

from . import explorations
from .db import Row, audit, tx
from .identity import EDIT, Principal, require
from .runs import one
from .storage import storage

RUN_LIST = """SELECT r.*, d.name AS dataset_name, v.number AS dataset_version, u.display_name AS created_by,
                     r.prediction_contract IS NOT NULL AS has_prediction_contract, r.prediction_contract->>'title' AS title
                FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id
                JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id JOIN users u ON u.id = r.created_by"""


def run_view(conn: Any, principal: Principal, run_id: UUID | str) -> Row:
    tenant = principal.tenant_id
    run = one(conn.execute(RUN_LIST + " WHERE r.id = %s AND r.tenant_id = %s", (run_id, tenant)).fetchone(), "run")
    plans = conn.execute(
        "SELECT * FROM plan_revisions WHERE tenant_id = %s AND (run_id = %s OR id = %s) ORDER BY created_at", (tenant, run_id, run["plan_revision_id"])
    ).fetchall()
    order = {n["id"]: i for i, n in enumerate(next(p for p in plans if p["id"] == run["plan_revision_id"])["graph"]["nodes"])}
    nodes = conn.execute("SELECT * FROM node_states WHERE run_id = %s AND tenant_id = %s", (run_id, tenant)).fetchall()
    return run | {
        "plan": next(p for p in plans if p["id"] == run["plan_revision_id"]), "plan_history": plans,
        "nodes": sorted(nodes, key=lambda n: order.get(n["node_id"], 999)),
        "reviews": conn.execute("SELECT * FROM reviews WHERE run_id = %s AND tenant_id = %s ORDER BY created_at", (run_id, tenant)).fetchall(),
        "commands": conn.execute("SELECT * FROM run_commands WHERE run_id = %s AND tenant_id = %s ORDER BY created_at", (run_id, tenant)).fetchall(),
        "server_time": conn.execute("SELECT now() AS now").fetchone()["now"],
    }


def template_view(conn: Any, tenant_id: str, template_id: UUID | str) -> Row:
    row = one(conn.execute("SELECT * FROM workflow_templates WHERE id = %s AND tenant_id = %s", (template_id, tenant_id)).fetchone(), "workflow")
    revisions = conn.execute(
        "SELECT id, number, digest, created_at FROM plan_revisions WHERE template_id = %s AND tenant_id = %s ORDER BY number DESC", (template_id, tenant_id)
    ).fetchall()
    return row | {"revisions": revisions}


def create_draft(conn: Any, principal: Principal, name: str, graph: Graph) -> Row:
    """A new workflow draft. It may be invalid; publishing it may not."""
    require(principal, *EDIT)
    row = conn.execute("INSERT INTO workflow_templates (tenant_id, name, draft_graph, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
                       (principal.tenant_id, name.strip() or "Untitled", Jsonb(graph.model_dump(mode="json")), principal.user_id)).fetchone()
    audit(conn, principal.tenant_id, principal.user_id, "template.create", "template", row["id"])
    return template_view(conn, principal.tenant_id, row["id"])


# --- result views -----------------------------------------------------------------------------

def read_view[View: Strict](principal: Principal, run_id: UUID | str, kind: str, model: type[View], name: str | None = None) -> View | None:
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
        row = conn.execute(
            "SELECT storage_key FROM artifacts WHERE run_id = %s AND tenant_id = %s AND kind = %s AND deleted_at IS NULL"
            " AND (%s::text IS NULL OR name = %s) ORDER BY created_at DESC LIMIT 1", (run_id, principal.tenant_id, kind, name, name),
        ).fetchone()
    return model.model_validate_json(storage().read(row["storage_key"])) if row else None


def read_insights(principal: Principal, run_id: UUID | str) -> InsightsView | None:
    """The findings of a run. A correction of what a column means replaces the ones the run made."""
    with tx() as conn:
        corrected = explorations.latest_findings(conn, principal.tenant_id, run_id)
    return InsightsView.model_validate(corrected) if corrected else read_view(principal, run_id, "insights", InsightsView)


def read_cleaning(principal: Principal, run_id: UUID | str) -> list[CleaningView]:
    """Row examples are removed for anyone without row-level access; counts stay."""
    views = [read_view(principal, run_id, "cleaning", CleaningView, f"cleaning_{stage}.json") for stage in ("standardize", "deduplicate")]
    return [v if principal.can_access_raw else v.model_copy(update={"examples": []}) for v in views if v]


def explain_model(principal: Principal, run_id: UUID | str, recipe: str | None = None) -> ModelView | None:
    """How each model did, in plain words, or None until training has finished. `recipe` narrows it to one model.

    Past totals that rest on very few records are included only for people with row-level access."""
    view = read_view(principal, run_id, "model_report", ModelView)
    if view is None:
        return None
    if principal.can_access_raw and not view.history:
        with tx() as conn:
            row = conn.execute("SELECT storage_key FROM artifacts WHERE run_id = %s AND tenant_id = %s AND kind = 'history' AND deleted_at IS NULL"
                               " ORDER BY created_at DESC LIMIT 1", (run_id, principal.tenant_id)).fetchone()
        if row:
            view.history = TypeAdapter(list[ForecastPoint]).validate_json(storage().read(row["storage_key"]))
    if recipe is not None:
        view.models = [m for m in view.models if m.recipe == recipe]
    return view


def _evidence(principal: Principal, run_id: UUID | str) -> Evidence:
    with tx() as conn:
        run = one(conn.execute(RUN_LIST + " WHERE r.id = %s AND r.tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
    label = RunLabel(run_id=run["id"], **{k: run[k] for k in RunLabel.model_fields if k != "run_id"})
    return Evidence(
        label, DataContract.model_validate(run["data_contract"]),
        PredictionContract.model_validate(run["prediction_contract"]) if run["prediction_contract"] else None,
        profile=read_view(principal, run_id, "profile", ProfileView), summary=read_view(principal, run_id, "summary", SummaryView),
        missingness=read_view(principal, run_id, "missingness", MissingnessView),
        model=read_view(principal, run_id, "model_report", ModelView), cleaning=read_cleaning(principal, run_id),
    )


def read_comparison(principal: Principal, run_id: UUID | str, baseline: UUID | str | None = None) -> ComparisonView | None:
    """What changed since an earlier run: columns, row counts, control totals, gaps and model result."""
    with tx() as conn:
        run = one(conn.execute("SELECT baseline_run_id FROM runs WHERE id = %s AND tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
    earlier = baseline or run["baseline_run_id"]
    return compare(_evidence(principal, earlier), _evidence(principal, run_id)) if earlier else None
