"""Memory, skills and plugins through the real API with real sessions, against a real PostgreSQL."""

from __future__ import annotations

import base64
import io
import uuid
import zipfile
from types import SimpleNamespace

import pytest
from memory_fakes import stored_profile
from psycopg.types.json import Jsonb

from luna_domain.contracts import Role
from luna_platform import stores
from luna_platform.db import tx
from luna_platform.settings import settings

SKILL = {"name": "late-payments", "description": "Checks invoices. Use when a file has one row per invoice.", "instructions": "1. Look at the due date."}
NOTE = {"topic": "meaning", "text": "A blank discount means zero.", "why": "Averages come out too high."}
PLUGIN = """format: luna-plugin/1
name: careful
version: "1"
description: Stricter defaults.
presets:
  - {stage: missing, option: max_missing_fraction, value: 0.2}
skill: |
  ---
  name: careful-steps
  description: Our careful steps. Use when a file is new.
  ---
  1. Look twice.
"""
QDRANT = {"kind": "qdrant", "url": "http://10.0.0.9:6333"}
NOWHERE = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def client_for(database):
    """client_for(org, role): somebody signed in with that role. `call` returns the body and checks the status."""
    from fastapi.testclient import TestClient

    from luna_api.auth import cookie_name, digest, load_principal, open_session
    from luna_api.main import app

    def signed_in(org, role):
        with tx() as conn:
            user = conn.execute("INSERT INTO users (issuer, subject, display_name) VALUES (%s, %s, 'Test person') RETURNING id", (settings().auth_mode, uuid.uuid4().hex)).fetchone()["id"]
            conn.execute("INSERT INTO memberships (tenant_id, user_id, role) VALUES (%s, %s, %s)", (org.id, user, role))
            token = open_session(conn, str(org.id), str(user), 1)
        principal = load_principal(digest(token))
        http = TestClient(app, cookies={cookie_name(): token}, headers={"X-CSRF-Token": principal.csrf_token})

        def call(method, path, body=None, status=200):
            answer = http.request(method, f"/api/v1{path}", json=body)
            assert answer.status_code == status, (method, path, answer.status_code, answer.text)
            return answer.json() if answer.content and "json" in answer.headers["content-type"] else answer.content

        return SimpleNamespace(call=call, http=http, user=user)

    return signed_in


ADMIN_ONLY = [
    ("PUT", "/memory/settings", {"enabled": True, "expected_revision": 0}), ("GET", "/memory/stores", None), ("POST", "/memory/stores/statement", QDRANT),
    ("POST", "/memory/stores", QDRANT | {"agreed": "x"}), ("PUT", "/memory/stores/{id}/key", {"api_key": "x"}), ("POST", "/memory/stores/{id}/stop", None),
    ("POST", "/memory/stores/{id}/abandon", None),
    ("POST", "/skills", SKILL), ("POST", "/skills/import", {"skill_md": "x"}), ("PUT", "/skills/{id}", SKILL | {"expected_revision": 1}),
    ("PUT", "/skills/{id}/enabled", {"enabled": False, "expected_revision": 1}), ("DELETE", "/skills/{id}?expected_revision=1", None),
    ("POST", "/plugins", {"manifest": PLUGIN}), ("PUT", "/plugins/{id}/enabled", {"enabled": False, "expected_revision": 1}), ("DELETE", "/plugins/{id}?expected_revision=1", None),
]
EVERYBODY = [
    ("GET", "/memory/settings"), ("GET", "/projects/{project}/memories"), ("GET", "/projects/{project}/memories/search?q=x"), ("GET", "/memories/{id}"), ("GET", "/runs/{id}/memories"),
    ("GET", "/skills"), ("GET", "/skills/{id}"), ("GET", "/skills/{id}/export"), ("GET", "/plugins"), ("GET", "/plugins/{id}"), ("GET", "/plugins/{id}/export"),
]
EDITORS = [("POST", "/projects/{project}/memories", NOTE), ("PUT", "/memories/{id}", {"text": "x", "expected_revision": 1}), ("DELETE", "/memories/{id}", None)]
BUILDERS = [("POST", "/projects/{project}/memories/clear", None)]


