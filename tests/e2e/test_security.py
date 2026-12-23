"""Tenant boundary, roles, CSRF, quotas, scanning, deletion and privacy of stored records."""

from __future__ import annotations

import base64
import time
import urllib.error
import urllib.request
import uuid

import pytest
from client import ApiError, Luna, organization
from conftest import compose, sql
from generate import CANARY


@pytest.fixture(scope="module")
def finished(luna, invoices, contract):
    return luna.wait(luna.start(invoices["id"], data_contract=contract["data_contract"]))


@pytest.fixture(scope="module")
def outsider() -> Luna:
    return Luna(org="Second")


def second() -> str:
    return organization("Second").slug


def refused(call, *statuses):
    with pytest.raises(ApiError) as caught:
        call()
    assert caught.value.status in statuses, caught.value
    return caught.value


def test_another_tenant_sees_nothing(luna, outsider, invoices, finished):
    run, project = finished["id"], finished["project_id"]
    for path in [f"/runs/{run}", f"/dataset-versions/{invoices['id']}"] + [
        f"/runs/{run}/{v}" for v in ("events", "events/page", "artifacts", "attempts", "profile", "cleaning", "missingness", "insights", "segments", "model", "parity", "summary")
    ]:
        refused(lambda p=path: outsider.get(p), 404)
    assert outsider.get(f"/projects/{project}/datasets") == [] and outsider.get(f"/runs?project_id={project}") == []
    refused(lambda: outsider.command(run, "cancel", revision=1), 404)
    refused(lambda: outsider.start(invoices["id"]), 404)
    refused(lambda: outsider.post("/uploads", {"project_id": project, "filename": "a.csv", "bytes": 5}), 404)
    refused(lambda: outsider.post("/templates", {"name": "x", "from_run_id": run}), 404)
    refused(lambda: outsider.post("/templates", {"name": "x", "from_revision_id": finished["plan"]["id"]}), 404)
    refused(lambda: outsider.call("DELETE", f"/dataset-versions/{invoices['id']}"), 404)
    template = luna.post("/templates", {"name": "Private"})
    refused(lambda: outsider.get(f"/templates/{template['id']}"), 404)
    refused(lambda: outsider.post(f"/templates/{template['id']}/publish", {"expected_revision": 1}), 404)


def test_signed_links_do_not_cross_users(luna, outsider, invoices, finished):
    artifact = next(a for a in luna.get(f"/runs/{finished['id']}/artifacts") if a["downloadable"])
    refused(lambda: outsider.post(f"/artifacts/{artifact['id']}/download"), 404)
    ticket = luna.post(f"/artifacts/{artifact['id']}/download")
    for other in (outsider, Luna("reviewer")):
        refused(lambda o=other: o.raw("GET", ticket["url"]), 403)
    refused(lambda: Luna(None).raw("GET", ticket["url"]), 401)
    upload = luna.post("/uploads", {"project_id": finished["project_id"], "filename": "a.csv", "bytes": 4})
    refused(lambda: outsider.raw("PUT", f"/uploads/{upload['id']}/content", b"a\n1\n", {"X-Upload-Token": upload["upload_token"]}), 403)


def test_roles_and_separate_grants(luna, invoices, finished):
    viewer = Luna("viewer")
    assert viewer.get(f"/runs/{finished['id']}")["status"] == "completed"
    refused(lambda: viewer.start(invoices["id"]), 403)
    refused(lambda: viewer.post("/projects", {"name": "x"}), 403)
    refused(lambda: viewer.get("/operations"), 403)
    refused(lambda: luna.get("/operations"), 403)
    refused(lambda: luna.get("/audit"), 403)
    for artifact in viewer.get(f"/runs/{finished['id']}/artifacts"):
        if artifact["sensitivity"] == "restricted":
            assert not artifact["downloadable"]
            refused(lambda a=artifact: viewer.post(f"/artifacts/{a['id']}/download"), 403)
    assert all(v["examples"] == [] for v in viewer.get(f"/runs/{finished['id']}/cleaning"))
    assert Luna("developer").get("/operations")["missing_queues"] == []


def test_session_and_csrf(luna):
    refused(lambda: Luna(None).get("/session"), 401)
    client = Luna()
    token, client.csrf = client.csrf, "wrong"
    assert refused(lambda: client.post("/projects", {"name": "x"}), 403).code == "csrf_failed"
    client.csrf = token
    client.call("DELETE", "/session")
    refused(lambda: client.get("/session"), 401)


def test_host_header_is_checked(luna):
    refused(lambda: luna.raw("GET", "/session", headers={"Host": "evil.example"}), 400)


