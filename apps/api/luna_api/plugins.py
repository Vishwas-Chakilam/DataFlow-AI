"""Plugins: one manifest with a skill, preset options and an optional workflow. An admin installs it; nothing in it runs."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from luna_domain import plugin_format
from luna_domain.contracts import Limits, Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY, CompileContext, compile_graph
from luna_domain.plugin_format import MAX_MANIFEST_BYTES, OPTIONS, Plugin
from luna_platform import guidance
from luna_platform.db import audit, tx

from .auth import CONFIGURE, Current, Principal, require
from .queries import one, tenant_policy
from .skills import Switch, attachment, insert, next_version, room

router = APIRouter(prefix="/api/v1/plugins")
SELECT = """SELECT p.*, u.display_name AS installed_by_name, s.id AS skill_id FROM plugins p JOIN users u ON u.id = p.installed_by
              LEFT JOIN skills s ON s.tenant_id = p.tenant_id AND s.plugin_id = p.id WHERE p.tenant_id = %s"""


class PresetView(BaseModel):
    stage: str
    stage_title: str
    option: str
    value: Any


class PluginSummary(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    version: str
    publisher: str | None = Field(description="Written in the manifest and not verified")
    enabled: bool
    revision: int
    skill_id: uuid.UUID | None
    presets: list[PresetView]
    template_id: uuid.UUID | None = Field(description="The workflow it published. It stays when the plugin is removed")
    installed_by: str
    updated_at: datetime


class PluginDetail(PluginSummary):
    manifest: str = Field(description="The manifest as YAML")
    digest: str


class PresetOption(BaseModel):
    stage: str
    option: str
    rule: str


class PluginList(BaseModel):
    items: list[PluginSummary]
    max_plugins: int
    starter: str = Field(description="An example manifest to start from")
    options: list[PresetOption] = Field(description="Everything a preset may set")


class PluginInstall(Strict):
    manifest: str = Field(max_length=MAX_MANIFEST_BYTES, description="The manifest, in YAML or JSON")
    replaces: uuid.UUID | None = Field(None, description="Update this plugin. The name must stay the same")
    expected_revision: int | None = None


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    manifest = row["manifest"]
    presets = [p | {"stage_title": REGISTRY[p["stage"]].title} for p in manifest.get("presets", [])]
    return row | {"installed_by": row["installed_by_name"], "presets": presets} | {k: manifest.get(k) for k in ("description", "version", "publisher")}


def _row(conn: Any, principal: Principal, plugin_id: uuid.UUID, expected_revision: int | None = None) -> dict[str, Any]:
    row = one(conn.execute(SELECT + " AND p.id = %s", (principal.tenant_id, plugin_id)).fetchone(), "plugin")
    if expected_revision is not None and row["revision"] != expected_revision:
        raise LunaError(ErrorCode.CONFLICT, "Someone changed this plugin in the meantime. Reload to see their version.")
    return row


def _detail(conn: Any, principal: Principal, plugin_id: uuid.UUID) -> PluginDetail:
    row = _row(conn, principal, plugin_id)
    return PluginDetail(**(_summary(row) | {"manifest": plugin_format.render(Plugin.model_validate(row["manifest"]))}))


def _no_clash(conn: Any, principal: Principal, plugin: Plugin, plugin_id: uuid.UUID | None) -> None:
    found = guidance.clashes(plugin.presets, guidance.enabled_presets(conn, principal.tenant_id, without=plugin_id))
    if found:
        first = found[0]
        raise LunaError(ErrorCode.CONFLICT, f"The plugin “{first['plugin']}” already sets “{first['option']}” to something else. Turn one of them off.", details={"clashes": found})


def _publish(conn: Any, principal: Principal, plugin: Plugin) -> uuid.UUID | None:
    """The workflow of a plugin becomes an ordinary published workflow, after the same checks."""
    if plugin.workflow is None:
        return None
    result = compile_graph(plugin.workflow.graph, CompileContext(policy=tenant_policy(conn, principal.tenant_id), limits=Limits()))
    problems = [d for d in result.diagnostics if d.severity == "error" and d.code not in ("NO_PREDICTION_CONTRACT", "GROUP_REQUIRED")]
    if problems:
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"The workflow in this plugin does not pass the checks. {problems[0].message}",
                        details={"fields": [{"field": "workflow", "message": d.message} for d in problems[:20]]})
    graph = result.plan.graph if result.plan else plugin.workflow.graph
    body = Jsonb(graph.model_dump(mode="json"))
    template = conn.execute("INSERT INTO workflow_templates (tenant_id, name, draft_graph, created_by) VALUES (%s, %s, %s, %s) RETURNING id",
                            (principal.tenant_id, plugin.workflow.name, body, principal.user_id)).fetchone()["id"]
    conn.execute("INSERT INTO plan_revisions (tenant_id, source, template_id, number, graph, digest, created_by) VALUES (%s, 'template', %s, 1, %s, %s, %s)",
                 (principal.tenant_id, template, body, graph.digest(), principal.user_id))
    audit(conn, principal.tenant_id, principal.user_id, "template.publish", "template", template, {"digest": graph.digest(), "plugin": plugin.name})
    return template


@router.get("")
def list_plugins(principal: Current) -> PluginList:
    with tx() as conn:
        rows = conn.execute(SELECT + " ORDER BY p.name", (principal.tenant_id,)).fetchall()
    rules = {0: "Any value the stage accepts", 1: "Only higher than the built-in value", -1: "Only lower than the built-in value"}
    return PluginList(items=[PluginSummary(**_summary(r)) for r in rows], max_plugins=guidance.MAX_PLUGINS, starter=plugin_format.STARTER,
                      options=[PresetOption(stage=stage, option=option, rule=rules[sign]) for (stage, option), sign in OPTIONS.items()])


@router.post("", status_code=201)
def install_plugin(body: PluginInstall, principal: Current) -> PluginDetail:
    """Install a manifest, or update the plugin it replaces. It is switched on right away."""
    require(principal, *CONFIGURE)
    plugin = plugin_format.parse(body.manifest.encode())
    skill, tenant = plugin.parsed_skill(), principal.tenant_id
    digest = hashlib.sha256(plugin_format.digest_text(plugin).encode()).hexdigest()
    with tx() as conn:
        guidance.lock(conn, tenant)
        old = _row(conn, principal, body.replaces, body.expected_revision or 0) if body.replaces else None
        same_name = conn.execute("SELECT id FROM plugins WHERE tenant_id = %s AND name = %s", (tenant, plugin.name)).fetchone()
        if old and old["name"] != plugin.name:
            raise LunaError(ErrorCode.CONFLICT, f"This manifest is for “{plugin.name}”, not for “{old['name']}”.")
        if same_name and not old:
            raise LunaError(ErrorCode.CONFLICT, "This plugin is already installed. Open it to update it.")
        if not old and conn.execute("SELECT count(*) AS n FROM plugins WHERE tenant_id = %s", (tenant,)).fetchone()["n"] >= guidance.MAX_PLUGINS:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Your organization can have {guidance.MAX_PLUGINS} plugins. Remove one first.")
        if not old or old["enabled"]:
            _no_clash(conn, principal, plugin, old["id"] if old else None)
        manifest = Jsonb(plugin.model_dump(mode="json"))
        if old:
            unchanged = plugin.workflow is None or plugin.workflow.model_dump(mode="json") == old["manifest"].get("workflow")
            template = old["template_id"] if unchanged else _publish(conn, principal, plugin)
            plugin_id = old["id"]
            conn.execute("UPDATE plugins SET manifest = %s, digest = %s, template_id = %s, revision = revision + 1, updated_at = now(), installed_by = %s WHERE id = %s",
                         (manifest, digest, template, principal.user_id, plugin_id))
        else:
            plugin_id = conn.execute("INSERT INTO plugins (tenant_id, name, manifest, digest, template_id, installed_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                                     (tenant, plugin.name, manifest, digest, _publish(conn, principal, plugin), principal.user_id)).fetchone()["id"]
        has = old["skill_id"] if old else None
        if skill and has:
            next_version(conn, principal, has, skill)
        elif skill:
            room(conn, tenant, adding=True, enabling=not old or old["enabled"])
            insert(conn, principal, skill, plugin_id)
        elif has:
            conn.execute("DELETE FROM skills WHERE id = %s AND tenant_id = %s", (has, tenant))
        audit(conn, tenant, principal.user_id, "plugin.updated" if old else "plugin.installed", "plugin", plugin_id, {"name": plugin.name, "version": plugin.version, "digest": digest})
        return _detail(conn, principal, plugin_id)


@router.get("/{plugin_id}")
def get_plugin(plugin_id: uuid.UUID, principal: Current) -> PluginDetail:
    with tx() as conn:
        return _detail(conn, principal, plugin_id)


@router.put("/{plugin_id}/enabled")
def switch_plugin(plugin_id: uuid.UUID, body: Switch, principal: Current) -> PluginDetail:
    require(principal, *CONFIGURE)
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        row = _row(conn, principal, plugin_id, body.expected_revision)
        if row["enabled"] != body.enabled:
            if body.enabled:
                _no_clash(conn, principal, Plugin.model_validate(row["manifest"]), plugin_id)
                room(conn, principal.tenant_id, adding=False, enabling=row["skill_id"] is not None)
            conn.execute("UPDATE plugins SET enabled = %s, revision = revision + 1, updated_at = now() WHERE id = %s", (body.enabled, plugin_id))
            audit(conn, principal.tenant_id, principal.user_id, "plugin.enabled" if body.enabled else "plugin.disabled", "plugin", plugin_id, {"name": row["name"]})
        return _detail(conn, principal, plugin_id)


@router.delete("/{plugin_id}", status_code=204)
def remove_plugin(plugin_id: uuid.UUID, principal: Current, expected_revision: int = Query()) -> None:
    """Remove a plugin and its skill. A workflow it published stays."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        guidance.lock(conn, principal.tenant_id)
        row = _row(conn, principal, plugin_id, expected_revision)
        conn.execute("DELETE FROM plugins WHERE id = %s AND tenant_id = %s", (plugin_id, principal.tenant_id))
        audit(conn, principal.tenant_id, principal.user_id, "plugin.removed", "plugin", plugin_id, {"name": row["name"]})


@router.get("/{plugin_id}/export", response_class=Response, responses={200: {"content": {"application/yaml": {}}}})
def export_plugin(plugin_id: uuid.UUID, principal: Current) -> Response:
    with tx() as conn:
        plugin = Plugin.model_validate(_row(conn, principal, plugin_id)["manifest"])
    return attachment(plugin_format.render(plugin).encode(), "application/yaml", f"{plugin.name}.yaml")
