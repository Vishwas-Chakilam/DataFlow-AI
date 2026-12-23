"""Skills: written instructions Luna can follow. An admin adds them; everybody can read them and pick them for a run."""

from __future__ import annotations

import base64
import binascii
import uuid
from dataclasses import replace
from datetime import datetime
from functools import lru_cache
from importlib import resources
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from luna_domain import skill_format
from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.skill_format import MAX_DESCRIPTION, MAX_NAME, Skill
from luna_platform import guidance
from luna_platform.db import audit, tx

from .auth import CONFIGURE, Current, Principal, require
from .queries import one

router = APIRouter(prefix="/api/v1/skills")
SELECT = """SELECT s.*, v.content, v.created_at AS version_at, u.display_name AS edited_by, p.name AS plugin, coalesce(p.enabled, true) AS plugin_enabled
              FROM skills s JOIN skill_versions v ON v.tenant_id = s.tenant_id AND v.skill_id = s.id AND v.number = s.version
              JOIN users u ON u.id = v.created_by LEFT JOIN plugins p ON p.tenant_id = s.tenant_id AND p.id = s.plugin_id WHERE s.tenant_id = %s"""


class SkillSummary(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    enabled: bool = Field(description="Whether Luna is offered it. A skill from a plugin also needs that plugin to be on")
    plugin: str | None = Field(description="The plugin it came with and is managed by")
    version: int
    revision: int
    updated_at: datetime
    edited_by: str


class BuiltInSkill(BaseModel):
    name: str
    description: str
    instructions: str


class SkillList(BaseModel):
    items: list[SkillSummary]
    built_in: list[BuiltInSkill]
    max_skills: int
    max_enabled: int
    starter: str = Field(description="An example SKILL.md to start from")


class SkillVersion(BaseModel):
    number: int
    created_at: datetime
    created_by: str


class SkillDetail(SkillSummary):
    instructions: str
    license: str | None
    compatibility: str | None
    metadata: dict[str, str]
    allowed_tools: str | None = Field(description="Kept for other tools that read this skill. It grants nothing here")
    files: dict[str, str]
    text: str = Field(description="The complete SKILL.md")
    hints: list[str] = Field(description="Suggestions that do not stop anything")
    versions: list[SkillVersion]


class SkillCreate(Strict):
    name: str = Field(max_length=MAX_NAME * 2)
    description: str = Field(max_length=MAX_DESCRIPTION * 2)
    instructions: str


class SkillEdit(SkillCreate):
    expected_revision: int


class SkillImport(Strict):
    skill_md: str | None = Field(None, description="The text of a SKILL.md")
    zip_base64: str | None = Field(None, description="A zip of one skill folder")
    replaces: uuid.UUID | None = Field(None, description="Save it as the next version of this skill")
    expected_revision: int | None = None


class Switch(Strict):
    enabled: bool
    expected_revision: int


@lru_cache
def built_in() -> list[BuiltInSkill]:
    found = []
    for folder in sorted((resources.files("luna_agent") / "skills").iterdir(), key=lambda f: f.name):
        if (folder / "SKILL.md").is_file():
            skill = skill_format.parse((folder / "SKILL.md").read_text(encoding="utf-8"), folder=folder.name)
            found.append(BuiltInSkill(name=skill.name, description=skill.description, instructions=skill.body))
    return found


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return row | {"description": row["content"]["description"], "enabled": row["enabled"] and row["plugin_enabled"]}


def _row(conn: Any, principal: Principal, skill_id: uuid.UUID) -> dict[str, Any]:
    return one(conn.execute(SELECT + " AND s.id = %s", (principal.tenant_id, skill_id)).fetchone(), "skill")


def _detail(conn: Any, principal: Principal, skill_id: uuid.UUID) -> SkillDetail:
    row = _row(conn, principal, skill_id)
    skill = Skill(**row["content"])
    versions = conn.execute("SELECT v.number, v.created_at, u.display_name AS created_by FROM skill_versions v JOIN users u ON u.id = v.created_by"
                            " WHERE v.tenant_id = %s AND v.skill_id = %s ORDER BY v.number DESC LIMIT 50", (principal.tenant_id, skill_id)).fetchall()
    return SkillDetail(**_summary(row), instructions=skill.body, license=skill.license, compatibility=skill.compatibility, metadata=skill.metadata,
                       allowed_tools=skill.allowed_tools, files=skill.files, text=skill_format.render(skill), hints=skill_format.hints(skill), versions=versions)


def _own(conn: Any, principal: Principal, skill_id: uuid.UUID, expected_revision: int | None) -> dict[str, Any]:
    """The skill, if it is managed here and nobody changed it since it was loaded."""
    row = _row(conn, principal, skill_id)
    if row["plugin"]:
        raise LunaError(ErrorCode.CONFLICT, f"This skill belongs to the plugin “{row['plugin']}”. Change it there.")
    if row["revision"] != expected_revision:
        raise LunaError(ErrorCode.CONFLICT, "Someone changed this skill in the meantime. Reload to see their version.")
    return row


def free_name(conn: Any, tenant_id: str, name: str, skill_id: uuid.UUID | None = None) -> None:
    taken = "There is already a skill with this name." if conn.execute(
        "SELECT 1 FROM skills WHERE tenant_id = %s AND name = %s AND id IS DISTINCT FROM %s::uuid", (tenant_id, name, skill_id)).fetchone() else (
        "A built-in skill has this name. Choose another." if name in {b.name for b in built_in()} else None)
    if taken:
        raise LunaError(ErrorCode.CONFLICT, taken, details={"fields": [{"field": "name", "message": taken}]})


def room(conn: Any, tenant_id: str, *, adding: bool, enabling: bool) -> None:
    count = conn.execute("SELECT count(*) AS n, count(*) FILTER (WHERE s.enabled AND coalesce(p.enabled, true)) AS live FROM skills s"
                         " LEFT JOIN plugins p ON p.id = s.plugin_id WHERE s.tenant_id = %s", (tenant_id,)).fetchone()
    if adding and count["n"] >= guidance.MAX_SKILLS:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Your organization can keep {guidance.MAX_SKILLS} skills. Delete one first.")
    if enabling and count["live"] >= guidance.MAX_ENABLED_SKILLS:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Up to {guidance.MAX_ENABLED_SKILLS} skills can be on at once. Turn one off first.")


def insert(conn: Any, principal: Principal, skill: Skill, plugin_id: uuid.UUID | None = None) -> uuid.UUID:
    free_name(conn, principal.tenant_id, skill.name)
    row = conn.execute("INSERT INTO skills (tenant_id, plugin_id, name, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
                       (principal.tenant_id, plugin_id, skill.name, principal.user_id)).fetchone()
    guidance.add_version(conn, principal.tenant_id, row["id"], 1, skill, principal.user_id)
    return row["id"]


def next_version(conn: Any, principal: Principal, skill_id: uuid.UUID, skill: Skill) -> int:
    free_name(conn, principal.tenant_id, skill.name, skill_id)
    number = conn.execute("UPDATE skills SET name = %s, version = version + 1, revision = revision + 1, updated_at = now() WHERE id = %s AND tenant_id = %s RETURNING version",
                          (skill.name, skill_id, principal.tenant_id)).fetchone()["version"]
    guidance.add_version(conn, principal.tenant_id, skill_id, number, skill, principal.user_id)
    return number


def _from_form(body: SkillCreate, kept: Skill | None = None) -> Skill:
    """Through the same reader as an uploaded skill, so the same rules hold. What the form does not show is kept."""
    fields = {"name": body.name.strip(), "description": " ".join(body.description.split()), "body": body.instructions}
    skill = replace(kept, **fields) if kept else Skill(**fields)
    return skill_format.parse(skill_format.render(skill), files=skill.files)


def _save_new(principal: Principal, skill: Skill) -> SkillDetail:
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        room(conn, principal.tenant_id, adding=True, enabling=True)
        id_ = insert(conn, principal, skill)
        audit(conn, principal.tenant_id, principal.user_id, "skill.added", "skill", id_, {"name": skill.name, "digest": guidance.digest(skill)})
        return _detail(conn, principal, id_)


def _save_next(principal: Principal, skill_id: uuid.UUID, expected_revision: int | None, change: Any) -> SkillDetail:
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        old = Skill(**_own(conn, principal, skill_id, expected_revision)["content"])
        skill = change(old)
        if skill != old:
            number = next_version(conn, principal, skill_id, skill)
            audit(conn, principal.tenant_id, principal.user_id, "skill.changed", "skill", skill_id, {"name": skill.name, "version": number, "digest": guidance.digest(skill)})
        return _detail(conn, principal, skill_id)


@router.get("")
def list_skills(principal: Current) -> SkillList:
    with tx() as conn:
        rows = conn.execute(SELECT + " ORDER BY s.name", (principal.tenant_id,)).fetchall()
    return SkillList(items=[SkillSummary(**_summary(r)) for r in rows], built_in=built_in(), max_skills=guidance.MAX_SKILLS,
                     max_enabled=guidance.MAX_ENABLED_SKILLS, starter=skill_format.STARTER)


@router.post("", status_code=201)
def create_skill(body: SkillCreate, principal: Current) -> SkillDetail:
    require(principal, *CONFIGURE)
    return _save_new(principal, _from_form(body))


@router.post("/import", status_code=201)
def import_skill(body: SkillImport, principal: Current) -> SkillDetail:
    """Add a SKILL.md or a zipped skill folder in the Agent Skills format. Scripts are refused and links are never opened."""
    require(principal, *CONFIGURE)
    if (body.skill_md is None) == (body.zip_base64 is None):
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Send either the text of a SKILL.md or a zip file.")
    if body.zip_base64 is not None:
        try:
            skill = skill_format.read_zip(base64.b64decode(body.zip_base64, validate=True))
        except binascii.Error:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "This zip did not arrive in one piece. Upload it again.") from None
    else:
        skill = skill_format.parse(body.skill_md or "")
    if body.replaces:
        return _save_next(principal, body.replaces, body.expected_revision, lambda _old: skill)
    return _save_new(principal, skill)