def test_upload_limits_and_mismatches(luna, tmp_path):
    project = luna.project("Limits")
    assert refused(lambda: luna.post("/uploads", {"project_id": project, "filename": "a.xlsm", "bytes": 5}), 415).code == "unsupported_format"
    refused(lambda: luna.post("/uploads", {"project_id": project, "filename": "a.csv", "bytes": 10**10}), 413)
    ticket = luna.post("/uploads", {"project_id": project, "filename": "../../etc/a.csv", "bytes": 4})
    refused(lambda: luna.raw("PUT", f"/uploads/{ticket['id']}/content", b"a\n1\n2\n3\n", {"X-Upload-Token": ticket["upload_token"]}), 413)
    luna.raw("PUT", f"/uploads/{ticket['id']}/content", b"a\n1\n", {"X-Upload-Token": ticket["upload_token"]}).close()
    refused(lambda: luna.post(f"/uploads/{ticket['id']}/complete", {"bytes": 4, "sha256": "0" * 64}), 422)
    for name, content, _code in [("empty.csv", b"\n", None), ("binary.csv", b"a,b\n\x00\x01,2\n", None), ("fake.parquet", b"not parquet", None)]:
        path = tmp_path / name
        path.write_bytes(content)
        version = luna.upload(project, path)
        assert version["status"] == "rejected" and version["error_message"], (name, version)