def test_every_route_is_in_the_lists_above(database):
    from luna_api import memory, plugins, skills

    listed = {(m, p.split("?")[0]) for m, p, *_ in [*ADMIN_ONLY, *EVERYBODY, *EDITORS, *BUILDERS]}

    def plain(path):
        path = path.removeprefix("/api/v1").replace("{project_id}", "{project}")
        for name in ("memory_id", "run_id", "store_id", "skill_id", "plugin_id"):
            path = path.replace(f"{{{name}}}", "{id}")
        return path

    assert {(m, plain(r.path)) for part in (memory, skills, plugins) for r in part.router.routes for m in r.methods} == listed


@pytest.mark.parametrize("role", list(Role))
def test_what_each_role_may_do(world, client_for, role, monkeypatch):
    from luna_platform import memory as store

    monkeypatch.setattr(store.ask, "__defaults__", (0.05,))
    who, project = client_for(world.home, role), world.home.project

    def status(method, path, body=None):
        return who.http.request(method, "/api/v1" + path.format(id=NOWHERE, project=project), json=body).status_code

    for method, path, body in ADMIN_ONLY:
        assert (status(method, path, body) == 403) == (role != Role.ADMIN), path
    for method, path in EVERYBODY:
        assert status(method, path) in (200, 404), path
    for method, path, body in EDITORS:
        assert (status(method, path, body) == 403) == (role == Role.VIEWER), path
    for method, path, body in BUILDERS:
        assert (status(method, path, body) == 403) == (role not in (Role.DEVELOPER, Role.ADMIN)), path


def test_another_organization_sees_nothing(world, client_for):
    ours, theirs = client_for(world.home, "admin"), client_for(world.foreign, "admin")
    note = ours.call("POST", f"/projects/{world.home.project}/memories", NOTE, 201)["id"]
    skill = ours.call("POST", "/skills", SKILL, 201)["id"]
    plugin = ours.call("POST", "/plugins", {"manifest": PLUGIN}, 201)["id"]
    agreed = ours.call("POST", "/memory/stores/statement", QDRANT)["statement"]
    store = ours.call("POST", "/memory/stores", QDRANT | {"agreed": agreed, "api_key": "k"}, 202)[0]["id"]
    run = world.run(world.home, world.dataset(world.home))
    for method, path, body in [
        ("GET", f"/projects/{world.home.project}/memories", None), ("GET", f"/projects/{world.home.project}/memories/search?q=x", None),
        ("POST", f"/projects/{world.home.project}/memories", NOTE), ("POST", f"/projects/{world.home.project}/memories/clear", None),
        ("GET", f"/memories/{note}", None), ("PUT", f"/memories/{note}", {"text": "x", "expected_revision": 1}), ("DELETE", f"/memories/{note}", None),
        ("GET", f"/runs/{run}/memories", None), ("GET", f"/skills/{skill}", None), ("PUT", f"/skills/{skill}", SKILL | {"expected_revision": 1}),
        ("PUT", f"/skills/{skill}/enabled", {"enabled": False, "expected_revision": 1}), ("DELETE", f"/skills/{skill}?expected_revision=1", None),
        ("GET", f"/skills/{skill}/export", None), ("GET", f"/plugins/{plugin}", None), ("GET", f"/plugins/{plugin}/export", None),
        ("PUT", f"/plugins/{plugin}/enabled", {"enabled": False, "expected_revision": 1}), ("DELETE", f"/plugins/{plugin}?expected_revision=1", None),
        ("PUT", f"/memory/stores/{store}/key", {"api_key": "x"}), ("POST", f"/memory/stores/{store}/stop", None), ("POST", f"/memory/stores/{store}/abandon", None),
        ("POST", "/skills/import", {"skill_md": "---\nname: a\ndescription: b\n---\nc", "replaces": skill, "expected_revision": 1}),
        ("POST", "/plugins", {"manifest": PLUGIN, "replaces": plugin, "expected_revision": 1}),
    ]:
        theirs.call(method, path, body, 404)
    assert theirs.call("GET", "/skills")["items"] == theirs.call("GET", "/plugins")["items"] == theirs.call("GET", "/memory/stores") == []
    theirs.call("POST", f"/projects/{world.foreign.project}/memories", NOTE | {"run_id": str(run)}, 404)


