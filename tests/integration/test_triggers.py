"""What a trigger decides, against the real schema: data, overlap, quotas, owners, failures and deletion."""

from __future__ import annotations

import hashlib
import uuid

import psycopg
import pytest
from conftest import ADMIN, PG, Person
from servers import CERTS, HOST, SECRET

from luna_platform import deletions
from luna_platform import triggers as core
from luna_platform.db import enqueue, tx
from luna_platform.storage import storage

CONTRACT = {"data_contract": {"event_id_column": "id"}}


@pytest.fixture(scope="module")
def table(stack):
    with psycopg.connect(ADMIN + "/postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS feed WITH (FORCE)")
        conn.execute("CREATE DATABASE feed")
    with psycopg.connect(ADMIN + "/feed", autocommit=True) as conn:
        conn.execute("CREATE TABLE rows (id int, v text); INSERT INTO rows VALUES (1, 'a')")
        yield conn


@pytest.fixture(scope="module")
def connection(people, table) -> str:
    return people["admin"]("POST", "/connections", {
        "name": "Feed", "kind": "postgresql", "host": HOST, "port": PG, "database": "feed", "username": "postgres", "password": SECRET, "tls": "verify",
        "ca_pem": (CERTS / "ca.crt").read_text()}, 201)["id"]


def upload(people: dict, project: str, text: str, name: str = "data.csv") -> str:
    """The rows a finished upload leaves behind, without the transfer. Returns the dataset."""
    key, data, who = f"t/x/{uuid.uuid4()}", text.encode(), people["analyst"].principal
    storage()._s3.put_object(Bucket="luna", Key=key, Body=data)
    with tx() as conn:
        dataset = conn.execute("INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s) ON CONFLICT (tenant_id, project_id, name) DO UPDATE SET name = excluded.name"
                               " RETURNING id", (who.tenant_id, project, name)).fetchone()["id"]
        made = conn.execute("INSERT INTO uploads (tenant_id, project_id, dataset_name, file_format, declared_bytes, storage_key, created_by, status, expires_at)"
                            " VALUES (%s, %s, %s, 'csv', %s, %s, %s, 'completed', now()) RETURNING id", (who.tenant_id, project, name, len(data), key, who.user_id)).fetchone()["id"]
        version = conn.execute("INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, created_by)"
                               " SELECT %s, %s, %s, coalesce(max(number), 0) + 1, 'csv', %s, %s, %s, %s FROM dataset_versions WHERE dataset_id = %s RETURNING id",
                               (who.tenant_id, dataset, made, len(data), hashlib.sha256(data).hexdigest(), key, who.user_id, dataset)).fetchone()["id"]
        enqueue(conn, who.tenant_id, "start_intake", str(version))
    return str(dataset)


@pytest.fixture
async def setup(people, project, drain) -> dict:
    """A project with one file and one finished run whose setup can be repeated."""
    dataset = upload(people, project, "id,v\n1,2\n2,3\n")
    await drain()
    version = people["analyst"]("GET", f"/projects/{project}/datasets")[0]["id"]
    run = people["analyst"]("POST", "/runs", {"dataset_version_id": version} | CONTRACT, 202)["id"]
    await drain()
    return {"project": project, "dataset_id": dataset, "setup_run_id": run}


def make(person: Person, setup: dict, expect: int = 201, **body) -> dict:
    fields = {"name": "Weekly", "kind": "schedule", "dataset_id": setup["dataset_id"], "setup_run_id": setup["setup_run_id"], "schedule": {"every": "week", "hour": 6}}
    return person("POST", f"/projects/{setup['project']}/triggers", {k: v for k, v in (fields | body).items() if v is not None}, expect)


def history(people: dict, trigger: str) -> list[dict]:
    return people["viewer"]("GET", f"/triggers/{trigger}/firings")


def fire(trigger: str, cause: str = "schedule") -> dict:
    """As a schedule's tick does."""
    with tx() as conn:
        row = conn.execute("SELECT * FROM triggers WHERE id = %s FOR UPDATE", (trigger,)).fetchone()
        return core.fire(conn, row, cause, str(uuid.uuid4()))