def test_late_retry_cannot_change_an_accepted_upload(luna, data):
    """A slow transfer that overlaps finalization must not replace the bytes that were accepted."""
    import hashlib
    import http.client
    import threading

    content = (data / "field_notes.csv").read_bytes()
    ticket = luna.post("/uploads", {"project_id": luna.project("Race"), "filename": "race.csv", "bytes": len(content)})
    headers = {"X-Upload-Token": ticket["upload_token"], "X-CSRF-Token": luna.csrf, "Content-Length": str(len(content)),
               "Cookie": "; ".join(f"{c.name}={c.value}" for c in luna.jar)}
    slow = http.client.HTTPConnection("localhost", int(luna_port()), timeout=60)
    slow.putrequest("PUT", f"/api/v1/uploads/{ticket['id']}/content")
    for name, value in headers.items():
        slow.putheader(name, value)
    slow.endheaders()
    slow.send(b"X" * (len(content) // 2))  # the overlapping transfer is now under way
    luna.raw("PUT", f"/uploads/{ticket['id']}/content", content, {"X-Upload-Token": ticket["upload_token"]}).close()
    version = luna.post(f"/uploads/{ticket['id']}/complete", {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
    finish = threading.Thread(target=lambda: slow.send(b"X" * (len(content) - len(content) // 2)))
    finish.start()
    assert slow.getresponse().status == 409
    finish.join()
    assert luna.wait_dataset(version["id"])["status"] == "ready"
    assert luna.wait(luna.start(version["id"]))["status"] == "completed"


def luna_port() -> str:
    from client import BASE

    return BASE.rsplit(":", 1)[-1]


def test_malware_is_rejected(luna, tmp_path):
    # Assembled in memory so that nothing on this machine holds the test signature on disk.
    signature = base64.b64decode("WDVPIVAlQEFQWzRcUFpYNTQoUF4pN0NDKTd9JEVJQ0FSLVNUQU5EQVJELUFOVElWSVJVUy1URVNULUZJTEUhJEgrSCo=")

    class InMemory:
        name = "invoice.csv"

        @staticmethod
        def read_bytes():
            return signature

    version = luna.upload(luna.project("Scan"), InMemory())
    assert (version["status"], version["scan_verdict"], version["error_code"]) == ("rejected", "infected", "malware_detected")
    refused(lambda: luna.start(version["id"]), 409)


def test_run_quota_and_budget(outsider, data):
    version = outsider.upload(outsider.project(), data / "field_notes.csv")
    refused(lambda: outsider.start(version["id"], budget={"max_seconds": 7200}), 429)
    active = f"SELECT count(*) FROM runs r JOIN tenants t ON t.id = r.tenant_id WHERE t.slug = '{second()}' AND r.finished_at IS NULL"
    for _ in range(120):  # someone may be using this workspace in a browser while the suite runs
        if "0" in sql(active).split():
            break
        time.sleep(0.5)
    sql(f"UPDATE tenants SET quota_active_runs = 1 WHERE slug = '{second()}'")
    try:
        run_id = outsider.start(version["id"])
        assert refused(lambda: outsider.start(version["id"]), 429).code == "quota_exceeded"
        outsider.wait(run_id)
    finally:
        sql(f"UPDATE tenants SET quota_active_runs = 4 WHERE slug = '{second()}'")
    sql(f"UPDATE tenants SET quota_bytes = 1 WHERE slug = '{second()}'")
    try:
        refused(lambda: outsider.upload(outsider.project(), data / "field_notes.csv"), 429)
    finally:
        sql(f"UPDATE tenants SET quota_bytes = 5368709120 WHERE slug = '{second()}'")


def test_current_policy_is_enforced_when_a_stage_executes(outsider, data, contract):
    """Revoking training after a run starts must still stop the training stage."""
    version = outsider.upload(outsider.project(), data / "invoices.csv")
    run_id = outsider.start(version["id"], **contract)
    sql(f"UPDATE tenants SET policy = '{{\"allow_training\": false}}' WHERE slug = '{second()}'")
    try:
        finished = outsider.wait(run_id)
    finally:
        sql(f"UPDATE tenants SET policy = '{{}}' WHERE slug = '{second()}'")
    train = next(n for n in finished["nodes"] if n["node_id"] == "train")
    assert train["state"] == "failed" and finished["status"] == "completed_partial" and "policy" in train["reason"]


def test_deletion_removes_source_and_derivatives(outsider, data):
    version = outsider.upload(outsider.project(), data / "field_notes.csv")
    run = outsider.wait(outsider.start(version["id"]))
    artifact = next(a for a in outsider.get(f"/runs/{run['id']}/artifacts") if a["downloadable"])
    ticket = outsider.post(f"/artifacts/{artifact['id']}/download")
    outsider.call("DELETE", f"/dataset-versions/{version['id']}")
    for _ in range(60):
        deletion = outsider.get(f"/dataset-versions/{version['id']}/deletion")
        if deletion["status"] == "completed":
            break
        time.sleep(0.5)
    assert deletion["receipt"]["remaining_objects"] == 0 and deletion["receipt"]["objects_deleted"] > 5
    refused(lambda: outsider.raw("GET", ticket["url"]), 404)  # a link issued before deletion is dead
    assert outsider.get(f"/runs/{run['id']}/artifacts") == [] and outsider.get(f"/runs/{run['id']}/insights") is None
    refused(lambda: outsider.start(version["id"]), 409)


def test_records_are_append_only(finished):
    for statement in ("DELETE FROM audit_events", "UPDATE audit_events SET action = 'x'",
                      f"UPDATE plan_revisions SET graph = '{{}}' WHERE id = '{finished['plan']['id']}'"):
        with pytest.raises(AssertionError):
            sql(statement)


def test_history_logs_and_events_hold_no_customer_data(luna, finished, data, contract):
    """Search Temporal history, service logs and event rows for cell values and field names."""
    planned = luna.wait(luna.start(finished["dataset_version_id"], **contract))
    history = compose("exec", "-T", "temporal", "temporal", "workflow", "show", "--workflow-id", f"run-{planned['id']}", "--output", "json")
    assert planned["id"] in history or "eventId" in history
    logs = compose("logs", "--no-log-prefix", "web", "orchestrator", "worker", "trainer", "api", "dispatcher")
    events = sql(f"SELECT coalesce(string_agg(data::text, ' '), '') FROM run_events WHERE run_id = '{planned['id']}'")
    decoded = history
    for chunk in {p for p in history.replace('"', " ").split() if len(p) > 16 and p.replace("=", "").replace("+", "").replace("/", "").isalnum()}:
        try:
            decoded += base64.b64decode(chunk + "=" * (-len(chunk) % 4)).decode("utf-8", "ignore")
        except ValueError:
            continue
    for name, text in {"history": decoded, "logs": logs, "events": events}.items():
        for secret in (CANARY, "CUST-", "late_payment", "contact_email", "invoices.csv", "customer_id"):
            assert secret not in text, f"{secret} found in {name}"


def test_large_bodies_are_refused_before_sign_in():
    """Anyone who can reach the page can send these, so they must cost almost nothing."""
    stranger = Luna.__new__(Luna)
    stranger.http, stranger.csrf = urllib.request.build_opener(), ""
    body = b"[" + b"[]," * 2_000_000 + b"[]]"
    for path in ("/runs", "/templates/validate", "/auth/dev"):
        with pytest.raises((ApiError, urllib.error.URLError, ConnectionError)) as caught:
            stranger.raw("POST", path, body, {"Content-Type": "application/json"})
        if isinstance(caught.value, ApiError):
            assert caught.value.status == 413
    assert Luna().get("/projects") is not None


def test_null_characters_are_refused(luna):
    assert refused(lambda: luna.post("/projects", {"name": "a\x00b"}), 422).code == "validation_failed"


def test_one_ticket_cannot_store_many_files(outsider):
    project, payload = outsider.project(), b"a,b\n" + b"1,2\n" * 1000
    ticket = outsider.post("/uploads", {"project_id": project, "filename": "again.csv", "bytes": len(payload)})
    for _ in range(4):
        outsider.raw("PUT", f"/uploads/{ticket['id']}/content", payload,
                     {"X-Upload-Token": ticket["upload_token"], "Content-Type": "application/octet-stream"}).close()
    listing = compose("exec", "-T", "api", "python", "-c",
                      f"from luna_platform.storage import storage; print(sum(1 for k, _ in storage().list('t/') if '{ticket['id']}' in k))")
    assert listing.strip() == "1"


def test_failure_details_and_deleted_names_do_not_linger(outsider, tmp_path):
    """A failure that names a column: the analyst sees it, Temporal does not, and deletion removes it everywhere."""
    secret, source = f"zz_{uuid.uuid4().hex[:8]}", tmp_path / f"private-{uuid.uuid4().hex[:8]}.csv"
    source.write_text(f"{secret},day,v\n" + "".join(f"E{i},2025-01-{i % 28 + 1:02d},{i}\n" for i in range(300)))
    version = outsider.upload(outsider.project(), source)
    good = outsider.wait(outsider.start(version["id"], data_contract={"event_id_column": secret, "order_column": "day"}))
    assert good["status"] == "completed" and secret in str(good["plan"])
    template = outsider.post("/templates", {"name": "delimiter"})
    graph = template["draft_graph"]
    graph["nodes"][0]["params"] = {"delimiter": ";"}
    graph["nodes"].append({"id": "publish", "kind": "publish", "params": {}})
    graph["edges"].append({"source": "profile", "source_port": "profile", "target": "publish", "target_port": "evidence"})
    saved = outsider.call("PUT", f"/templates/{template['id']}/draft", {"graph": graph, "expected_revision": template["draft_revision"]})
    revision = outsider.post(f"/templates/{template['id']}/publish", {"expected_revision": saved["draft_revision"]})["revisions"][0]
    bad = outsider.wait(outsider.start(version["id"], data_contract={"event_id_column": secret}, plan_revision_id=revision["id"]))
    assert secret in str([n["reason"] for n in bad["nodes"]])
    history = compose("exec", "-T", "temporal", "temporal", "workflow", "show", "--workflow-id", f"run-{bad['id']}", "--output", "json")
    assert "column_not_found" in history and secret not in history

    outsider.call("DELETE", f"/dataset-versions/{version['id']}")
    for _ in range(60):
        if outsider.get(f"/dataset-versions/{version['id']}/deletion")["status"] == "completed":
            break
        time.sleep(0.5)
    dump = compose("exec", "-T", "postgres", "pg_dump", "-U", "luna", "-d", "luna", "--data-only")
    assert secret not in dump and source.stem not in dump
    refused(lambda: outsider.post("/templates", {"name": "from deleted", "from_run_id": good["id"]}), 404)


def test_library_shares_the_entry_but_not_the_permission(luna, outsider, data):
    version = luna.upload(luna.project(), data / "field_notes.csv")
    run = luna.wait(luna.start(version["id"]))
    cleaned = next(a for a in luna.get(f"/runs/{run['id']}/artifacts") if a["kind"] == "cleaned_csv")
    item = luna.post("/library", {"artifact_id": cleaned["id"], "name": "Field notes, cleaned", "note": "Use for the site review"})
    assert item["dataset_name"] and item["artifact"]["downloadable"]
    assert refused(lambda: luna.post("/library", {"artifact_id": cleaned["id"], "name": "again"}), 409).code == "conflict"
    viewer = Luna("viewer")
    seen = next(i for i in viewer.get("/library") if i["id"] == item["id"])
    assert seen["note"] and not seen["artifact"]["downloadable"]
    refused(lambda: viewer.post(f"/artifacts/{cleaned['id']}/download"), 403)
    refused(lambda: viewer.call("DELETE", f"/library/{item['id']}"), 403)
    assert item["id"] not in [i["id"] for i in outsider.get("/library")]
    refused(lambda: outsider.post("/library", {"artifact_id": cleaned["id"], "name": "taken"}), 404)
    refused(lambda: outsider.call("DELETE", f"/library/{item['id']}"), 404)
    assert luna.call("PUT", f"/library/{item['id']}", {"name": "Renamed", "note": ""})["name"] == "Renamed"
    luna.call("DELETE", f"/dataset-versions/{version['id']}")
    for _ in range(60):
        if item["id"] not in [i["id"] for i in luna.get("/library")]:
            return
        time.sleep(0.5)
    raise AssertionError("the entry outlived its data")


def test_unknown_ids_are_not_found(luna):
    refused(lambda: luna.get(f"/runs/{uuid.uuid4()}"), 404)
    refused(lambda: luna.get("/runs/not-a-uuid"), 422)
