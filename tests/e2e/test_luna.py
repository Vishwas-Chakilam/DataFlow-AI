"""Ask Luna on the live stack. The questions need a real model: set LUNA_E2E_MODEL_ADDRESS (for example
http://host.docker.internal:11434/v1) and LUNA_E2E_MODEL. Without them only the parts that need no model run."""

from __future__ import annotations

import json
import os
import re
import time

import pytest
from client import ApiError, Luna
from conftest import compose

ADDRESS, MODEL = os.environ.get("LUNA_E2E_MODEL_ADDRESS"), os.environ.get("LUNA_E2E_MODEL")
MINUTES = 15  # a model on an ordinary computer is slow
needs_model = pytest.mark.skipif(not (ADDRESS and MODEL), reason="LUNA_E2E_MODEL_ADDRESS and LUNA_E2E_MODEL are not set")


def refused(call, *args) -> int:
    with pytest.raises(ApiError) as error:
        call(*args)
    return error.value.status


# --- without a model ------------------------------------------------------------------------------

def test_without_a_model_nothing_is_answered():
    luna = Luna("analyst", "Unconnected")
    status = luna.get("/assistant")
    assert status["available"] is False and "An admin can connect one" in status["reason"] and status["can_connect"] is False
    assert refused(luna.post, f"/projects/{luna.project()}/conversations", {"text": "What is in my data?"}) == 409


@pytest.mark.parametrize("role", ["viewer", "analyst", "reviewer", "developer"])
def test_only_an_admin_reaches_the_model_settings(role):
    luna = Luna(role)
    assert refused(luna.get, "/model-connection") == 403
    assert refused(luna.post, "/model-connection/test") == 403
    assert refused(luna.call, "PUT", "/model-connection/enabled", {"enabled": True}) == 403


@pytest.mark.parametrize("address", ["http://postgres:5432/v1", "http://storage:8333", "http://127.0.0.1:8000/v1", "http://169.254.169.254/latest", "http://localhost:11434/v1"])
def test_the_stack_itself_is_never_a_model_address(address):
    admin = Luna("admin", "Unconnected")
    assert refused(admin.call, "PUT", "/model-connection", {"provider": "compatible", "address": address, "private_approved": True}) == 422


def test_each_service_has_only_the_ways_out_it_needs():
    reach = "import socket,sys; s=socket.create_connection((sys.argv[1], int(sys.argv[2])), 4); print('reached')"
    assert "reached" not in compose("exec", "-T", "tools", "python", "-c", reach, "1.1.1.1", "443", check=False)
    assert "reached" in compose("exec", "-T", "agent", "python", "-c", reach, "postgres", "5432")
    environment = compose("exec", "-T", "agent", "env")
    for name in ("LUNA_S3_ACCESS_KEY", "LUNA_S3_SECRET_KEY", "LUNA_SIGNING_KEY"):
        assert re.search(rf"^{name}=not-given-to-this-service", environment, re.M)
    assert "LUNA_SEAL_KEY" not in compose("exec", "-T", "tools", "env")


# --- with a real model ----------------------------------------------------------------------------

@pytest.fixture(scope="module")
def connected() -> Luna:
    admin = Luna("admin")
    before = admin.get("/model-connection")["connection"]
    admin.call("PUT", "/model-connection", {"provider": "compatible", "address": ADDRESS, "model": MODEL, "effort": "none", "private_approved": True, "expected_revision": before["revision"] if before else None})
    names = follow(admin, admin.post("/model-connection/models")["request_id"])
    assert MODEL in (names["models"] or []), names
    result = follow(admin, admin.post("/model-connection/test")["request_id"])
    assert result["test"]["passed"], result
    assert admin.call("PUT", "/model-connection/enabled", {"enabled": True})["connection"]["enabled"]
    return admin