async def test_runs_repeat_the_setup_and_compare_with_the_last_good_one(people, setup, drain):
    trigger = make(people["developer"], setup)["trigger"]
    assert trigger["status"] == "active" and trigger["next_run_at"] and trigger["owner"] == "developer of north"
    for _ in range(2):
        people["analyst"]("POST", f"/triggers/{trigger['id']}/run", expect=202)
        await drain()
    assert [f["status"] for f in history(people, trigger["id"])] == ["no_new_data", "succeeded"]
    upload(people, setup["project"], "id,v\n1,2\n3,4\n")
    fire(trigger["id"])
    await drain()
    newest, _, oldest = history(people, trigger["id"])
    assert newest["status"] == "succeeded"
    with tx() as conn:
        run = conn.execute("SELECT * FROM runs WHERE id = %s", (newest["run_id"],)).fetchone()
        first = conn.execute("SELECT baseline_run_id FROM runs WHERE id = %s", (oldest["run_id"],)).fetchone()
    assert str(run["baseline_run_id"]) == oldest["run_id"] and first["baseline_run_id"] is None and run["data_contract"]["event_id_column"] == "id"
    assert str(run["created_by"]) == people["developer"].principal.user_id


async def test_overlap_missing_columns_and_three_failures(people, setup, drain):
    developer, path = people["developer"], f"/projects/{setup['project']}/triggers"
    trigger = make(developer, setup)["trigger"]["id"]
    fire(trigger)
    assert fire(trigger)["reason_code"] == "still_running"
    await drain("failed")
    skipped, failed = history(people, trigger)
    assert (failed["status"], failed["reason_code"], skipped["status"]) == ("failed", "run_failed", "skipped")
    assert developer("GET", path)[0]["failures"] == 1
    upload(people, setup["project"], "v,other\n1,2\n")
    for _ in range(2):
        fire(trigger)
        await drain()
    assert history(people, trigger)[0]["reason"] == "The new file lacks columns this setup needs: id."
    paused = developer("GET", path)[0]
    assert paused["status"] == "paused" and "3 times in a row" in paused["pause_reason"] and paused["next_run_at"] is None
    people["analyst"]("POST", f"/triggers/{trigger}/run", expect=409)
    resumed = people["admin"]("POST", f"/triggers/{trigger}/resume")
    assert (resumed["status"], resumed["failures"], resumed["owner"]) == ("active", 0, "admin of north")


async def test_a_failed_run_is_tried_again_with_the_same_data(people, setup, drain):
    trigger = make(people["developer"], setup)["trigger"]["id"]
    fire(trigger)
    await drain("failed")
    fire(trigger)
    await drain()
    assert [f["status"] for f in history(people, trigger)] == ["succeeded", "failed"]
    assert people["viewer"]("GET", f"/projects/{setup['project']}/triggers")[0]["failures"] == 0


async def test_arrival_on_a_dataset(people, setup, drain):
    trigger = make(people["developer"], setup, kind="arrival", schedule=None)["trigger"]["id"]
    upload(people, setup["project"], "id,v\n7,2\n", "another.csv")
    await drain()
    assert history(people, trigger) == []
    upload(people, setup["project"], "id,v\n7,2\n")
    await drain()
    assert [(f["cause"], f["status"]) for f in history(people, trigger)] == [("arrival", "succeeded")]


async def test_a_source_is_imported_first(people, setup, connection, table, drain):
    analyst, body = people["analyst"], {"connection_id": connection, "name": "rows", "schema_name": "public", "table_name": "rows"}
    source = analyst("POST", f"/projects/{setup['project']}/sources", body, 201)["id"]
    trigger = make(analyst, setup, kind="arrival", schedule=None, dataset_id=None, source_id=source, check_minutes=15)["trigger"]
    assert trigger["schedule"]["cron"] == "*/15 * * * *"

    async def tick() -> list[dict]:
        fire(trigger["id"], "arrival")
        await drain()
        return history(people, trigger["id"])

    assert [f["status"] for f in await tick()] == ["succeeded"]
    for repeats in (1, 2, 3):  # checks that find nothing share one line
        newest, *rest = await tick()
        assert (newest["status"], newest["repeats"], len(rest)) == ("no_new_data", repeats, 1)
    table.execute("INSERT INTO rows VALUES (2, 'b')")
    assert [f["status"] for f in await tick()] == ["succeeded", "no_new_data", "succeeded"]
    people["admin"]("DELETE", f"/connections/{connection}", expect=204)
    left = analyst("GET", f"/projects/{setup['project']}/triggers")[0]
    assert left["status"] == "paused" and left["source_id"] is None and "deleted" in left["pause_reason"]
    people["developer"]("POST", f"/triggers/{trigger['id']}/resume", expect=409)
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM import_sources WHERE id = %s", (source,)).fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM outbox WHERE topic = 'sync_schedule' AND key LIKE %s", (f"{trigger['id']}:%",)).fetchone()["n"] == 2
    assert analyst("GET", f"/projects/{setup['project']}/datasets")[0]["dataset_name"] == "rows"  # imported files stay


