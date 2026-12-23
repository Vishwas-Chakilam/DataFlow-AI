"""Memory, own skills and plugins on the running stack. Signs in by role; the two organizations come from the client."""

from __future__ import annotations

import base64
import io
import json
import time
import zipfile

import pytest
from client import ApiError, Luna
from conftest import compose

SKILL = {"name": "e2e-late-payments", "description": "Checks invoices. Use when a file has one row per invoice.", "instructions": "1. Look at the due date."}
PLUGIN = """format: luna-plugin/1
name: e2e-careful
version: "1"
description: Stricter defaults for the end-to-end test.
presets:
  - {stage: explore, option: min_group_size, value: 30}
"""


def refused(call, status: int) -> None:
    with pytest.raises(ApiError) as caught:
        call()
    assert caught.value.status == status


def until(check, seconds: float = 30):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if found := check():
            return found
        time.sleep(0.5)
    raise AssertionError("this did not happen in time")


@pytest.fixture(scope="module")
def admin() -> Luna:
    return Luna(role="admin")


@pytest.fixture(scope="module")
def learned(admin, data, contract) -> dict:
    """A project whose first finished run was remembered."""
    project = admin.project("Memory")
    version = admin.upload(project, data / "invoices.csv")
    run = admin.wait(admin.start(version["id"], **contract))
    assert run["status"] == "completed"
    memories = until(lambda: admin.get(f"/projects/{project}/memories")["items"])
    return {"project": project, "version": version["id"], "run": run["id"], "memories": memories}


def test_a_run_is_remembered_without_values_from_the_file(admin, learned, contract):
    text = json.dumps(learned["memories"])
    assert {"schema", "contract", "outcome"} <= {m["kind"] for m in learned["memories"]}
    outcome = contract["prediction_contract"]
    for value in [outcome["positive_label"], *outcome.get("negative_labels", [])]:
        assert f'"{value}"' not in text and f"“{value}”" not in text
    assert "@" not in text and "invoices.csv" not in text


def test_search_works_by_meaning(admin, learned):
    settings = until(lambda: (s := admin.get("/memory/settings"))["service_running"] and s)
    assert settings["enabled"] and settings["store"] == "builtin"
    found = until(lambda: (a := admin.get(f"/projects/{learned['project']}/memories/search?q=which%20columns%20does%20the%20file%20have"))["by_meaning"] and a)
    assert found["items"] and not found["store_failed"]


def test_the_next_similar_file_is_planned_with_what_was_remembered(admin, learned, data, contract):
    """The first run declared an event ID and an outcome. The next one declares nothing, so Luna points both out."""
    version = admin.upload(learned["project"], data / "invoices_next.csv")
    run = admin.wait(admin.start(version["id"]))
    assert run["status"] == "completed"
    looked_at = admin.get(f"/runs/{run['id']}/memories")
    used = [m for m in looked_at if m["used"]]
    assert [m["kind"] for m in used] == ["contract"] and used == looked_at[:1]
    assert used[0]["id"] in {m["id"] for m in admin.get(f"/projects/{learned['project']}/memories?limit=100")["items"]}
    said = {d["rule_id"]: d["subject"] for p in run["plan_history"] for d in p["decisions"]}
    assert said["PLAN-110"] == contract["data_contract"]["event_id_column"] and said["PLAN-112"] == contract["prediction_contract"]["target_column"]
    assert "train" not in {n["kind"] for n in run["plan"]["graph"]["nodes"]}  # pointing something out declares nothing
    assert any(u["run_id"] == run["id"] and u["used"] for u in admin.get(f"/memories/{used[0]['id']}")["used_in"])


def test_only_an_admin_sets_up_skills_plugins_and_memory(admin, learned):
    made = admin.post("/skills", SKILL)
    try:
        for role in ("viewer", "analyst", "reviewer", "developer"):
            person = Luna(role=role)
            assert made["id"] in {s["id"] for s in person.get("/skills")["items"]}
            refused(lambda: person.post("/skills", SKILL | {"name": "another"}), 403)  # noqa: B023
            refused(lambda: person.post("/plugins", {"manifest": PLUGIN}), 403)  # noqa: B023
            refused(lambda: person.get("/memory/stores"), 403)  # noqa: B023
        outsider = Luna(role="admin", org="Second")
        for path in (f"/skills/{made['id']}", f"/memories/{learned['memories'][0]['id']}", f"/projects/{learned['project']}/memories"):
            refused(lambda: outsider.get(path), 404)  # noqa: B023
        with admin.raw("GET", f"/skills/{made['id']}/export") as answer:
            names = zipfile.ZipFile(io.BytesIO(answer.read())).namelist()
        assert "e2e-late-payments/SKILL.md" in names
    finally:
        admin.call("DELETE", f"/skills/{made['id']}?expected_revision={admin.get('/skills/' + made['id'])['revision']}")


def test_a_skill_with_a_script_is_refused(admin):
    box = io.BytesIO()
    with zipfile.ZipFile(box, "w") as archive:
        archive.writestr("bad/SKILL.md", "---\nname: bad\ndescription: Does a thing. Use when asked.\n---\n1. Go.\n")
        archive.writestr("bad/scripts/run.py", "print(1)")
    refused(lambda: admin.post("/skills/import", {"zip_base64": base64.b64encode(box.getvalue()).decode()}), 422)


def test_a_plugin_changes_the_plan_of_the_built_in_rules(admin, learned):
    plugin = admin.post("/plugins", {"manifest": PLUGIN})
    try:
        run = admin.wait(admin.start(learned["version"]))
        explore = next(n for n in run["plan"]["graph"]["nodes"] if n["kind"] == "explore")
        assert explore["params"]["min_group_size"] == 30 and "PLAN-120" in {d["rule_id"] for p in run["plan_history"] for d in p["decisions"]}
    finally:
        admin.call("DELETE", f"/plugins/{plugin['id']}?expected_revision={plugin['revision']}")


def test_only_the_memory_service_has_a_way_out_and_it_holds_no_signing_key():
    names = compose("exec", "-T", "memory", "python", "-c", "import os; print([k for k, v in os.environ.items() if v and ('SIGNING' in k or 'S3_SECRET' in k or 'S3_ACCESS' in k)])")
    assert names.strip() == "[]"
    keys = compose("exec", "-T", "worker", "python", "-c", "import os; print('LUNA_CONNECTION_KEYS' in os.environ)")
    assert keys.strip() == "False"


def test_deleting_the_dataset_deletes_what_was_learned_from_it(admin, data, contract):
    project = admin.project("Forget")
    version = admin.upload(project, data / "invoices.csv")
    admin.wait(admin.start(version["id"], **contract))
    until(lambda: admin.get(f"/projects/{project}/memories")["total"])
    admin.call("DELETE", f"/dataset-versions/{version['id']}")
    receipt = until(lambda: (d := admin.get(f"/dataset-versions/{version['id']}/deletion"))["status"] == "completed" and d["receipt"], 60)
    assert receipt["memories_deleted"] > 0 and admin.get(f"/projects/{project}/memories")["total"] == 0


def test_switched_off_nothing_new_is_saved(admin, data):
    before = admin.get("/memory/settings")
    off = admin.call("PUT", "/memory/settings", {"enabled": False, "expected_revision": before["revision"]})
    try:
        project = admin.project("Off")
        admin.wait(admin.start(admin.upload(project, data / "field_notes.csv")["id"]))
        time.sleep(3)
        assert admin.get(f"/projects/{project}/memories")["total"] == 0
    finally:
        admin.call("PUT", "/memory/settings", {"enabled": True, "expected_revision": off["revision"]})