def follow(luna: Luna, request_id: str) -> dict:
    deadline = time.time() + 60 * MINUTES
    while time.time() < deadline:
        found = luna.get(f"/model-connection/requests/{request_id}")
        if found["done"]:
            return found
        time.sleep(1)
    raise AssertionError("the provider did not answer")


def finished(luna: Luna, message_id: str) -> dict:
    deadline = time.time() + 60 * MINUTES
    while time.time() < deadline:
        message = luna.get(f"/messages/{message_id}")
        if message["status"] not in ("waiting", "answering"):
            return message
        time.sleep(1)
    raise AssertionError("the answer did not end")


def ask(luna: Luna, project: str, text: str, focus: dict) -> str:
    return luna.post(f"/projects/{project}/conversations", {"text": text, "focus": focus})["messages"][-1]["id"]


@needs_model
def test_a_figure_comes_from_the_data(connected, luna, invoices, expected):
    project = luna.get("/projects")[0]["id"]
    message = finished(luna, ask(luna, project, "How many rows does this file have?", {"dataset_version_id": invoices["id"]}))
    assert message["status"] == "complete", message["error_message"]
    assert re.search(rf"\b{expected['parsed_rows']:,}\b|\b{expected['parsed_rows']}\b", message["content"]), message["content"]
    assert message["steps"] and message["sources"] and message["unverified"] == []


@needs_model
def test_the_stream_can_be_resumed(connected, luna, invoices):
    message_id = ask(luna, luna.get("/projects")[0]["id"], "What columns are in this file?", {"dataset_version_id": invoices["id"]})
    finished(luna, message_id)
    with luna.raw("GET", f"/messages/{message_id}/events", timeout=60) as stream:
        whole = [json.loads(line[6:]) for line in stream.read().decode().splitlines() if line.startswith('data: {"seq"')]
    with luna.raw("GET", f"/messages/{message_id}/events", headers={"Last-Event-ID": "3"}, timeout=60) as stream:
        rest = [json.loads(line[6:]) for line in stream.read().decode().splitlines() if line.startswith('data: {"seq"')]
    assert [e["seq"] for e in whole] == list(range(1, len(whole) + 1)) and rest == whole[3:]


@needs_model
def test_a_restart_in_the_middle_is_reported_and_can_be_tried_again(connected, luna, invoices):
    message_id = ask(luna, luna.get("/projects")[0]["id"], "Describe every column of this file in detail.", {"dataset_version_id": invoices["id"]})
    deadline = time.time() + 60
    while luna.get(f"/messages/{message_id}")["status"] == "waiting" and time.time() < deadline:
        time.sleep(0.3)
    compose("kill", "agent")
    compose("start", "agent")
    lost = finished(luna, message_id)
    assert lost["status"] == "interrupted" and "restarted" in lost["error_message"]
    again = luna.post(f"/messages/{message_id}/retry")["messages"][-1]["id"]
    assert finished(luna, again)["status"] == "complete"


@needs_model
def test_a_run_starts_only_after_the_person_confirms(connected, luna, data):
    project = luna.project("Suggestions")
    version = luna.upload(project, data / "invoices.csv")
    message = finished(luna, ask(luna, project, "Suggest an analysis that only describes this file. Do not predict anything.", {"dataset_version_id": version["id"]}))
    assert message["proposals"], message["content"]
    assert luna.get(f"/runs?project_id={project}") == []
    proposal = message["proposals"][0]
    assert refused(luna.post, f"/proposals/{proposal['id']}/confirm", {"digest": "0" * 64}) == 409
    assert refused(Luna("reviewer").post, f"/proposals/{proposal['id']}/confirm", {"digest": proposal["digest"]}) == 404
    done = luna.post(f"/proposals/{proposal['id']}/confirm", {"digest": proposal["digest"]})
    assert [r["id"] for r in luna.get(f"/runs?project_id={project}")] == [done["result"]["id"]]
    assert refused(luna.post, f"/proposals/{proposal['id']}/confirm", {"digest": proposal["digest"]}) == 409