async def test_only_importing_can_repeat_too(people, setup, table, drain):
    analyst = people["analyst"]
    made = people["admin"]("POST", "/connections", {
        "name": "Feed again", "kind": "postgresql", "host": HOST, "port": PG, "database": "feed", "username": "postgres", "password": SECRET, "tls": "unverified"}, 201)["id"]
    await drain()
    source = analyst("POST", f"/projects/{setup['project']}/sources", {"connection_id": made, "name": "only", "schema_name": "public", "table_name": "rows"}, 201)["id"]
    trigger = make(analyst, setup, dataset_id=None, source_id=source, setup_run_id=None)["trigger"]
    for add in (False, True):
        if add:
            table.execute("INSERT INTO rows VALUES (99, 'z')")
        fire(trigger["id"])
        await drain()
    fire(trigger["id"])
    await drain()
    seen = history(people, trigger["id"])
    assert [f["status"] for f in seen] == ["no_new_data", "succeeded", "succeeded"] and all(f["run_id"] is None for f in seen)
    edited = analyst("PUT", f"/triggers/{trigger['id']}", {"expected_revision": trigger["revision"], "name": "Nightly", "schedule": {"every": "day", "hour": 3}})
    assert edited["name"] == "Nightly" and edited["schedule"]["every"] == "day" and edited["revision"] == trigger["revision"] + 1
    analyst("PUT", f"/triggers/{trigger['id']}", {"expected_revision": trigger["revision"], "name": "Late"}, 409)
    with tx() as conn:
        assert conn.execute("SELECT 1 FROM outbox WHERE topic = 'sync_schedule' AND key = %s", (f"{trigger['id']}:{edited['revision']}",)).fetchone()


async def test_an_owner_without_permission_pauses_it(people, setup, drain):
    developer = people["developer"]
    waiting, idle = (make(developer, setup, name=n)["trigger"]["id"] for n in ("waiting", "idle"))
    fire(waiting)
    change = "UPDATE memberships SET role = %s WHERE user_id = %s"
    with tx() as conn:
        conn.execute(change, ("viewer", developer.principal.user_id))
    try:
        assert fire(idle)["reason_code"] == "owner"
        await drain()  # the one that had already fired is checked again before its run starts
        for trigger in people["viewer"]("GET", f"/projects/{setup['project']}/triggers"):
            assert (trigger["status"], trigger["pause_reason"]) == ("paused", "Its owner may no longer start runs.")
            assert history(people, trigger["id"])[0]["status"] == "skipped"
    finally:
        with tx() as conn:
            conn.execute(change, ("developer", developer.principal.user_id))


async def test_no_free_place_is_skipped_not_failed(people, setup, drain):
    trigger = make(people["developer"], setup)["trigger"]["id"]
    fire(trigger)
    with tx() as conn:
        before = conn.execute("SELECT quota_active_runs AS n FROM tenants WHERE slug = 'north'").fetchone()["n"]
        conn.execute("UPDATE tenants SET quota_active_runs = 0 WHERE slug = 'north'")
    try:
        await drain()
        assert [(f["status"], f["reason_code"]) for f in history(people, trigger)] == [("skipped", "quota_exceeded")]
        assert people["viewer"]("GET", f"/projects/{setup['project']}/triggers")[0]["failures"] == 0
    finally:
        with tx() as conn:
            conn.execute("UPDATE tenants SET quota_active_runs = %s WHERE slug = 'north'", (before,))