def test_notes_are_listed_searched_corrected_and_deleted(world, client_for, memory_service):
    analyst, path = client_for(world.home, "analyst"), f"/projects/{world.home.project}/memories"
    first = analyst.call("POST", path, NOTE, 201)
    analyst.call("POST", path, NOTE | {"text": "We report by month.", "topic": "preference"}, 201)
    assert (first["text"], first["topic_label"], first["author"], first["runs"], first["was"]) == (NOTE["text"], "What something means", "Test person", 0, None)
    page = analyst.call("GET", f"{path}?limit=1")
    assert page["total"] == 2 and [m["text"] for m in page["items"]] == ["We report by month."]
    assert [m["id"] for m in analyst.call("GET", f"{path}?limit=1&before={page['next_before']}")["items"]] == [first["id"]]
    assert analyst.call("GET", f"{path}?kind=check")["items"] == []
    found = analyst.call("GET", f"{path}/search?q=blank discount")
    assert found["by_meaning"] and found["searched_with"] == "builtin" and [m["id"] for m in found["items"]] == [first["id"]]
    problem = analyst.call("PUT", f"/memories/{first['id']}", {"text": "Mail person@example.test", "expected_revision": 1}, 422)
    assert problem["details"]["fields"][0]["field"] == "text"
    assert analyst.call("PUT", f"/memories/{first['id']}", {"text": "Blank means none.", "expected_revision": 1})["revision"] == 2
    analyst.call("PUT", f"/memories/{first['id']}", {"text": "Other.", "expected_revision": 1}, 409)
    analyst.call("DELETE", f"/memories/{first['id']}", None, 204)
    analyst.call("GET", f"/memories/{first['id']}", None, 404)
    analyst.call("POST", path, NOTE | {"text": "x\u202ey"}, 422)
    with tx() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_events WHERE tenant_id = %s ORDER BY id", (world.home.id,)).fetchall()]
    assert [a for a in actions if a.startswith("memory.")] == ["memory.noted", "memory.noted", "memory.corrected", "memory.deleted"]


def test_a_note_may_not_quote_a_file_and_says_which_one_it_is_about(world, client_for, monkeypatch):
    data, plain = world.dataset(world.home), world.dataset(world.home)
    run = world.run(world.home, data)
    label = stored_profile(monkeypatch, world.home, run)
    analyst, path = client_for(world.home, "analyst"), f"/projects/{world.home.project}/memories"
    for about in ({"run_id": str(run)}, {"dataset_version_id": str(data)}, {}):
        assert label not in str(analyst.call("POST", path, NOTE | {"text": f"Skip {label} rows."} | about, 422))
    of_run = analyst.call("POST", path, NOTE | {"run_id": str(run)}, 201)["id"]
    of_file = analyst.call("POST", path, NOTE | {"text": "Of the file.", "dataset_version_id": str(data)}, 201)["id"]
    free = analyst.call("POST", path, NOTE | {"text": "Of the project."}, 201)["id"]
    sources = {i: [(s["run_id"], s["dataset_version"]) for s in analyst.call("GET", f"/memories/{i}")["learned_from"]] for i in (of_run, of_file, free)}
    assert sources == {of_run: [(str(run), 1)], of_file: [(None, 1)], free: []}
    for id_ in sources:  # a source without a run is no obstacle, and no kind of note escapes the check
        analyst.call("PUT", f"/memories/{id_}", {"text": f"Skip {label}.", "expected_revision": 1}, 422)
        assert analyst.call("PUT", f"/memories/{id_}", {"text": f"Better words {id_[:4]}x.", "expected_revision": 1})["revision"] == 2
    analyst.call("POST", path, NOTE | {"text": "x", "dataset_version_id": str(world.dataset(world.foreign))}, 404)
    analyst.call("POST", path, NOTE | {"text": "x", "dataset_version_id": str(world.dataset(world.home, world.home.other_project))}, 404)
    with tx() as conn:
        conn.execute("UPDATE dataset_versions SET status = 'deleted' WHERE id = %s", (plain,))
    analyst.call("POST", path, NOTE | {"text": "x", "dataset_version_id": str(plain)}, 404)


