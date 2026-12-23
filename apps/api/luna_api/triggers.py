"""Runs that start by themselves: on a schedule, when data arrives, or when another system calls."""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from luna_domain.contracts import Budget, DataContract, Limits, Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import CompileContext, Graph, compile_graph
from luna_domain.schedule import Schedule
from luna_platform import triggers as core
from luna_platform.db import Row, audit, tx
from luna_platform.runs import raise_invalid, tenant_policy

from .auth import BUILD, EDIT, Current, Principal, digest, require
from .queries import one

router = APIRouter(prefix="/api/v1")
MOST = 50
CALLS_PER_MINUTE = 10


class TriggerCreate(Strict):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["schedule", "arrival", "api"]
    source_id: UUID | None = Field(None, description="Import from here first. Give this or dataset_id.")
    dataset_id: UUID | None = Field(None, description="Use the newest version of this dataset")
    setup_run_id: UUID | None = Field(None, description="Repeat the setup of this run. Give this, plan_revision_id, or neither to only import.")
    plan_revision_id: UUID | None = Field(None, description="Use this published workflow revision")
    schedule: Schedule | None = Field(None, description="Needed for kind schedule")
    check_minutes: Literal[15, 30, 60] | None = Field(None, description="Needed for kind arrival with a source: how often to look for new data")


class TriggerEdit(Strict):
    expected_revision: int
    name: str = Field(min_length=1, max_length=120)
    schedule: Schedule | None = None
    check_minutes: Literal[15, 30, 60] | None = None


class FiringView(BaseModel):
    id: UUID
    seq: int
    cause: Literal["schedule", "arrival", "api", "manual"]
    status: Literal["queued", "running", "succeeded", "failed", "stopped", "skipped", "no_new_data"]
    reason_code: str | None
    reason: str | None
    repeats: int = Field(description="How many checks in a row this entry stands for")
    run_id: UUID | None
    dataset_version_id: UUID | None
    created_at: datetime
    finished_at: datetime | None