async def test_calls_from_other_systems(people, setup, drain):
    developer, outside = people["developer"], people["outside"]
    made = make(developer, setup, kind="api", schedule=None)
    trigger, token = made["trigger"]["id"], made["token"]
    path, auth = f"/triggers/{trigger}/call", {"authorization": f"Bearer {token}"}
    monday = auth | {"idempotency-key": "monday"}
    first = outside("POST", path, expect=202, headers=monday)
    await drain()
    again = outside("POST", path, expect=202, headers=monday)
    assert again["firing_id"] == first["firing_id"] and again["status"] == "succeeded" and again["run_id"]
    messages = {outside("POST", p, expect=401, headers={"authorization": a})["message"] for p, a in (
        (path, "Bearer wrong"), (path, token), (path, ""), (f"/triggers/{uuid.uuid4()}/call", f"Bearer {token}"), (path, "Bearer "))}
    assert len(messages) == 1
    outside("GET", f"/triggers/{trigger}/firings", expect=401, headers=auth)  # the token opens nothing else
    for _ in range(9):
        outside("POST", path, expect=202, headers=auth)
    outside("POST", path, expect=429, headers=auth)
    outside("POST", path, expect=202, headers=monday)
    newer = {"authorization": f"Bearer {developer('POST', f'/triggers/{trigger}/token', expect=201)['token']}"}
    outside("POST", path, expect=401, headers=auth)
    outside("POST", path, expect=429, headers=newer)
    developer("DELETE", f"/triggers/{trigger}/token", expect=204)
    outside("POST", path, expect=401, headers=newer)
    with tx() as conn:
        for name in ("triggers", "audit_events", "trigger_firings"):
            assert token not in str(conn.execute(f"SELECT string_agg(t::text, ' ') AS x FROM {name} t").fetchone())  # noqa: S608
    await drain()


async def test_deleting_the_dataset_or_the_trigger(people, setup, drain):
    from luna_api.dispatcher import _delete_dataset

    developer = people["developer"]
    trigger = make(developer, setup)["trigger"]["id"]
    fire(trigger)
    await drain()
    version = developer("GET", f"/projects/{setup['project']}/datasets")[0]["id"]
    developer("DELETE", f"/dataset-versions/{version}", expect=202)
    with tx() as conn:
        item = conn.execute("SELECT * FROM outbox WHERE topic = 'delete_dataset' AND key = %s", (version,)).fetchone()
    _delete_dataset(item)
    paused = developer("GET", f"/projects/{setup['project']}/triggers")[0]
    assert paused["status"] == "paused" and "deleted" in paused["pause_reason"]
    developer("POST", f"/triggers/{trigger}/resume", expect=409)
    developer("DELETE", f"/triggers/{trigger}", expect=204)
    developer("GET", f"/triggers/{trigger}/firings", expect=404)
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM trigger_firings WHERE trigger_id = %s", (trigger,)).fetchone()["n"] == 0
        assert conn.execute("SELECT 1 FROM outbox WHERE key = %s", (f"{trigger}:deleted",)).fetchone()


async def test_who_may_and_what_is_refused(people, setup):
    developer = people["developer"]
    trigger = make(developer, setup)["trigger"]["id"]
    routine = [("PUT", ""), ("POST", "/pause"), ("POST", "/resume"), ("POST", "/run"), ("GET", "/firings")]
    for role in ("viewer", "analyst", "reviewer", "developer", "admin", "stranger", "outside"):
        for method, end in [*routine, ("POST", "/token"), ("DELETE", "/token")]:
            body = {"expected_revision": 0, "name": "x"} if method == "PUT" else None
            status = people[role].http.request(method, f"/api/v1/triggers/{trigger}{end}", json=body).status_code
            blocked = 401 if role == "outside" else 404 if role == "stranger" else 403
            may = role in (("developer", "admin") if end == "/token" else ("viewer", "analyst", "reviewer", "developer", "admin") if end == "/firings" else (
                "analyst", "reviewer", "developer", "admin"))
            assert (status != blocked) == may, (role, method, end, status)
    make(people["viewer"], setup, 403)
    make(people["analyst"], setup, 403, kind="api", schedule=None)
    people["viewer"]("DELETE", f"/triggers/{trigger}", expect=403)
    people["stranger"]("DELETE", f"/triggers/{trigger}", expect=404)
    assert people["stranger"]("GET", f"/projects/{setup['project']}/triggers") == []
    make(people["stranger"], setup, 404)
    for change in ({"schedule": None}, {"kind": "api"}, {"dataset_id": None}, {"setup_run_id": None}, {"schedule": {"every": "cron", "cron": "* * * * *"}},
                   {"plan_revision_id": str(uuid.uuid4())}, {"kind": "arrival", "schedule": None, "check_minutes": 15}):
        make(developer, setup, 422, **change)
    make(developer, setup, 404, setup_run_id=str(uuid.uuid4()))
    developer("POST", f"/triggers/{trigger}/token", expect=409)
    assert developer("POST", f"/triggers/{trigger}/pause")["pause_reason"] == "Paused by developer of north."