def test_leaving_a_store_deletes_no_memory_and_says_so(world, client_for):
    admin, viewer = client_for(world.home, "admin"), client_for(world.home, "viewer")
    agreed = admin.call("POST", "/memory/stores/statement", QDRANT)["statement"]
    store = admin.call("POST", "/memory/stores", QDRANT | {"agreed": agreed}, 202)[0]["id"]
    with tx() as conn:
        conn.execute("UPDATE memory_stores SET status = 'active', holds = 7 WHERE id = %s", (store,))
        conn.execute("INSERT INTO memory_sync (store_id, memory_id) VALUES (%s, %s)", (store, uuid.uuid4()))  # one deleted memory
    said = viewer.call("GET", "/memory/settings")
    assert (said["not_yet_removed"], said["store_emptying"]) == (1, False)
    admin.call("POST", f"/memory/stores/{store}/stop", None, 202)
    said = viewer.call("GET", "/memory/settings")
    assert (said["not_yet_removed"], said["store_emptying"]) == (0, True)


def test_a_run_shows_which_skills_it_was_limited_to(world, client_for):
    run, skill = world.run(world.home, world.dataset(world.home)), uuid.uuid4()
    viewer = client_for(world.home, "viewer")
    assert viewer.call("GET", f"/runs/{run}")["skills"] is None
    with tx() as conn:
        conn.execute("UPDATE runs SET skills = %s WHERE id = %s", ([skill], run))
    assert viewer.call("GET", f"/runs/{run}")["skills"] == [str(skill)]


def test_where_a_memory_was_used_and_clearing_a_project(world, client_for):
    builder = client_for(world.home, "developer")
    path = f"/projects/{world.home.project}/memories"
    ids = [builder.call("POST", path, NOTE | {"text": t}, 201)["id"] for t in ("One thing.", "Another thing.")]
    kept = builder.call("POST", f"/projects/{world.home.other_project}/memories", NOTE, 201)["id"]
    run = world.run(world.home, world.dataset(world.home))
    with tx() as conn:
        conn.execute("UPDATE plan_revisions SET memories = %s WHERE run_id = %s", (Jsonb([{"ref": "m1", "id": ids[0], "used": True}, {"ref": "m2", "id": ids[1], "used": False}]), run))
    assert [(u["run_id"], u["used"]) for u in builder.call("GET", f"/memories/{ids[0]}")["used_in"]] == [(str(run), True)]
    assert [(m["id"], m["used"]) for m in builder.call("GET", f"/runs/{run}/memories")] == [(ids[0], True), (ids[1], False)]
    assert builder.call("POST", f"{path}/clear") == {"deleted": 2}
    assert builder.call("GET", path)["total"] == 0 and builder.call("GET", f"/memories/{kept}") and builder.call("GET", f"/runs/{run}/memories") == []


def test_an_admin_switches_memory_off_for_everybody(world, client_for):
    admin, analyst = client_for(world.home, "admin"), client_for(world.home, "analyst")
    off = admin.call("PUT", "/memory/settings", {"enabled": False, "expected_revision": 0})
    assert not off["enabled"] and off["revision"] == 1
    admin.call("PUT", "/memory/settings", {"enabled": True, "expected_revision": 0}, 409)
    analyst.call("POST", f"/projects/{world.home.project}/memories", NOTE, 403)
    assert admin.call("PUT", "/memory/settings", {"enabled": True, "expected_revision": 1})["enabled"]
    analyst.call("POST", f"/projects/{world.home.project}/memories", NOTE, 201)