@router.get("/{skill_id}")
def get_skill(skill_id: uuid.UUID, principal: Current) -> SkillDetail:
    with tx() as conn:
        return _detail(conn, principal, skill_id)


@router.put("/{skill_id}")
def edit_skill(skill_id: uuid.UUID, body: SkillEdit, principal: Current) -> SkillDetail:
    """Save the next version. Earlier plans keep naming the version they were given."""
    require(principal, *CONFIGURE)
    return _save_next(principal, skill_id, body.expected_revision, lambda old: _from_form(body, old))


@router.put("/{skill_id}/enabled")
def switch_skill(skill_id: uuid.UUID, body: Switch, principal: Current) -> SkillDetail:
    require(principal, *CONFIGURE)
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        row = _own(conn, principal, skill_id, body.expected_revision)
        if row["enabled"] != body.enabled:
            room(conn, principal.tenant_id, adding=False, enabling=body.enabled)
            conn.execute("UPDATE skills SET enabled = %s, revision = revision + 1, updated_at = now() WHERE id = %s", (body.enabled, skill_id))
            audit(conn, principal.tenant_id, principal.user_id, "skill.enabled" if body.enabled else "skill.disabled", "skill", skill_id, {"name": row["name"]})
        return _detail(conn, principal, skill_id)


@router.delete("/{skill_id}", status_code=204)
def delete_skill(skill_id: uuid.UUID, principal: Current, expected_revision: int = Query()) -> None:
    require(principal, *CONFIGURE)
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        row = _own(conn, principal, skill_id, expected_revision)
        conn.execute("DELETE FROM skills WHERE id = %s AND tenant_id = %s", (skill_id, principal.tenant_id))
        audit(conn, principal.tenant_id, principal.user_id, "skill.deleted", "skill", skill_id, {"name": row["name"]})


@router.get("/{skill_id}/export", response_class=Response, responses={200: {"content": {"application/zip": {}}}})
def export_skill(skill_id: uuid.UUID, principal: Current) -> Response:
    """The skill folder as a zip that other Agent Skills tools can read."""
    with tx() as conn:
        skill = Skill(**_row(conn, principal, skill_id)["content"])
    return attachment(skill_format.write_zip(skill), "application/zip", f"{skill.name}.zip")


def attachment(data: bytes, media_type: str, filename: str) -> Response:
    return Response(data, media_type=media_type, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Content-Security-Policy": "sandbox"})