async def test_a_restore_does_not_bring_back_what_was_taken_away(people, setup, table, drain):
    admin, tables = people["admin"], ("approved_hosts", "connections", "import_sources", "triggers")
    host = admin("POST", "/connection-hosts", {"host": HOST, "port": 7000}, 201)["id"]
    doomed = admin("POST", "/connections", {"name": "Doomed", "kind": "postgresql", "host": HOST, "port": PG, "database": "feed", "username": "postgres", "password": SECRET,
                                            "tls": "off"}, 201)["id"]
    connection = admin("POST", "/connections", {"name": "Kept", "kind": "postgresql", "host": HOST, "port": PG, "database": "feed", "username": "postgres", "password": SECRET,
                                                "tls": "off"}, 201)["id"]
    await drain()
    source = admin("POST", f"/projects/{setup['project']}/sources", {"connection_id": doomed, "name": "rows", "schema_name": "public", "table_name": "rows"}, 201)["id"]
    await drain()
    reading = make(admin, setup, name="Reads it", dataset_id=None, setup_run_id=None, source_id=source)["trigger"]["id"]
    gone = make(admin, setup, name="Gone")["trigger"]["id"]
    called = make(admin, setup, name="Called", kind="api", schedule=None)
    with tx() as conn:
        backup = {t: conn.execute(f"SELECT to_jsonb(x)::text AS row FROM {t} x").fetchall() for t in tables}
        last = conn.execute("SELECT max(id) AS id FROM audit_events").fetchone()["id"]
    admin("DELETE", f"/triggers/{gone}", expect=204)
    admin("DELETE", f"/triggers/{called['trigger']['id']}/token", expect=204)
    admin("DELETE", f"/connections/{doomed}", expect=204)
    admin("DELETE", f"/connection-hosts/{host}", expect=204)
    ledger = [item for item in deletions.export() if "action" in item]
    ledger.append(ledger[0] | {"action": "trigger.delete", "tenant_id": str(uuid.uuid4()), "event": "0"})  # an organization newer than the backup

    with psycopg.connect(ADMIN + "/luna_test") as conn:  # the backup comes back: old rows, and a log that ends earlier
        conn.execute("SET session_replication_role = replica")
        conn.execute("DELETE FROM audit_events WHERE id > %s", (last,))
        conn.execute("DELETE FROM outbox WHERE key LIKE '%:deleted'")
        for name in tables:
            conn.execute(f"DELETE FROM {name}")
            for item in backup[name]:
                conn.execute(f"INSERT INTO {name} SELECT * FROM jsonb_populate_record(NULL::{name}, %s::jsonb)", (item["row"],))
    assert admin("GET", f"/connections/{doomed}")["name"] == "Doomed"

    assert deletions.reapply(ledger) == 4
    admin("GET", f"/connections/{doomed}", expect=404)
    assert host not in [h["id"] for h in admin("GET", "/connections")["hosts"]]
    left = {t["id"]: t for t in admin("GET", f"/projects/{setup['project']}/triggers")}
    assert gone not in left and left[reading]["status"] == "paused" and not left[called["trigger"]["id"]]["has_token"]
    people["outside"]("POST", f"/triggers/{called['trigger']['id']}/call", expect=401, headers={"Authorization": f"Bearer {called['token']}"})
    with tx() as conn:
        assert conn.execute("SELECT 1 FROM outbox WHERE key = %s AND done_at IS NULL", (f"{gone}:deleted",)).fetchone()
    assert admin("GET", f"/connections/{connection}")["name"] == "Kept" and deletions.reapply(ledger) == 0
