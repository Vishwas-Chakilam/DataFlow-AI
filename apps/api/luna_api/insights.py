"""Questions about a run's data, what its columns mean, and dashboards."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from psycopg.types.json import Jsonb

from luna_domain.asked import digest as asked
from luna_domain.contracts import ColumnMeaning
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.questions import Question
from luna_platform import explorations
from luna_platform.db import Row, audit, tx

from . import schemas as s
from .auth import EDIT, Current, Principal, require
from .queries import one

router = APIRouter(prefix="/api/v1", tags=["insights"])
MAX_DASHBOARDS, MAX_TILES = 100, 24


# --- questions --------------------------------------------------------------------------------

def _exploration(row: Row) -> s.ExplorationView:
    return s.ExplorationView(**row, chart=row["result"] if row["kind"] == "question" else None)


def _run(conn: Any, principal: Principal, run_id: uuid.UUID) -> Row:
    return one(conn.execute("SELECT r.id, r.project_id, v.dataset_id, v.inspection FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id"
                            " WHERE r.id = %s AND r.tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")


@router.post("/runs/{run_id}/explorations", status_code=202)
def ask(run_id: uuid.UUID, body: s.ExplorationCreate, principal: Current) -> s.ExplorationView:
    """Ask one question about a finished run, or have its findings worked out again. Read the answer from the returned ID."""
    require(principal, *EDIT)
    with tx() as conn:
        _run(conn, principal, run_id)
        return _exploration(explorations.request(conn, principal.tenant_id, run_id, body.question, principal.user_id))


@router.get("/explorations/{exploration_id}")
def get_exploration(exploration_id: uuid.UUID, principal: Current) -> s.ExplorationView:
    with tx() as conn:
        return _exploration(one(conn.execute("SELECT * FROM explorations WHERE id = %s AND tenant_id = %s", (exploration_id, principal.tenant_id)).fetchone(), "question"))


@router.put("/runs/{run_id}/meanings", status_code=202)
def correct_meanings(run_id: uuid.UUID, body: s.MeaningsUpdate, principal: Current) -> s.ExplorationView:
    """Say what a row or a column means. It is kept for the dataset, used by its later runs, and this
    run's findings are worked out again. It never changes what is private."""
    require(principal, *EDIT)
    tenant = principal.tenant_id
    with tx() as conn:
        run = _run(conn, principal, run_id)
        conn.execute("SELECT 1 FROM datasets WHERE id = %s AND tenant_id = %s FOR UPDATE", (run["dataset_id"], tenant))
        unknown = [c for c in body.columns if c not in (run["inspection"] or {}).get("columns", [])]
        if unknown:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "Some chosen columns are not in this dataset.")
        said = {"row_meaning": None, "meanings": {}, "units": {}} | explorations.meanings_of(conn, tenant, run["dataset_id"])
        if "row_meaning" in body.model_fields_set:
            said["row_meaning"] = (body.row_meaning or "").strip() or None
        for column, new in body.columns.items():
            said["meanings"].pop(column, None)
            said["units"].pop(column, None)
            if new and (new.label or new.use):
                said["meanings"][column] = ColumnMeaning(label=new.label, use=new.use).model_dump(mode="json")
            if new and new.unit:
                said["units"][column] = new.unit
        conn.execute("INSERT INTO dataset_meanings (tenant_id, dataset_id, meanings, updated_by) VALUES (%s, %s, %s, %s)"
                     " ON CONFLICT (tenant_id, dataset_id) DO UPDATE SET meanings = excluded.meanings, updated_by = excluded.updated_by, updated_at = now()",
                     (tenant, run["dataset_id"], Jsonb(said), principal.user_id))
        audit(conn, tenant, principal.user_id, "dataset.meaning", "dataset", run["dataset_id"], {"columns": len(body.columns), "row": "row_meaning" in body.model_fields_set})
        row = explorations.request(conn, tenant, run_id, None, principal.user_id)
        explorations.refresh_tiles(conn, tenant, run["dataset_id"])
        return _exploration(row)


# --- dashboards -------------------------------------------------------------------------------

