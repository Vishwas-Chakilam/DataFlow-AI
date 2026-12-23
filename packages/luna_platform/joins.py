"""Combining files: what the project page and the chat may ask for, and how a source's deletion reaches what was made from it.

`suggest_joins`, `preview_join` and `create_join` check the person's role and organization themselves, so every
caller gets the same rules. Each queues a job and returns its id; `join_job` reads the outcome. Sample rows are
customer data and come only from `join_sample`.
"""

from __future__ import annotations

import json
import unicodedata
from typing import Any, Protocol
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from luna_domain.contracts import Role
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.formats import format_of
from luna_domain.joins import MAX_SUGGESTION_FILES, JoinPreview, JoinRecipe

from .db import Row, audit, enqueue, tx
from .storage import storage

MAX_ACTIVE = 4
MAX_SUGGESTION_BYTES = 200 * 1024 * 1024
ENDED_RUN = ("completed", "completed_partial", "failed", "cancelled")
COMBINED = "EXISTS (SELECT 1 FROM dataset_sources x JOIN dataset_versions xv ON xv.id = x.dataset_version_id WHERE xv.dataset_id = d.id)"


class Actor(Protocol):
    @property
    def tenant_id(self) -> str: ...
    @property
    def user_id(self) -> str: ...
    @property
    def role(self) -> Role: ...
    @property
    def can_access_raw(self) -> bool: ...


def _may_combine(actor: Actor) -> None:
    if actor.role not in (Role.ANALYST, Role.REVIEWER, Role.DEVELOPER, Role.ADMIN):
        raise LunaError(ErrorCode.FORBIDDEN, f"Your role ({actor.role}) cannot do this.")


def _found(row: Row | None, what: str) -> Row:
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, f"This {what} was not found.")
    return row