class TriggerView(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    kind: Literal["schedule", "arrival", "api"]
    status: Literal["active", "paused"]
    pause_reason: str | None
    revision: int
    failures: int = Field(description="Failed runs in a row; it pauses at 3")
    owner: str = Field(description="Runs start with this person's permissions")
    source_id: UUID | None
    dataset_id: UUID | None
    data_name: str | None
    setup_run_id: UUID | None
    plan_revision_id: UUID | None
    workflow_name: str | None
    workflow_revision: int | None
    schedule: Schedule | None
    next_run_at: datetime | None
    has_token: bool
    created_at: datetime
    last_firing: FiringView | None


class TriggerCreated(BaseModel):
    trigger: TriggerView
    token: str | None = Field(description="Only for kind api, and only in this response")


class TriggerToken(BaseModel):
    token: str = Field(description="Shown once. It replaces any earlier token.")


class CallAccepted(BaseModel):
    firing_id: UUID
    status: str
    run_id: UUID | None


TRIGGERS = """SELECT t.*, u.display_name AS owner, coalesce(s.name, d.name) AS data_name, w.name AS workflow_name, p.number AS workflow_revision,
                     t.token_hash IS NOT NULL AS has_token,
                     (SELECT to_jsonb(f) FROM trigger_firings f WHERE f.trigger_id = t.id ORDER BY f.seq DESC LIMIT 1) AS last_firing
                FROM triggers t JOIN users u ON u.id = t.owner_id LEFT JOIN import_sources s ON s.id = t.source_id LEFT JOIN datasets d ON d.id = t.dataset_id
                LEFT JOIN plan_revisions p ON p.id = t.plan_revision_id LEFT JOIN workflow_templates w ON w.id = p.template_id WHERE t.tenant_id = %s"""


def _shown(row: Row) -> TriggerView:
    upcoming = None
    if row["schedule"] and row["status"] == "active":
        upcoming = next(Schedule.model_validate(row["schedule"]).after(datetime.now(UTC)), None)
    return TriggerView(**row, next_run_at=upcoming)


def _view(conn: Any, principal: Principal, trigger_id: UUID) -> TriggerView:
    return _shown(one(conn.execute(TRIGGERS + " AND t.id = %s", (principal.tenant_id, trigger_id)).fetchone(), "automatic run"))


def _locked(conn: Any, principal: Principal, trigger_id: UUID) -> Row:
    return one(core.lock(conn, principal.tenant_id, trigger_id), "automatic run")


def _check_setup(conn: Any, tenant: str, project_id: UUID, body: TriggerCreate) -> None:
    if (body.source_id is None) == (body.dataset_id is None):
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Choose the data to use: an import or a dataset.")
    if (body.setup_run_id and body.plan_revision_id) or not (body.setup_run_id or body.plan_revision_id or body.source_id):
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Choose an earlier run to repeat, or a published workflow. Only an import can repeat without an analysis.")
    if body.source_id:
        one(conn.execute("SELECT 1 FROM import_sources WHERE id = %s AND tenant_id = %s AND project_id = %s", (body.source_id, tenant, project_id)).fetchone(), "import")
    else:
        one(conn.execute("SELECT 1 FROM datasets WHERE id = %s AND tenant_id = %s AND project_id = %s", (body.dataset_id, tenant, project_id)).fetchone(), "dataset")
    if body.setup_run_id:
        one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s AND project_id = %s AND purged_at IS NULL", (body.setup_run_id, tenant, project_id)).fetchone(), "run")
    elif body.plan_revision_id:
        plan = one(conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s AND source = 'template'", (body.plan_revision_id, tenant)).fetchone(), "workflow revision")
        # A published workflow may still need an objective, which only an earlier run can supply.
        result = compile_graph(Graph.model_validate(plan["graph"]), CompileContext(policy=tenant_policy(conn, tenant), limits=Limits(), budget=Budget(), data_contract=DataContract()))
        if not result.ok:
            raise_invalid(result)


def _schedule_of(body: TriggerCreate | TriggerEdit, kind: str, from_source: bool) -> Schedule | None:
    checks = kind == "arrival" and from_source
    if (body.schedule is not None) != (kind == "schedule") or (body.check_minutes is not None) != checks:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Say when it should run: a schedule, or how often to look for new data.")
    if checks:
        return Schedule(every="cron", cron=f"{'0' if body.check_minutes == 60 else f'*/{body.check_minutes}'} * * * *")
    return body.schedule


def _new_token(conn: Any, trigger_id: UUID) -> str:
    token = "dfa_" + secrets.token_urlsafe(32)
    conn.execute("UPDATE triggers SET token_hash = %s WHERE id = %s", (digest(token), trigger_id))
    return token


@router.get("/projects/{project_id}/triggers")
def list_triggers(project_id: UUID, principal: Current) -> list[TriggerView]:
    with tx() as conn:
        return [_shown(r) for r in conn.execute(TRIGGERS + " AND t.project_id = %s ORDER BY t.created_at DESC LIMIT %s", (principal.tenant_id, project_id, MOST)).fetchall()]


@router.post("/projects/{project_id}/triggers", status_code=201)
def create_trigger(project_id: UUID, body: TriggerCreate, principal: Current) -> TriggerCreated:
    require(principal, *(BUILD if body.kind == "api" else EDIT))  # a token lets another system in
    tenant, schedule = principal.tenant_id, _schedule_of(body, body.kind, body.source_id is not None)
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s FOR UPDATE", (project_id, tenant)).fetchone(), "project")
        _check_setup(conn, tenant, project_id, body)
        if conn.execute("SELECT count(*) AS n FROM triggers WHERE project_id = %s", (project_id,)).fetchone()["n"] >= MOST:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"A project can have {MOST} automatic runs.")
        row = conn.execute(
            "INSERT INTO triggers (tenant_id, project_id, name, kind, source_id, dataset_id, setup_run_id, plan_revision_id, schedule, owner_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id, revision",
            (tenant, project_id, body.name.strip() or "Untitled", body.kind, body.source_id, body.dataset_id, body.setup_run_id, body.plan_revision_id,
             Jsonb(schedule.model_dump(mode="json")) if schedule else None, principal.user_id)).fetchone()
        if schedule:
            core.sync(conn, tenant, row["id"], row["revision"])
        token = _new_token(conn, row["id"]) if body.kind == "api" else None
        audit(conn, tenant, principal.user_id, "trigger.create", "trigger", row["id"], {"kind": body.kind})
        return TriggerCreated(trigger=_view(conn, principal, row["id"]), token=token)


@router.put("/triggers/{trigger_id}")
def edit_trigger(trigger_id: UUID, body: TriggerEdit, principal: Current) -> TriggerView:
    """Change its name or when it runs. For other data or another setup, make a new one."""
    require(principal, *EDIT)
    with tx() as conn:
        trigger = _locked(conn, principal, trigger_id)
        if trigger["revision"] != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "Someone else changed this automatic run first. Reload to see their version.")
        schedule = _schedule_of(body, trigger["kind"], trigger["source_id"] is not None)
        conn.execute("UPDATE triggers SET name = %s, schedule = %s, revision = revision + 1 WHERE id = %s",
                     (body.name.strip() or "Untitled", Jsonb(schedule.model_dump(mode="json")) if schedule else None, trigger_id))
        if schedule:
            core.sync(conn, principal.tenant_id, trigger_id, trigger["revision"] + 1)
        audit(conn, principal.tenant_id, principal.user_id, "trigger.edit", "trigger", trigger_id)
        return _view(conn, principal, trigger_id)


