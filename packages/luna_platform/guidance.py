"""An organization's own skills and plugins in PostgreSQL, shared by the API and the worker."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from luna_domain.plugin_format import Preset
from luna_domain.skill_format import Skill

from .db import Row

Id = UUID | str
MAX_SKILLS, MAX_PLUGINS = 50, 20  # stored by one organization
MAX_ENABLED_SKILLS = 10  # offered to a plan at once


def digest(skill: Skill) -> str:
    return hashlib.sha256(json.dumps(asdict(skill), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def lock(conn: Connection[Row], tenant_id: Id) -> None:
    """One change to an organization's skills and plugins at a time, so limits and conflicts are checked on settled data."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('guidance:' || %s::text, 0))", (str(tenant_id),))


def add_version(conn: Connection[Row], tenant_id: Id, skill_id: Id, number: int, skill: Skill, user_id: Id) -> None:
    conn.execute("INSERT INTO skill_versions (tenant_id, skill_id, number, content, digest, created_by) VALUES (%s, %s, %s, %s, %s, %s)",
                 (tenant_id, skill_id, number, Jsonb(asdict(skill)), digest(skill), user_id))


def enabled_skills(conn: Connection[Row], tenant_id: Id, chosen: list[Id] | None = None) -> list[tuple[int, Skill]]:
    """(version, skill) for each own skill that is switched on, by name. `chosen` narrows it down to those picked for a run."""
    rows = conn.execute(
        "SELECT v.number, v.content FROM skills s JOIN skill_versions v ON v.tenant_id = s.tenant_id AND v.skill_id = s.id AND v.number = s.version"
        " LEFT JOIN plugins p ON p.tenant_id = s.tenant_id AND p.id = s.plugin_id"
        " WHERE s.tenant_id = %s AND s.enabled AND coalesce(p.enabled, true)"
        " AND (%s::uuid[] IS NULL OR s.id = ANY(%s::uuid[])) ORDER BY s.name LIMIT %s", (tenant_id, chosen, chosen, MAX_ENABLED_SKILLS)).fetchall()
    return [(r["number"], Skill(**r["content"])) for r in rows]


def enabled_presets(conn: Connection[Row], tenant_id: Id, without: Id | None = None) -> list[tuple[str, Preset]]:
    """(plugin name, preset) for each plugin that is switched on, by name."""
    rows = conn.execute("SELECT name, manifest FROM plugins WHERE tenant_id = %s AND enabled AND id IS DISTINCT FROM %s::uuid ORDER BY name", (tenant_id, without)).fetchall()
    return [(r["name"], Preset.model_validate(p)) for r in rows for p in r["manifest"].get("presets", [])]


def clashes(presets: list[Preset], others: list[tuple[str, Preset]]) -> list[dict[str, Any]]:
    """Options another plugin already sets to a different value."""
    return [{"plugin": name, "stage": o.stage, "option": o.option}
            for name, o in others for p in presets if (p.stage, p.option) == (o.stage, o.option) and p.value != o.value]
