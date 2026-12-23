"""What Luna remembers: everybody who can see a project sees its memories, and an admin decides where they are searched."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from luna_connect.egress import permitted
from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.memory import NOTE_CHARS, PROJECT_CAP, TENANT_CAP, TOPICS, WHY, NoteFact, NoteText, Topic
from luna_platform import memory as store
from luna_platform import stores
from luna_platform.db import audit, tx

from .auth import BUILD, CONFIGURE, EDIT, Current, Principal, require
from .queries import one

router = APIRouter(prefix="/api/v1")
Kind = Literal["contract", "check", "outcome", "review", "change", "plan", "schema", "note"]
StoreKind = Literal["qdrant", "pinecone"]
SELECT = f"""SELECT m.*, u.display_name AS author_name, {store.RUNS} FROM memories m LEFT JOIN users u ON u.id = m.author
              WHERE m.tenant_id = %(tenant)s AND {store.LIVE}"""  # noqa: S608


class MemoryView(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    kind: Kind
    topic: Topic | None = Field(description="Only for notes")
    topic_label: str | None
    text: str
    was: str | None = Field(description="What Luna had saved, when a person corrected it")
    why: str = Field(description="Why this is worth remembering")
    author: str | None = Field(description="Who wrote or corrected it; empty when it was saved from runs")
    from_conversation: bool
    runs: int = Field(description="How many runs it was learned from")
    revision: int
    created_at: datetime
    last_seen: datetime
    closeness: float | None = Field(None, description="In a search: 0 to 1, how close the meaning is. Empty when only the words match")


class RunMemory(MemoryView):
    used: bool = Field(description="Whether a reason in the plan rests on it; otherwise Luna only looked at it")


class MemoryPage(BaseModel):
    items: list[MemoryView]
    next_before: int | None
    total: int


class MemorySearch(BaseModel):
    items: list[MemoryView]
    by_meaning: bool = Field(description="False when only words could be compared")
    searched_with: Literal["builtin", "qdrant", "pinecone"]
    store_failed: bool = Field(description="The chosen store did not answer, so the built-in search was used")


class MemoryUse(BaseModel):
    run_id: uuid.UUID
    dataset_name: str
    created_at: datetime
    used: bool = Field(description="Whether the plan was explained with it; otherwise Luna only saw it")


class MemorySource(BaseModel):
    run_id: uuid.UUID | None = Field(description="Empty when somebody noted it down about the file itself")
    dataset_name: str
    dataset_version: int
    finished_at: datetime | None


class MemoryDetail(MemoryView):
    learned_from: list[MemorySource]
    used_in: list[MemoryUse]
    conversations: int = Field(description="In how many conversations Luna was given it")


class NoteCreate(Strict):
    topic: Topic
    text: NoteText = Field(description=f"Up to {NOTE_CHARS} characters, without values from the data")
    why: NoteText
    run_id: uuid.UUID | None = Field(None, description="The run it came up in. The note is then deleted with that run's dataset")
    dataset_version_id: uuid.UUID | None = Field(None, description="The file it is about. The note is deleted with it. Without a run or a file it is kept until somebody deletes it")


class MemoryEdit(Strict):
    text: str = Field(min_length=1, max_length=NOTE_CHARS)
    why: str | None = Field(None, max_length=NOTE_CHARS, description="Only for notes")
    expected_revision: int


class Cleared(BaseModel):
    deleted: int


class MemorySettings(BaseModel):
    enabled: bool
    revision: int
    service_running: bool = Field(description="Whether memories can be searched by meaning right now: the memory service runs and its model is loaded")
    store: Literal["builtin", "qdrant", "pinecone"] = Field(description="Where memories are searched")
    store_failing: bool
    not_yet_removed: int = Field(description="Deleted memories whose numbers are still waiting to be removed from the outside store in use")
    store_emptying: bool = Field(description="Whether an outside store that is no longer used is being emptied. No memory is lost by this")
    topics: dict[str, str]
    project_limit: int = Field(description="Memories kept for one project. Beyond that the oldest are deleted, notes and corrected ones last")
    organization_limit: int
    organization_total: int


class MemorySwitch(Strict):
    enabled: bool
    expected_revision: int


class StoreAddress(Strict):
    kind: StoreKind
    url: str = Field(min_length=1, max_length=300)


class StoreStatement(BaseModel):
    host: str
    port: int
    encrypted: bool
    statement: str = Field(description="Show this in full; send it back as `agreed` when the admin confirms it")


class StoreCreate(StoreAddress):
    api_key: str | None = Field(None, min_length=1, max_length=2000, repr=False)
    collection: str = Field(stores.COLLECTION, pattern=r"^[A-Za-z0-9_-]{1,100}$", description="Qdrant only. Created if it does not exist")
    agreed: str = Field(max_length=2000)


class StoreKey(Strict):
    api_key: str = Field(min_length=1, max_length=2000, repr=False)


class StoreView(BaseModel):
    id: uuid.UUID
    kind: StoreKind
    host: str
    port: int
    collection: str
    has_key: bool
    status: Literal["indexing", "active", "removing"]
    total: int
    to_send: int
    to_remove: int
    holds: int | None = Field(description="How many memories the store said it has, when last asked")
    last_error: str | None
    failed_at: datetime | None
    answered_at: datetime | None
    agreed_by: str
    agreed_at: datetime
    statement: str


def _view(row: dict[str, Any], closeness: float | None = None) -> dict[str, Any]:
    note = row["kind"] == "note"
    topic = row["fact"]["topic"] if note else None
    return row | {
        "topic": topic, "topic_label": TOPICS[topic] if topic else None, "text": row["correction"] or row["summary"], "was": row["summary"] if row["correction"] else None,
        "why": row["fact"]["why"] if note else WHY[row["kind"]], "author": row["author_name"], "from_conversation": row["conversation_id"] is not None,
        "closeness": None if closeness is None else round(min(max(closeness, 0), 1), 2)}


def _project(conn: Any, principal: Principal, project_id: uuid.UUID) -> None:
    one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, principal.tenant_id)).fetchone(), "project")


def _memory(conn: Any, principal: Principal, memory_id: uuid.UUID | str) -> dict[str, Any]:
    return one(conn.execute(SELECT + " AND m.id = %(id)s", {"tenant": principal.tenant_id, "id": memory_id}).fetchone(), "memory")


# --- memories ---------------------------------------------------------------------------------

@router.get("/projects/{project_id}/memories")
def list_memories(
    project_id: uuid.UUID, principal: Current, kind: Annotated[list[Kind] | None, Query(max_length=8)] = None,
    before: Annotated[int | None, Query(ge=1)] = None, limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> MemoryPage:
    values = {"tenant": principal.tenant_id, "project": project_id, "kinds": kind, "before": before, "limit": limit + 1}
    chosen = " AND m.project_id = %(project)s AND (%(kinds)s::text[] IS NULL OR m.kind = ANY(%(kinds)s))"
    with tx() as conn:
        _project(conn, principal, project_id)
        rows = conn.execute(SELECT + chosen + " AND (%(before)s::bigint IS NULL OR m.seq < %(before)s) ORDER BY m.seq DESC LIMIT %(limit)s", values).fetchall()
        total = conn.execute(f"SELECT count(*) AS n FROM memories m WHERE m.tenant_id = %(tenant)s AND {store.LIVE}" + chosen, values).fetchone()["n"]  # noqa: S608
    return MemoryPage(items=[MemoryView(**_view(r)) for r in rows[:limit]], next_before=rows[limit - 1]["seq"] if len(rows) > limit else None, total=total)


@router.get("/projects/{project_id}/memories/search")
def search_memories(project_id: uuid.UUID, principal: Current, q: Annotated[str, Query(min_length=1, max_length=300)]) -> MemorySearch:
    with tx() as conn:
        _project(conn, principal, project_id)
    found, answer = store.find(principal.tenant_id, project_id, q, 30)
    with tx() as conn:
        rows = {str(r["id"]): r for r in conn.execute(SELECT + " AND m.id = ANY(%(ids)s::uuid[])", {"tenant": principal.tenant_id, "ids": [i for i, _ in found]}).fetchall()}
    return MemorySearch(items=[MemoryView(**_view(rows[i], close)) for i, close in found if i in rows], by_meaning=answer.vector is not None,
                        searched_with=answer.store, store_failed=answer.store_failed)


@router.post("/projects/{project_id}/memories", status_code=201)
def add_note(project_id: uuid.UUID, body: NoteCreate, principal: Current) -> MemoryView:
    require(principal, *EDIT)
    with tx() as conn:
        _project(conn, principal, project_id)
        if body.run_id:
            one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s AND project_id = %s", (body.run_id, principal.tenant_id, project_id)).fetchone(), "run")
        if body.dataset_version_id:
            one(conn.execute("SELECT 1 FROM dataset_versions v JOIN datasets d ON d.id = v.dataset_id WHERE v.id = %s AND v.tenant_id = %s AND d.project_id = %s AND v.status = 'ready'",
                             (body.dataset_version_id, principal.tenant_id, project_id)).fetchone(), "dataset")
        id_ = store.remember(conn, principal.tenant_id, project_id, NoteFact(topic=body.topic, text=body.text, why=body.why),
                             author=principal.user_id, run_id=body.run_id, dataset_version_ids=[body.dataset_version_id] if body.dataset_version_id else [])
        return MemoryView(**_view(_memory(conn, principal, id_)))


@router.post("/projects/{project_id}/memories/clear")
def clear_memories(project_id: uuid.UUID, principal: Current) -> Cleared:
    """Delete everything remembered in one project."""
    require(principal, *BUILD)
    with tx() as conn:
        _project(conn, principal, project_id)
        ids = [r["id"] for r in conn.execute("SELECT id FROM memories WHERE tenant_id = %s AND project_id = %s", (principal.tenant_id, project_id)).fetchall()]
        deleted = store.forget(conn, principal.tenant_id, ids)
        audit(conn, principal.tenant_id, principal.user_id, "memory.cleared", "project", project_id, {"deleted": deleted})
    return Cleared(deleted=deleted)


@router.get("/memories/{memory_id}")
def get_memory(memory_id: uuid.UUID, principal: Current) -> MemoryDetail:
    with tx() as conn:
        row = _memory(conn, principal, memory_id)
        sources = conn.execute(
            """SELECT DISTINCT s.run_id, d.name AS dataset_name, v.number AS dataset_version, r.finished_at FROM memory_sources s
                 LEFT JOIN runs r ON r.id = s.run_id JOIN dataset_versions v ON v.id = s.dataset_version_id JOIN datasets d ON d.id = v.dataset_id
                WHERE s.memory_id = %s AND s.tenant_id = %s ORDER BY r.finished_at DESC NULLS LAST LIMIT 20""", (memory_id, principal.tenant_id)).fetchall()
        uses = conn.execute(
            """SELECT r.id AS run_id, d.name AS dataset_name, p.created_at, (e ->> 'used')::boolean AS used
                 FROM plan_revisions p CROSS JOIN LATERAL jsonb_array_elements(p.memories) e JOIN runs r ON r.id = p.run_id
                 JOIN dataset_versions v ON v.id = r.dataset_version_id JOIN datasets d ON d.id = v.dataset_id
                WHERE p.tenant_id = %s AND e ->> 'id' = %s ORDER BY p.created_at DESC LIMIT 20""", (principal.tenant_id, str(memory_id))).fetchall()
        talks = conn.execute("SELECT count(*) AS n FROM memory_uses WHERE memory_id = %s AND tenant_id = %s", (memory_id, principal.tenant_id)).fetchone()["n"]
    return MemoryDetail(**_view(row), learned_from=[MemorySource(**r) for r in sources], used_in=[MemoryUse(**r) for r in uses], conversations=talks)


@router.put("/memories/{memory_id}")
def edit_memory(memory_id: uuid.UUID, body: MemoryEdit, principal: Current) -> MemoryView:
    """Change a note, or put your own words in place of something Luna saved. Plans stop using a fact somebody corrected."""
    require(principal, *EDIT)
    with tx() as conn:
        store.correct(conn, principal.tenant_id, memory_id, text=body.text, why=body.why, author=principal.user_id, expected_revision=body.expected_revision)
        return MemoryView(**_view(_memory(conn, principal, memory_id)))


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: uuid.UUID, principal: Current) -> None:
    require(principal, *EDIT)
    with tx() as conn:
        row = _memory(conn, principal, memory_id)
        store.forget(conn, principal.tenant_id, [memory_id])
        audit(conn, principal.tenant_id, principal.user_id, "memory.deleted", "memory", memory_id, {"kind": row["kind"]})


@router.get("/runs/{run_id}/memories")
def run_memories(run_id: uuid.UUID, principal: Current) -> list[RunMemory]:
    """The memories Luna looked at while planning this run, those that a reason in the plan rests on first."""
    with tx() as conn:
        plan = one(conn.execute("SELECT id FROM runs WHERE id = %s AND tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
        seen = conn.execute("SELECT e ->> 'id' AS id, bool_or((e ->> 'used')::boolean) AS used FROM plan_revisions p CROSS JOIN LATERAL jsonb_array_elements(p.memories) e"
                            " WHERE p.run_id = %s AND p.tenant_id = %s GROUP BY 1", (plan["id"], principal.tenant_id)).fetchall()
        rows = conn.execute(SELECT + " AND m.id = ANY(%(ids)s::uuid[]) ORDER BY m.seq", {"tenant": principal.tenant_id, "ids": [r["id"] for r in seen]}).fetchall()
    used = {r["id"] for r in seen if r["used"]}
    return sorted((RunMemory(**_view(r), used=str(r["id"]) in used) for r in rows), key=lambda m: not m.used)


# --- settings, for the whole organization --------------------------------------------------------

@router.get("/memory/settings")
def memory_settings(principal: Current) -> MemorySettings:
    with tx() as conn:
        return _settings(conn, principal)


def _settings(conn: Any, principal: Principal) -> MemorySettings:
    row = store.settings_row(conn, principal.tenant_id)
    used = stores.overview(conn, principal.tenant_id)
    active = next((r for r in used if r["status"] == "active"), None)
    running = conn.execute("SELECT 1 FROM worker_heartbeats WHERE 'memory' = ANY(queues) AND seen_at > now() - interval '45 seconds'").fetchone() is not None
    total = conn.execute("SELECT count(*) AS n FROM memories WHERE tenant_id = %s", (principal.tenant_id,)).fetchone()["n"]
    return MemorySettings(project_limit=PROJECT_CAP, organization_limit=TENANT_CAP, organization_total=total, enabled=row["enabled"], revision=row["revision"], service_running=running, store=active["kind"] if active else "builtin", topics=TOPICS,
                          store_failing=bool(active and active["last_error"]), store_emptying=any(r["status"] == "removing" for r in used),
                          not_yet_removed=sum(r["to_remove"] for r in used if r["status"] != "removing"))


@router.put("/memory/settings")
def switch_memory(body: MemorySwitch, principal: Current) -> MemorySettings:
    """Off: nothing new is saved and nothing is recalled. What is there stays until somebody deletes it."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))
        if store.settings_row(conn, principal.tenant_id)["revision"] != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "Someone changed this setting in the meantime. Look at it again.")
        conn.execute("INSERT INTO memory_settings (tenant_id, enabled, updated_by) VALUES (%s, %s, %s) ON CONFLICT (tenant_id) DO UPDATE"
                     " SET enabled = excluded.enabled, updated_by = excluded.updated_by, updated_at = now(), revision = memory_settings.revision + 1",
                     (principal.tenant_id, body.enabled, principal.user_id))
        audit(conn, principal.tenant_id, principal.user_id, "memory.switched_on" if body.enabled else "memory.switched_off", "tenant", principal.tenant_id)
        return _settings(conn, principal)