@router.delete("/triggers/{trigger_id}", status_code=204)
def delete_trigger(trigger_id: UUID, principal: Current) -> None:
    """Removes the schedule, the token and the history. Runs it started stay."""
    require(principal, *EDIT)
    with tx() as conn:
        _locked(conn, principal, trigger_id)
        conn.execute("DELETE FROM triggers WHERE id = %s AND tenant_id = %s", (trigger_id, principal.tenant_id))
        core.sync(conn, principal.tenant_id, trigger_id, "deleted")
        audit(conn, principal.tenant_id, principal.user_id, "trigger.delete", "trigger", trigger_id)


@router.post("/triggers/{trigger_id}/pause")
def pause_trigger(trigger_id: UUID, principal: Current) -> TriggerView:
    require(principal, *EDIT)
    with tx() as conn:
        trigger = _locked(conn, principal, trigger_id)
        if trigger["status"] == "active":
            core.set_status(conn, trigger, "paused", f"Paused by {principal.display_name}.", principal.user_id)
        return _view(conn, principal, trigger_id)


@router.post("/triggers/{trigger_id}/resume")
def resume_trigger(trigger_id: UUID, principal: Current) -> TriggerView:
    """Whoever resumes it becomes its owner, so its runs start with their permissions."""
    require(principal, *EDIT)
    with tx() as conn:
        trigger = _locked(conn, principal, trigger_id)
        if trigger["source_id"] is None and trigger["dataset_id"] is None:
            raise LunaError(ErrorCode.CONFLICT, "Its data source was deleted. Delete this automatic run and set up a new one.")
        if conn.execute("SELECT 1 FROM runs WHERE id = %s AND purged_at IS NOT NULL", (trigger["setup_run_id"],)).fetchone():
            raise LunaError(ErrorCode.CONFLICT, "The run it repeats was deleted. Delete this automatic run and set up a new one.")
        if trigger["status"] == "paused":
            conn.execute("UPDATE triggers SET owner_id = %s WHERE id = %s", (principal.user_id, trigger_id))
            core.set_status(conn, trigger, "active", None, principal.user_id)
        return _view(conn, principal, trigger_id)


@router.post("/triggers/{trigger_id}/run", status_code=202)
def run_trigger(trigger_id: UUID, principal: Current) -> FiringView:
    """Fires it now, under the same rules as any other time."""
    require(principal, *EDIT)
    with tx() as conn:
        trigger = _locked(conn, principal, trigger_id)
        if trigger["status"] == "paused":
            raise LunaError(ErrorCode.CONFLICT, "This automatic run is paused. Resume it first.")
        firing = core.fire(conn, trigger, "manual", f"manual:{uuid.uuid4()}")
        audit(conn, principal.tenant_id, principal.user_id, "trigger.run_now", "trigger", trigger_id)
        return FiringView(**firing)