def test_adding_a_store_needs_the_statement_and_never_shows_the_key(world, client_for):
    admin, viewer = client_for(world.home, "admin"), client_for(world.home, "viewer")
    said = admin.call("POST", "/memory/stores/statement", QDRANT)
    assert (said["host"], said["port"], said["encrypted"]) == ("10.0.0.9", 6333, False) and "384 numbers" in said["statement"]
    body = QDRANT | {"api_key": "key-nobody-may-see", "agreed": said["statement"]}
    assert admin.call("POST", "/memory/stores", body | {"agreed": "ok"}, 422)["details"]["fields"][0]["field"] == "agreed"
    assert admin.call("POST", "/memory/stores", body | {"url": "http://other:6333"}, 422)["details"]["fields"][0]["field"] == "agreed"
    for url in ("http://localhost:6333", "http://169.254.169.254", "http://postgres:5432", "http://127.0.0.1:1"):
        admin.call("POST", "/memory/stores/statement", QDRANT | {"url": url}, 403)
    admin.call("POST", "/memory/stores/statement", {"kind": "pinecone", "url": "https://example.test"}, 422)
    (view,) = admin.call("POST", "/memory/stores", body, 202)
    assert view["status"] == "indexing" and view["has_key"] and view["statement"] == said["statement"] == stores.statement("qdrant", "10.0.0.9")
    admin.call("PUT", f"/memory/stores/{view['id']}/key", {"api_key": "key-nobody-may-see-2"})
    everything = str(admin.call("GET", "/memory/stores")) + str(admin.call("GET", "/audit")) + str(viewer.call("GET", "/memory/settings"))
    assert "nobody-may-see" not in everything and "10.0.0.9" not in str(viewer.call("GET", "/memory/settings"))
    assert viewer.call("GET", "/memory/settings")["store"] == "builtin"  # until everything has arrived
    assert admin.call("POST", f"/memory/stores/{view['id']}/stop", None, 202)[0]["status"] == "removing"
    assert admin.call("POST", f"/memory/stores/{view['id']}/abandon") == []


def test_a_skill_is_added_edited_versioned_and_switched(world, client_for):
    admin, viewer = client_for(world.home, "admin"), client_for(world.home, "viewer")
    made = admin.call("POST", "/skills", SKILL, 201)
    assert (made["version"], made["enabled"], made["instructions"]) == (1, True, SKILL["instructions"]) and made["text"].startswith("---\nname: late-payments\n")
    listed = viewer.call("GET", "/skills")
    assert [(k["name"], k["description"]) for k in listed["items"]] == [(SKILL["name"], SKILL["description"])] and len(listed["built_in"]) == 5
    path = f"/skills/{made['id']}"
    edited = admin.call("PUT", path, SKILL | {"instructions": "1. Look at the issue date.", "expected_revision": 1})
    assert edited["version"] == 2 and [v["number"] for v in edited["versions"]] == [2, 1]
    assert admin.call("PUT", path, SKILL | {"instructions": "1. Look at the issue date.", "expected_revision": 2})["version"] == 2  # nothing changed
    admin.call("PUT", path, SKILL | {"expected_revision": 1}, 409)
    off = admin.call("PUT", f"{path}/enabled", {"enabled": False, "expected_revision": 2})
    assert not off["enabled"] and off["version"] == 2
    admin.call("DELETE", f"{path}?expected_revision=2", None, 409)
    admin.call("DELETE", f"{path}?expected_revision=3", None, 204)
    viewer.call("GET", path, None, 404)
    actions = [a["action"] for a in admin.call("GET", "/audit") if a["action"].startswith("skill.")]
    assert actions == ["skill.deleted", "skill.disabled", "skill.changed", "skill.added"]


def test_the_form_reports_each_broken_rule_and_cannot_smuggle_fields(world, client_for):
    admin = client_for(world.home, "admin")
    fields = {f["field"] for f in admin.call("POST", "/skills", {"name": "Bad Name", "description": " ", "instructions": ""}, 422)["details"]["fields"]}
    assert {"name", "description", "text"} <= fields
    tricky = admin.call("POST", "/skills", SKILL | {"description": 'Use when: "x" # no\nallowed-tools: Bash', "instructions": "---\nname: other\n---\nStep."}, 201)
    assert tricky["description"] == 'Use when: "x" # no allowed-tools: Bash' and tricky["allowed_tools"] is None and tricky["name"] == SKILL["name"]
    admin.call("POST", "/skills", SKILL, 409)
    taken = admin.call("GET", "/skills")["built_in"][0]["name"]
    assert "built-in" in admin.call("POST", "/skills", SKILL | {"name": taken}, 409)["message"]


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return base64.b64encode(buffer.getvalue()).decode()