def _field(field: str, message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": field, "message": message}]})


def _queue(conn: Connection[Row], actor: Actor, project_id: UUID, kind: str, sources: list[UUID], **more: Any) -> UUID:
    conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (actor.tenant_id,))  # serialize the count below
    active = _found(conn.execute("SELECT count(*) AS n FROM join_jobs WHERE tenant_id = %s AND status = 'queued'", (actor.tenant_id,)).fetchone(), "organization")["n"]
    if active >= MAX_ACTIVE:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Your organization is already combining several files. Try again when one has finished.")
    row = _found(conn.execute(
        """INSERT INTO join_jobs (tenant_id, project_id, kind, source_ids, recipe, skipped, want_sample, preview_id, dataset_name, target_dataset_id, created_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (actor.tenant_id, project_id, kind, sources, Jsonb(more["recipe"]) if more.get("recipe") else None, Jsonb(more.get("skipped", {})),
         more.get("want_sample", False), more.get("preview_id"), more.get("name"), more.get("target"), actor.user_id)).fetchone(), "job")
    enqueue(conn, actor.tenant_id, "start_join", str(row["id"]))
    return row["id"]


# ---------------------------------------------------------------- asking


def suggest_joins(actor: Actor, project_id: UUID) -> UUID:
    """Look for files of a project that belong together. Uses the newest ready version of each uploaded file."""
    _may_combine(actor)
    with tx() as conn:
        _found(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, actor.tenant_id)).fetchone(), "project")
        # A combined file would match its own sources completely, which says nothing new.
        rows = conn.execute(
            f"""SELECT * FROM (SELECT DISTINCT ON (v.dataset_id) v.id, v.bytes, v.sha256, v.created_at FROM dataset_versions v JOIN datasets d ON d.id = v.dataset_id
                 WHERE d.project_id = %s AND v.tenant_id = %s AND v.status = 'ready' AND NOT {COMBINED} ORDER BY v.dataset_id, v.number DESC) newest
                ORDER BY created_at DESC, id""",  # noqa: S608 - a constant
            (project_id, actor.tenant_id)).fetchall()
        chosen, skipped, size, seen = [], {}, 0, set()
        for row in rows:
            if row["sha256"] in seen:
                skipped[str(row["id"])] = "This is a copy of another file."
            elif len(chosen) == MAX_SUGGESTION_FILES:
                skipped[str(row["id"])] = f"Only the {MAX_SUGGESTION_FILES} newest files are checked."
            elif size + row["bytes"] > MAX_SUGGESTION_BYTES:
                skipped[str(row["id"])] = "The files are too large to check all of them together."
            else:
                chosen.append(row["id"])
                size += row["bytes"]
                seen.add(row["sha256"])
        if len(chosen) < 2:
            raise LunaError(ErrorCode.CONFLICT, "Combining needs at least two different files that are ready.")
        same = conn.execute(
            """SELECT id FROM join_jobs WHERE tenant_id = %s AND project_id = %s AND kind = 'suggest' AND status IN ('queued','done')
                  AND source_ids = %s AND skipped = %s ORDER BY created_at DESC LIMIT 1""", (actor.tenant_id, project_id, chosen, Jsonb(skipped))).fetchone()
        return same["id"] if same else _queue(conn, actor, project_id, "suggest", chosen, skipped=skipped)


def _check_recipe(conn: Connection[Row], actor: Actor, project_id: UUID, recipe: JoinRecipe) -> None:
    rows = {r["id"]: r for r in conn.execute(
        "SELECT v.id, v.status, v.inspection FROM dataset_versions v JOIN datasets d ON d.id = v.dataset_id WHERE v.id = ANY(%s) AND v.tenant_id = %s AND d.project_id = %s",
        (recipe.versions, actor.tenant_id, project_id)).fetchall()}
    for version in recipe.versions:
        if _found(rows.get(version), "file")["status"] != "ready":
            raise LunaError(ErrorCode.CONFLICT, "One of these files is not ready.")
    columns = [set(rows[v]["inspection"]["columns"]) for v in recipe.versions]
    for position, step in enumerate(recipe.steps, start=1):
        for key in step.keys:
            for index, name in ((step.to, key.left), (position, key.right)):
                if name not in columns[index]:
                    raise _field(f"recipe.steps.{position - 1}.keys", f"The column “{name}” is not in file {index + 1}. Choose another column.")


def preview_join(actor: Actor, project_id: UUID, recipe: JoinRecipe, target_dataset_id: UUID | None = None) -> UUID:
    """Count what a combination would do. Nothing is made."""
    _may_combine(actor)
    with tx() as conn:
        _found(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, actor.tenant_id)).fetchone(), "project")
        _check_recipe(conn, actor, project_id, recipe)
        return _queue(conn, actor, project_id, "preview", recipe.versions, recipe=recipe.model_dump(mode="json"), want_sample=actor.can_access_raw, target=target_dataset_id)


def clean_name(name: str) -> str:
    """A name for a new combined file. It cannot look like an uploaded file, whose next upload would become a version of this one."""
    name = " ".join("".join(c if unicodedata.category(c)[0] != "C" else " " for c in name).split())
    if not 1 <= len(name) <= 200:
        raise _field("name", "Give the combined file a name of up to 200 characters.")
    if format_of(name) is not None:
        raise _field("name", "Leave out the file ending, such as .csv. This is a new table, not an uploaded file.")
    return name


def create_join(actor: Actor, preview_id: UUID, name: str | None = None, accept_repeats: bool = False) -> UUID:
    """Make exactly what a finished preview showed. Asking twice returns the same job."""
    _may_combine(actor)
    with tx() as conn:
        shown = _found(conn.execute("SELECT * FROM join_jobs WHERE id = %s AND tenant_id = %s AND kind = 'preview' FOR UPDATE", (preview_id, actor.tenant_id)).fetchone(), "preview")
        again = conn.execute("SELECT id FROM join_jobs WHERE preview_id = %s AND kind = 'build' AND status IN ('queued','done')", (preview_id,)).fetchone()
        if again:
            return again["id"]
        if shown["status"] != "done":
            raise LunaError(ErrorCode.CONFLICT, "Look at a finished preview first.")
        result, recipe = JoinPreview.model_validate(shown["result"]), JoinRecipe.model_validate(shown["recipe"])
        if result.refusal:
            raise LunaError(ErrorCode.LIMIT_EXCEEDED, result.refusal)
        if result.repeats_rows and not accept_repeats:
            raise _field("accept_repeats", "Some rows would be repeated, so totals could be counted more than once. Confirm that this is what you want.")
        _check_recipe(conn, actor, shown["project_id"], recipe)
        if shown["target_dataset_id"]:
            name = None
        else:
            name = clean_name(name or "")
            if conn.execute("SELECT 1 FROM datasets WHERE tenant_id = %s AND project_id = %s AND name = %s", (actor.tenant_id, shown["project_id"], name)).fetchone():
                raise _field("name", "This project already has a file with this name.")
        job = _queue(conn, actor, shown["project_id"], "build", recipe.versions, recipe=shown["recipe"], preview_id=preview_id, name=name, target=shown["target_dataset_id"])
        audit(conn, actor.tenant_id, actor.user_id, "dataset.combine", "project", shown["project_id"], {"files": len(recipe.versions)})
        return job


def refresh_join(actor: Actor, version_id: UUID) -> UUID:
    """Preview the same recipe on the newest ready versions of its files."""
    _may_combine(actor)
    with tx() as conn:
        made = _found(conn.execute(
            """SELECT j.recipe, j.project_id, v.dataset_id FROM join_jobs j JOIN dataset_versions v ON v.id = j.output_version_id
                WHERE v.id = %s AND v.tenant_id = %s AND v.deleted_at IS NULL AND j.status = 'done'""", (version_id, actor.tenant_id)).fetchone(), "combined file")
        recipe = JoinRecipe.model_validate(made["recipe"])
        newest = {r["id"]: r["newest"] for r in conn.execute(
            """SELECT v.id, (SELECT n.id FROM dataset_versions n WHERE n.dataset_id = v.dataset_id AND n.status = 'ready' ORDER BY n.number DESC LIMIT 1) AS newest
                 FROM dataset_versions v WHERE v.id = ANY(%s) AND v.tenant_id = %s""", (recipe.versions, actor.tenant_id)).fetchall()}
    if any(newest.get(v) is None for v in recipe.versions):
        raise LunaError(ErrorCode.CONFLICT, "One of the files this was made from is not ready.")
    if all(newest[v] == v for v in recipe.versions):
        raise LunaError(ErrorCode.CONFLICT, "This was already made from the newest files.")
    return preview_join(actor, made["project_id"], recipe.with_versions(newest), made["dataset_id"])


# ---------------------------------------------------------------- reading


def join_job(actor: Actor, job_id: UUID) -> Row:
    with tx() as conn:
        return _found(conn.execute(
            """SELECT id, project_id, kind, status, recipe, result, error_code, error_message, output_version_id, target_dataset_id,
                      sample_key IS NOT NULL AS has_sample, created_at, finished_at FROM join_jobs WHERE id = %s AND tenant_id = %s AND status <> 'removed'""",
            (job_id, actor.tenant_id)).fetchone(), "job")


def join_sample(actor: Actor, job_id: UUID) -> Row:
    """A few rows of a previewed result, for people who may see raw data."""
    if not actor.can_access_raw:
        raise LunaError(ErrorCode.FORBIDDEN, "You do not have access to raw data.")
    with tx() as conn:
        row = _found(conn.execute("SELECT sample_key, finished_at < now() - interval '90 minutes' AS old FROM join_jobs WHERE id = %s AND tenant_id = %s AND status = 'done'",
                                  (job_id, actor.tenant_id)).fetchone(), "preview")
    if row["sample_key"] is None or row["old"]:  # unclaimed files are swept after two hours
        raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "The example rows are kept for a short time only. Preview again to see them.")
    return json.loads(storage().read(row["sample_key"]))


def project_joins(actor: Actor, project_id: UUID) -> Row:
    """Combined files of a project with what they were made from, and builds that are under way or did not work."""
    with tx() as conn:
        made = conn.execute(
            """SELECT v.id AS dataset_version_id, j.recipe, j.result,
                      NOT EXISTS (SELECT 1 FROM dataset_versions n WHERE n.dataset_id = v.dataset_id AND n.number > v.number AND n.status IN ('inspecting','ready')) AS newest,
                      (SELECT json_agg(json_build_object('dataset_version_id', sv.id, 'name', sd.name, 'number', sv.number,
                                'newer_number', (SELECT max(n.number) FROM dataset_versions n WHERE n.dataset_id = sv.dataset_id AND n.status = 'ready' AND n.number > sv.number))
                                ORDER BY s.position)
                         FROM dataset_sources s JOIN dataset_versions sv ON sv.id = s.source_version_id JOIN datasets sd ON sd.id = sv.dataset_id
                        WHERE s.dataset_version_id = v.id) AS sources
                 FROM join_jobs j JOIN dataset_versions v ON v.id = j.output_version_id
                WHERE j.tenant_id = %s AND j.project_id = %s AND j.status = 'done' AND v.deleted_at IS NULL ORDER BY v.created_at DESC LIMIT 100""",
            (actor.tenant_id, project_id)).fetchall()
        building = conn.execute(
            """SELECT j.id, j.status, coalesce(j.dataset_name, d.name) AS name, j.error_message, j.created_at FROM join_jobs j LEFT JOIN datasets d ON d.id = j.target_dataset_id
                WHERE j.tenant_id = %s AND j.project_id = %s AND j.kind = 'build' AND (j.status = 'queued' OR (j.status = 'failed' AND j.created_at > now() - interval '1 day'))
                ORDER BY j.created_at DESC LIMIT 5""", (actor.tenant_id, project_id)).fetchall()
    return {"combined": made, "building": building}


# ---------------------------------------------------------------- deletion


def derived_versions(conn: Connection[Row], tenant_id: str, version_id: UUID, *, lock: bool = False) -> list[Row]:
    """Combined files made from a version, directly or through another combined file, that still exist.

    With `lock`, each level is locked before the next is read. A build holds a shared lock on its sources while it
    records its result, so nothing can be made from these files unseen.
    """
    found: dict[UUID, Row] = {}
    level = [version_id]
    while level:
        if lock:
            conn.execute("SELECT 1 FROM dataset_versions WHERE id = ANY(%s) AND tenant_id = %s ORDER BY id FOR UPDATE", (level, tenant_id))
        rows = conn.execute(
            """SELECT DISTINCT v.id AS dataset_version_id, d.name, v.number FROM dataset_sources s JOIN dataset_versions v ON v.id = s.dataset_version_id
                 JOIN datasets d ON d.id = v.dataset_id WHERE s.source_version_id = ANY(%s) AND s.tenant_id = %s AND v.deleted_at IS NULL""", (level, tenant_id)).fetchall()
        level = [r["dataset_version_id"] for r in rows if r["dataset_version_id"] not in found]
        found |= {r["dataset_version_id"]: r for r in rows}
    return list(found.values())


def request_deletion(conn: Connection[Row], actor: Actor, version_id: UUID, with_combined: bool) -> None:
    """Mark a version and everything combined from it as deleted, and queue the removal of their files."""
    combined = derived_versions(conn, actor.tenant_id, version_id, lock=True)
    if combined and not with_combined:
        many = len(combined) > 1
        raise LunaError(ErrorCode.CONFLICT, f"{len(combined)} combined file{'s were' if many else ' was'} made from this data and would be deleted too. Confirm to delete {'them all' if many else 'both'}.",
                        details={"combined": [{"dataset_version_id": str(r["dataset_version_id"]), "number": r["number"]} for r in combined]})
    versions = [version_id, *(r["dataset_version_id"] for r in combined)]
    active = _found(conn.execute("SELECT count(*) AS n FROM runs WHERE dataset_version_id = ANY(%s) AND status <> ALL(%s)", (versions, list(ENDED_RUN))).fetchone(), "dataset")["n"]
    if active:
        raise LunaError(ErrorCode.CONFLICT, "A run is still using this dataset. Stop the run first." if len(versions) == 1
                        else "A run is still using this data or a file combined from it. Stop the run first.")
    for version in versions:
        conn.execute("UPDATE dataset_versions SET status = 'deleted', deleted_at = coalesce(deleted_at, now()), inspection = NULL WHERE id = %s", (version,))
        conn.execute("INSERT INTO deletions (tenant_id, dataset_version_id, requested_by) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (actor.tenant_id, version, actor.user_id))
        enqueue(conn, actor.tenant_id, "delete_dataset", str(version))
        audit(conn, actor.tenant_id, actor.user_id, "dataset.delete_requested", "dataset_version", version, {} if version == version_id else {"combined_from": str(version_id)})


USES = "(source_ids @> ARRAY[%(v)s::uuid] OR output_version_id = %(v)s::uuid)"


def sample_keys(conn: Connection[Row], version_id: UUID | str) -> set[str]:
    """Stored example rows that came from a version."""
    rows = conn.execute(f"SELECT sample_key FROM join_jobs WHERE {USES} AND sample_key IS NOT NULL", {"v": version_id}).fetchall()  # noqa: S608 - a constant
    return {r["sample_key"] for r in rows}


def forget(conn: Connection[Row], version_id: UUID | str) -> None:
    """Remove the column names, counts and messages of every job that used or made a version. Delete its samples first."""
    conn.execute(
        f"""UPDATE join_jobs SET status = 'removed', recipe = NULL, result = NULL, skipped = '{{}}', sample_key = NULL, dataset_name = NULL, error_message = NULL,
                  finished_at = coalesce(finished_at, now()) WHERE {USES}""", {"v": version_id})  # noqa: S608 - a constant