@router.get("/triggers/{trigger_id}/firings")
def list_firings(trigger_id: UUID, principal: Current, before: Annotated[int | None, Query(ge=1)] = None, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[FiringView]:
    with tx() as conn:
        _view(conn, principal, trigger_id)
        return [FiringView(**r) for r in conn.execute(
            "SELECT * FROM trigger_firings WHERE trigger_id = %s AND tenant_id = %s AND (%s::bigint IS NULL OR seq < %s) ORDER BY seq DESC LIMIT %s",
            (trigger_id, principal.tenant_id, before, before, limit)).fetchall()]


@router.post("/triggers/{trigger_id}/token", status_code=201)
def replace_token(trigger_id: UUID, principal: Current) -> TriggerToken:
    """The earlier token stops working at once."""
    require(principal, *BUILD)
    with tx() as conn:
        if _locked(conn, principal, trigger_id)["kind"] != "api":
            raise LunaError(ErrorCode.CONFLICT, "Only an automatic run that waits for a call has a token.")
        token = _new_token(conn, trigger_id)
        audit(conn, principal.tenant_id, principal.user_id, "trigger.token_replace", "trigger", trigger_id)
    return TriggerToken(token=token)


@router.delete("/triggers/{trigger_id}/token", status_code=204)
def revoke_token(trigger_id: UUID, principal: Current) -> None:
    require(principal, *BUILD)
    with tx() as conn:
        _locked(conn, principal, trigger_id)
        conn.execute("UPDATE triggers SET token_hash = NULL WHERE id = %s", (trigger_id,))
        audit(conn, principal.tenant_id, principal.user_id, "trigger.token_revoke", "trigger", trigger_id)


# --- calls from other systems -----------------------------------------------------------------

@router.post("/triggers/{trigger_id}/call", status_code=202)
def call_trigger(
    trigger_id: UUID, authorization: Annotated[str, Header(max_length=200)] = "",
    idempotency_key: Annotated[str | None, Header(max_length=200, description="Repeating a key returns the first call's result and starts nothing")] = None,
) -> CallAccepted:
    """For other systems: no session, only `Authorization: Bearer <token>`. Repeat with the same key to follow the run."""
    scheme, _, token = authorization.partition(" ")
    with tx() as conn:
        trigger = conn.execute("SELECT * FROM triggers WHERE id = %s", (trigger_id,)).fetchone()
        stored = bytes(trigger["token_hash"]) if trigger and trigger["token_hash"] else b""
        if not hmac.compare_digest(digest(token), stored) or scheme.lower() != "bearer":
            raise LunaError(ErrorCode.UNAUTHENTICATED, "This token is not valid.")  # the same answer for an unknown ID
        trigger = core.lock(conn, trigger["tenant_id"], trigger_id)
        if trigger is None or trigger["token_hash"] is None or bytes(trigger["token_hash"]) != stored:
            raise LunaError(ErrorCode.UNAUTHENTICATED, "This token is not valid.")
        key = f"api:{idempotency_key or uuid.uuid4()}"
        known = conn.execute("SELECT 1 FROM trigger_firings WHERE trigger_id = %s AND idempotency_key = %s", (trigger_id, key)).fetchone()
        recent = conn.execute("SELECT count(*) AS n FROM trigger_firings WHERE trigger_id = %s AND cause = 'api' AND created_at > now() - interval '1 minute'", (trigger_id,)).fetchone()
        if not known and recent["n"] >= CALLS_PER_MINUTE:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"This automatic run takes {CALLS_PER_MINUTE} calls a minute. Try again shortly.", details={"retry_after_seconds": 60})
        firing = core.fire(conn, trigger, "api", key)
    return CallAccepted(firing_id=firing["id"], status=firing["status"], run_id=firing["run_id"])