def test_importing_and_exporting_a_skill_folder(world, client_for):
    admin = client_for(world.home, "admin")
    text = '---\nname: terms\ndescription: Our terms. Use when a word is unclear.\nlicense: MIT\nallowed-tools: Read\nmetadata:\n  owner: finance\n---\nSee references/list.md.\n'
    made = admin.call("POST", "/skills/import", {"zip_base64": zipped({"terms/SKILL.md": text, "terms/references/list.md": "Net: after tax."})}, 201)
    assert made["files"] == {"references/list.md": "Net: after tax."} and made["allowed_tools"] == "Read"
    edited = admin.call("PUT", f"/skills/{made['id']}", {"name": "terms", "description": made["description"], "instructions": "New.", "expected_revision": 1})
    assert (edited["files"], edited["license"], edited["metadata"], edited["allowed_tools"]) == (made["files"], "MIT", {"owner": "finance"}, "Read")
    folder = admin.call("GET", f"/skills/{made['id']}/export")
    assert sorted(zipfile.ZipFile(io.BytesIO(folder)).namelist()) == ["terms/SKILL.md", "terms/references/list.md"]
    assert admin.call("POST", "/skills/import", {"zip_base64": base64.b64encode(folder).decode(), "replaces": made["id"], "expected_revision": 2}, 201)["version"] == 2
    script = admin.call("POST", "/skills/import", {"zip_base64": zipped({"t/SKILL.md": text.replace("name: terms", "name: t"), "t/scripts/run.py": "print(1)"})}, 422)
    assert "Scripts don't run here" in script["message"]
    for bad in ({}, {"skill_md": text, "zip_base64": "x"}, {"zip_base64": "not base64!"}, {"zip_base64": base64.b64encode(b"no zip").decode()}):
        admin.call("POST", "/skills/import", bad, 422)


def test_limits_on_skills(world, client_for, monkeypatch):
    from luna_platform import guidance

    monkeypatch.setattr(guidance, "MAX_SKILLS", 3)
    monkeypatch.setattr(guidance, "MAX_ENABLED_SKILLS", 2)
    admin = client_for(world.home, "admin")
    made = [admin.call("POST", "/skills", SKILL | {"name": f"s-{i}"}, 201) for i in range(2)]
    admin.call("POST", "/skills", SKILL, 429)
    admin.call("PUT", f"/skills/{made[0]['id']}/enabled", {"enabled": False, "expected_revision": 1})
    admin.call("POST", "/skills", SKILL, 201)
    admin.call("PUT", f"/skills/{made[0]['id']}/enabled", {"enabled": True, "expected_revision": 2}, 429)
    admin.call("POST", "/skills", SKILL | {"name": "one-more"}, 429)