# For each tile: the newest answer that exists, and how the question stands on the newest finished run.
TILES = """
SELECT t.*, d.name AS dataset_name, shown.result AS chart, shown.run_id, shown.number AS dataset_version, shown.received_at,
       newest.id AS newest_run, latest.status AS latest_status, latest.error_message AS problem
  FROM dashboard_tiles t JOIN datasets d ON d.tenant_id = t.tenant_id AND d.id = t.dataset_id
  LEFT JOIN LATERAL (
    SELECT e.result, e.run_id, v.number, v.created_at AS received_at FROM explorations e
      JOIN runs r ON r.id = e.run_id JOIN dataset_versions v ON v.id = r.dataset_version_id
     WHERE e.tenant_id = t.tenant_id AND v.dataset_id = t.dataset_id AND v.status = 'ready' AND e.question_digest = t.question_digest AND e.status = 'done'
     ORDER BY v.number DESC, r.created_at DESC, e.requested_at DESC LIMIT 1) shown ON true
  LEFT JOIN LATERAL (
    SELECT r.id FROM runs r JOIN dataset_versions v ON v.id = r.dataset_version_id
     WHERE r.tenant_id = t.tenant_id AND v.dataset_id = t.dataset_id AND v.status = 'ready' AND r.status IN ('completed','completed_partial')
     ORDER BY v.number DESC, r.created_at DESC LIMIT 1) newest ON true
  LEFT JOIN LATERAL (
    SELECT e.status, e.error_message FROM explorations e WHERE e.run_id = newest.id AND e.question_digest = t.question_digest
     ORDER BY e.requested_at DESC LIMIT 1) latest ON true
 WHERE t.dashboard_id = %s AND t.tenant_id = %s ORDER BY t.position, t.added_at"""


def _tile(row: Row) -> s.TileView:
    latest = row["latest_status"]
    status = "updating" if latest in ("queued", "running") else "ready" if latest == "done" else "failed"
    problem = None if status != "failed" else row["problem"] or "There is no finished run with this data."
    return s.TileView(**{**row, "problem": problem}, status=status)


def _dashboard(conn: Any, principal: Principal, dashboard_id: uuid.UUID) -> s.DashboardView:
    row = one(conn.execute("SELECT b.*, p.name AS project_name FROM dashboards b JOIN projects p ON p.tenant_id = b.tenant_id AND p.id = b.project_id"
                           " WHERE b.id = %s AND b.tenant_id = %s", (dashboard_id, principal.tenant_id)).fetchone(), "dashboard")
    return s.DashboardView(**row, tiles=[_tile(t) for t in conn.execute(TILES, (dashboard_id, principal.tenant_id)).fetchall()])


def _locked(conn: Any, principal: Principal, dashboard_id: uuid.UUID) -> Row:
    return one(conn.execute("SELECT * FROM dashboards WHERE id = %s AND tenant_id = %s FOR UPDATE", (dashboard_id, principal.tenant_id)).fetchone(), "dashboard")


@router.get("/dashboards")
def list_dashboards(principal: Current, project_id: uuid.UUID | None = None) -> list[s.DashboardItem]:
    with tx() as conn:
        return [s.DashboardItem(**r) for r in conn.execute(
            """SELECT b.*, p.name AS project_name, (SELECT count(*) FROM dashboard_tiles t WHERE t.dashboard_id = b.id) AS tile_count
                 FROM dashboards b JOIN projects p ON p.tenant_id = b.tenant_id AND p.id = b.project_id
                WHERE b.tenant_id = %(t)s AND (%(p)s::uuid IS NULL OR b.project_id = %(p)s) ORDER BY b.updated_at DESC LIMIT 200""",
            {"t": principal.tenant_id, "p": project_id}).fetchall()]


@router.post("/dashboards", status_code=201)
def create_dashboard(body: s.DashboardCreate, principal: Current) -> s.DashboardView:
    require(principal, *EDIT)
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s FOR UPDATE", (body.project_id, principal.tenant_id)).fetchone(), "project")
        if conn.execute("SELECT count(*) AS n FROM dashboards WHERE project_id = %s", (body.project_id,)).fetchone()["n"] >= MAX_DASHBOARDS:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"A project can have {MAX_DASHBOARDS} dashboards. Delete one you no longer need.")
        row = conn.execute("INSERT INTO dashboards (tenant_id, project_id, name, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
                           (principal.tenant_id, body.project_id, body.name.strip() or "Untitled", principal.user_id)).fetchone()
        audit(conn, principal.tenant_id, principal.user_id, "dashboard.create", "dashboard", row["id"])
        return _dashboard(conn, principal, row["id"])