def _stores(conn: Any, principal: Principal) -> list[StoreView]:
    return [StoreView(**r | {"has_key": r["key_id"] is not None, "agreed_by": r["agreed_by_name"]}) for r in stores.overview(conn, principal.tenant_id)]


def _address(body: StoreAddress) -> tuple[str, int, bool]:
    host, port, tls = stores.parse_address(body.kind, body.url)
    return permitted(host, port), port, tls


@router.get("/memory/stores")
def list_stores(principal: Current) -> list[StoreView]:
    """Outside stores in use, being filled or being emptied. An empty list means only the built-in search is used."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        return _stores(conn, principal)


@router.post("/memory/stores/statement")
def store_statement(body: StoreAddress, principal: Current) -> StoreStatement:
    require(principal, *CONFIGURE)
    host, port, tls = _address(body)
    return StoreStatement(host=host, port=port, encrypted=tls, statement=stores.statement(body.kind, host))


@router.post("/memory/stores", status_code=202)
def add_store(body: StoreCreate, principal: Current) -> list[StoreView]:
    """Start filling a store. The one in use keeps answering until everything has arrived."""
    require(principal, *CONFIGURE)
    address = _address(body)
    with tx() as conn:
        stores.add(conn, principal.tenant_id, principal.user_id, kind=body.kind, address=address, key=body.api_key, collection=body.collection, agreed=body.agreed)
        return _stores(conn, principal)


@router.put("/memory/stores/{store_id}/key")
def change_store_key(store_id: uuid.UUID, body: StoreKey, principal: Current) -> list[StoreView]:
    require(principal, *CONFIGURE)
    with tx() as conn:
        stores.renew_key(conn, principal.tenant_id, principal.user_id, store_id, body.api_key)
        return _stores(conn, principal)


@router.post("/memory/stores/{store_id}/stop", status_code=202)
def stop_store(store_id: uuid.UUID, principal: Current) -> list[StoreView]:
    """Go back to the built-in search, or cancel filling. Everything of ours is then deleted in that store."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        stores.stop(conn, principal.tenant_id, principal.user_id, store_id)
        return _stores(conn, principal)


@router.post("/memory/stores/{store_id}/abandon")
def abandon_store(store_id: uuid.UUID, principal: Current) -> list[StoreView]:
    """Stop trying to delete from a store that no longer answers. What is left there stays there."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        stores.abandon(conn, principal.tenant_id, principal.user_id, store_id)
        return _stores(conn, principal)