def test_a_plugin_is_installed_updated_switched_and_removed(world, client_for):
    admin = client_for(world.home, "admin")
    made = admin.call("POST", "/plugins", {"manifest": PLUGIN}, 201)
    assert made["enabled"] and made["presets"] == [{"stage": "missing", "stage_title": made["presets"][0]["stage_title"], "option": "max_missing_fraction", "value": 0.2}]
    (skill,) = admin.call("GET", "/skills")["items"]
    assert (skill["id"], skill["plugin"], skill["enabled"]) == (made["skill_id"], "careful", True)
    admin.call("PUT", f"/skills/{skill['id']}", SKILL | {"expected_revision": 1}, 409)
    admin.call("POST", "/plugins", {"manifest": PLUGIN}, 409)
    clash = admin.call("POST", "/plugins", {"manifest": PLUGIN.replace("name: careful\n", "name: other\n").replace("careful-steps", "o").replace("0.2", "0.1")}, 409)
    assert clash["details"]["clashes"] == [{"plugin": "careful", "stage": "missing", "option": "max_missing_fraction"}]
    newer = admin.call("POST", "/plugins", {"manifest": PLUGIN.replace('"1"', '"2"').replace("twice", "three times"), "replaces": made["id"], "expected_revision": 1}, 201)
    assert (newer["version"], newer["revision"]) == ("2", 2) and admin.call("GET", f"/skills/{skill['id']}")["version"] == 2
    admin.call("PUT", f"/plugins/{made['id']}/enabled", {"enabled": False, "expected_revision": 2})
    assert not admin.call("GET", "/skills")["items"][0]["enabled"]
    exported = admin.call("GET", f"/plugins/{made['id']}/export").decode()
    admin.call("DELETE", f"/plugins/{made['id']}?expected_revision=3", None, 204)
    assert admin.call("GET", "/skills")["items"] == []
    assert admin.call("POST", "/plugins", {"manifest": exported}, 201)["version"] == "2"
    for bad in ("run: rm -rf /", PLUGIN + "command: ls\n", "!!python/object/apply:os.system [ls]", PLUGIN.replace("0.2", "0.9"), "x"):
        admin.call("POST", "/plugins", {"manifest": bad}, 422)


def test_a_plugin_can_bring_a_workflow_that_passes_the_checks(world, client_for):
    import json

    from luna_domain.graph import GraphEdge, GraphNode, bootstrap_graph

    graph = bootstrap_graph()
    graph.nodes.append(GraphNode(id="publish", kind="publish"))
    graph.edges.append(GraphEdge(source="profile", source_port="profile", target="publish", target_port="evidence"))
    admin = client_for(world.home, "admin")
    manifest = {"format": "luna-plugin/1", "name": "flow", "version": "1", "description": "A workflow.",
                "workflow": {"name": "Monthly check", "graph": graph.model_dump(mode="json")}}
    made = admin.call("POST", "/plugins", {"manifest": json.dumps(manifest)}, 201)
    workflow = admin.call("GET", f"/templates/{made['template_id']}")
    assert workflow["name"] == "Monthly check" and len(workflow["revisions"]) == 1
    admin.call("DELETE", f"/plugins/{made['id']}?expected_revision=1", None, 204)
    assert admin.call("GET", f"/templates/{made['template_id']}")
    broken = json.loads(json.dumps(manifest)) | {"name": "broken"}
    broken["workflow"]["graph"]["edges"] = []
    admin.call("POST", "/plugins", {"manifest": json.dumps(broken)}, 422)


def test_skills_are_picked_for_a_run(world, client_for):
    admin, analyst = client_for(world.home, "admin"), client_for(world.home, "analyst")
    skill = admin.call("POST", "/skills", SKILL, 201)
    theirs = client_for(world.foreign, "admin").call("POST", "/skills", SKILL, 201)["id"]
    data = str(world.dataset(world.home))
    run = analyst.call("POST", "/runs", {"dataset_version_id": data, "skills": [skill["id"]]}, 202)["id"]
    with tx() as conn:
        assert [str(i) for i in conn.execute("SELECT skills FROM runs WHERE id = %s", (run,)).fetchone()["skills"]] == [skill["id"]]
        conn.execute("UPDATE runs SET status = 'completed' WHERE id = %s", (run,))
    analyst.call("POST", "/runs", {"dataset_version_id": data, "skills": [theirs]}, 404)
    admin.call("PUT", f"/skills/{skill['id']}/enabled", {"enabled": False, "expected_revision": 1})
    analyst.call("POST", "/runs", {"dataset_version_id": data, "skills": [skill["id"]]}, 404)
    analyst.call("POST", "/runs", {"dataset_version_id": data, "skills": []}, 202)


def test_a_change_needs_the_session_token(world, client_for):
    admin = client_for(world.home, "admin")
    admin.http.headers.pop("X-CSRF-Token")
    admin.call("POST", "/skills", SKILL, 403)