@router.get("/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: uuid.UUID, principal: Current) -> s.DashboardView:
    with tx() as conn:
        return _dashboard(conn, principal, dashboard_id)


@router.put("/dashboards/{dashboard_id}")
def edit_dashboard(dashboard_id: uuid.UUID, body: s.DashboardEdit, principal: Current) -> s.DashboardView:
    """Save the name, order, width and headings. A tile that is left out is removed."""
    require(principal, *EDIT)
    with tx() as conn:
        row = _locked(conn, principal, dashboard_id)
        if row["revision"] != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "Someone else changed this dashboard first. Reload to see their version.", details={"revision": row["revision"]})
        existing = {t["id"] for t in conn.execute("SELECT id FROM dashboard_tiles WHERE dashboard_id = %s", (dashboard_id,)).fetchall()}
        wanted = [t.id for t in body.tiles]
        if len(set(wanted)) != len(wanted) or not set(wanted) <= existing:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "Some charts are not on this dashboard. Reload the page.")
        conn.execute("DELETE FROM dashboard_tiles WHERE dashboard_id = %s AND NOT (id = ANY(%s))", (dashboard_id, wanted))
        for position, tile in enumerate(body.tiles):
            conn.execute("UPDATE dashboard_tiles SET position = %s, width = %s, heading = %s WHERE id = %s",
                         (position, tile.width, (tile.heading or "").strip() or None, tile.id))
        conn.execute("UPDATE dashboards SET name = %s, revision = revision + 1, updated_at = now() WHERE id = %s", (body.name.strip() or "Untitled", dashboard_id))
        audit(conn, principal.tenant_id, principal.user_id, "dashboard.edit", "dashboard", dashboard_id, {"tiles": len(wanted), "removed": len(existing) - len(wanted)})
        return _dashboard(conn, principal, dashboard_id)


@router.delete("/dashboards/{dashboard_id}", status_code=204)
def delete_dashboard(dashboard_id: uuid.UUID, principal: Current) -> None:
    require(principal, *EDIT)
    with tx() as conn:
        one(conn.execute("DELETE FROM dashboards WHERE id = %s AND tenant_id = %s RETURNING id", (dashboard_id, principal.tenant_id)).fetchone(), "dashboard")
        audit(conn, principal.tenant_id, principal.user_id, "dashboard.delete", "dashboard", dashboard_id)


@router.post("/dashboards/{dashboard_id}/tiles", status_code=201)
def add_tile(dashboard_id: uuid.UUID, body: s.TileCreate, principal: Current) -> s.DashboardView:
    """Keep a chart's question here. From now on it is answered again whenever a new run of the same dataset finishes."""
    require(principal, *EDIT)
    tenant = principal.tenant_id
    with tx() as conn:
        dashboard = _locked(conn, principal, dashboard_id)
        run = _run(conn, principal, body.run_id)
        if run["project_id"] != dashboard["project_id"]:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "This chart belongs to another project. Choose a dashboard of the same project.")
        explorations.request(conn, tenant, body.run_id, body.question, principal.user_id)  # refuses a run whose data is gone
        if conn.execute("SELECT count(*) AS n FROM dashboard_tiles WHERE dashboard_id = %s", (dashboard_id,)).fetchone()["n"] >= MAX_TILES:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"A dashboard can hold {MAX_TILES} charts. Remove one, or start another dashboard.")
        added = conn.execute(
            """INSERT INTO dashboard_tiles (tenant_id, dashboard_id, dataset_id, position, width, heading, question, question_digest, added_by)
               SELECT %s, %s, %s, coalesce(max(position), -1) + 1, %s, %s, %s, %s, %s FROM dashboard_tiles WHERE dashboard_id = %s
               ON CONFLICT (dashboard_id, dataset_id, question_digest) DO NOTHING""",
            (tenant, dashboard_id, run["dataset_id"], body.width, (body.heading or "").strip() or None, Jsonb(body.question.model_dump(mode="json")), asked(body.question),
             principal.user_id, dashboard_id)).rowcount
        if not added:
            raise LunaError(ErrorCode.CONFLICT, "This chart is already on that dashboard.")
        newest = explorations.newest_run(conn, tenant, run["dataset_id"])
        if newest and newest["id"] != body.run_id:
            explorations.request(conn, tenant, newest["id"], body.question, principal.user_id)
        conn.execute("UPDATE dashboards SET revision = revision + 1, updated_at = now() WHERE id = %s", (dashboard_id,))
        audit(conn, tenant, principal.user_id, "dashboard.add_chart", "dashboard", dashboard_id, {"run_id": str(body.run_id)})
        return _dashboard(conn, principal, dashboard_id)


@router.post("/dashboards/{dashboard_id}/refresh", status_code=202)
def refresh_dashboard(dashboard_id: uuid.UUID, principal: Current) -> s.DashboardView:
    """Ask again for charts that failed or are missing on the newest run."""
    require(principal, *EDIT)
    with tx() as conn:
        _locked(conn, principal, dashboard_id)
        for tile in conn.execute("SELECT dataset_id, question FROM dashboard_tiles WHERE dashboard_id = %s", (dashboard_id,)).fetchall():
            newest = explorations.newest_run(conn, principal.tenant_id, tile["dataset_id"])
            if newest:
                explorations.request(conn, principal.tenant_id, newest["id"], Question.model_validate(tile["question"]), None)
        return _dashboard(conn, principal, dashboard_id)
