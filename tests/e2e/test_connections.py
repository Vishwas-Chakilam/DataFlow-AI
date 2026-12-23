"""A real database beside the stack: connect, import, and let an analysis repeat by itself."""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator

import pytest
from client import BASE, PROJECT, ApiError, Luna
from conftest import compose

IMAGE = "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
SOURCE = f"{PROJECT}-e2e-source"
PASSWORD = f"canary-{uuid.uuid4().hex}"
ROWS = 400


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-500:]
    return done.stdout.strip()


def shop(statement: str) -> str:
    return docker("exec", SOURCE, "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-Atc", statement)


def until(read, done, seconds: float = 120):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if done(value := read()):
            return value
        time.sleep(1)
    raise AssertionError(value)


@pytest.fixture(scope="module")
def source() -> Iterator[None]:
    """Only the connector shares a network with this database."""
    subprocess.run(["docker", "rm", "-f", SOURCE], capture_output=True)
    docker("run", "-d", "--name", SOURCE, "--memory", "256m", "--network", f"{PROJECT}_egress", "-e", f"POSTGRES_PASSWORD={uuid.uuid4().hex}", IMAGE)
    try:
        for _ in range(60):  # the image restarts the server once while it sets up, so ask over the network it listens on last
            if subprocess.run(["docker", "exec", SOURCE, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True).returncode == 0:
                break
            time.sleep(1)
        shop("CREATE TABLE orders (id bigint PRIMARY KEY, amount numeric(12,2), placed_on date, region text);"
             f" INSERT INTO orders SELECT n, n * 1.25, date '2026-01-01' + (n % 90)::int, (array['north','south','west'])[1 + n % 3] FROM generate_series(1, {ROWS}) n;"
             f" CREATE ROLE reader LOGIN PASSWORD '{PASSWORD}'; GRANT SELECT ON orders TO reader; CREATE TABLE salaries (id int)")
        yield
    finally:
        subprocess.run(["docker", "rm", "-f", SOURCE], capture_output=True)


@pytest.fixture(scope="module")
def connection(source) -> dict:
    admin = Luna("admin")
    admin.post("/connection-hosts", {"host": SOURCE, "port": 5432})
    made = admin.post("/connections", {"name": f"Shop {uuid.uuid4().hex[:6]}", "kind": "postgresql", "host": SOURCE, "port": 5432, "database": "postgres",
                                       "username": "reader", "password": PASSWORD, "tls": "off"})
    checked = until(lambda: admin.get(f"/connections/{made['id']}"), lambda c: c["check_status"] != "running")
    assert checked["check_status"] == "ok", checked["check_message"]
    return checked


@pytest.fixture(scope="module")
def imported(connection) -> dict:
    developer = Luna("developer")
    tables = developer.get(f"/connections/{connection['id']}/tables")
    assert [t["table"] for t in tables] == ["orders"], "only what the account may read"
    project = developer.project("Connections")
    made = developer.post(f"/projects/{project}/sources", {"connection_id": connection["id"], "name": "orders", "schema_name": "public", "table_name": "orders", "cursor_column": "id"})
    done = until(lambda: developer.get(f"/projects/{project}/sources")[0], lambda s: s["last_import"]["status"] not in ("queued", "running"))["last_import"]
    assert (done["status"], done["row_count"]) == ("imported", ROWS), done
    version = developer.wait_dataset(done["dataset_version_id"])
    assert version["status"] == "ready" and version["origin"]["connection"] == connection["name"]
    return {"project": project, "source": made["id"], "version": version["id"]}


@pytest.mark.parametrize("host", ["postgres", "storage", "temporal", "api", "localhost", "127.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
def test_the_stack_itself_is_never_reachable(host):
    with pytest.raises(ApiError) as refused:
        Luna("admin").post("/connection-hosts", {"host": host, "port": 5432})
    assert refused.value.code == "address_not_allowed"


def test_a_name_that_leads_into_the_stack_is_refused(source):
    """The address counts, not the name: this one passes the form and is stopped by the connector."""
    address = docker("inspect", "-f", f'{{{{(index .NetworkSettings.Networks "{PROJECT}_backend").IPAddress}}}}', compose("ps", "-q", "postgres").strip())
    admin = Luna("admin")
    admin.post("/connection-hosts", {"host": address, "port": 5432})
    made = admin.post("/connections", {"name": f"Inside {uuid.uuid4().hex[:6]}", "kind": "postgresql", "host": address, "port": 5432, "database": "luna",
                                       "username": "luna", "password": "guess", "tls": "off"})
    done = until(lambda: admin.get(f"/connections/{made['id']}"), lambda c: c["check_status"] != "running")
    assert done["check_status"] == "failed" and "DataFlowAI itself" in done["check_message"]
    admin.call("DELETE", f"/connections/{made['id']}")


def test_only_an_admin_configures(connection):
    developer, viewer = Luna("developer"), Luna("viewer")
    seen = developer.get(f"/connections/{connection['id']}")
    assert seen["username"] is None and seen["has_ca"] is None
    for person, call in ((developer, lambda p: p.post(f"/connections/{connection['id']}/check")), (developer, lambda p: p.call("DELETE", f"/connections/{connection['id']}")),
                         (developer, lambda p: p.post("/connection-hosts", {"host": "db.example.test", "port": 5432})), (viewer, lambda p: p.get("/connections"))):
        with pytest.raises(ApiError) as refused:
            call(person)
        assert refused.value.status == 403
    with pytest.raises(ApiError) as hidden:
        Luna("admin", org="Second").get(f"/connections/{connection['id']}")
    assert hidden.value.status == 404


def test_runs_repeat_only_for_new_rows_and_compare(imported):
    developer = Luna("developer")
    first = developer.wait(developer.start(imported["version"], data_contract={"event_id_column": "id"}))
    trigger = developer.post(f"/projects/{imported['project']}/triggers", {
        "name": "Orders", "kind": "api", "source_id": imported["source"], "setup_run_id": first["id"]})
    path, token = f"/triggers/{trigger['trigger']['id']}", trigger["token"]

    def call(key: str, secret: str = token) -> dict:
        request = urllib.request.Request(f"{BASE}/api/v1{path}/call", method="POST", headers={"Authorization": f"Bearer {secret}", "Idempotency-Key": key})
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.load(answer)

    def ended() -> dict:
        return until(lambda: developer.get(f"{path}/firings")[0], lambda f: f["status"] not in ("queued", "running"), 240)

    with pytest.raises(urllib.error.HTTPError) as refused:
        call("a", "dfa_wrong")
    assert refused.value.code == 401

    call("first")  # its first start analyses what is there, so that later runs have something to compare with
    assert (done := ended())["status"] == "succeeded", done
    runs = [developer.get(f"/runs/{done['run_id']}")]
    call("nothing-new")
    assert ended()["status"] == "no_new_data"
    for batch in (1, 2):
        shop(f"INSERT INTO orders SELECT n, n * 2, date '2026-06-01', 'east' FROM generate_series({batch * 1000}, {batch * 1000 + 199}) n")
        started = call(f"batch-{batch}")
        assert call(f"batch-{batch}")["firing_id"] == started["firing_id"], "the same key starts nothing new"
        done = ended()
        assert done["status"] == "succeeded", done
        runs.append(developer.get(f"/runs/{done['run_id']}"))
    assert [r["baseline_run_id"] for r in runs] == [None, runs[0]["id"], runs[1]["id"]]
    developer.call("DELETE", f"{path}/token")
    with pytest.raises(urllib.error.HTTPError) as revoked:
        call("later")
    assert revoked.value.code == 401


def test_a_schedule_reaches_the_orchestrator(imported):
    developer = Luna("developer")
    made = developer.post(f"/projects/{imported['project']}/triggers", {
        "name": "Nightly import", "kind": "schedule", "source_id": imported["source"], "schedule": {"every": "day", "hour": 3, "time_zone": "Europe/Berlin"}})["trigger"]

    def known() -> bool:
        return made["id"] in compose("exec", "-T", "temporal", "temporal", "schedule", "list", "--address", "127.0.0.1:7233")

    until(known, bool, 60)
    developer.call("DELETE", f"/triggers/{made['id']}")
    until(known, lambda there: not there, 60)


def test_the_password_stays_out_of_sight(imported):
    logs = compose("logs", "--no-color", "api", "dispatcher", "orchestrator", "connector", "worker", timeout=180)
    assert PASSWORD not in logs
    dump = compose("exec", "-T", "postgres", "pg_dump", "-U", "luna", "-d", "luna", "--data-only", "-t", "connections", "-t", "audit_events", "-t", "outbox", "-t", "imports")
    assert PASSWORD not in dump and PASSWORD.encode().hex() not in dump
    history = compose("exec", "-T", "temporal", "sh", "-c", f"cat /data/temporal.db* | grep -c '{PASSWORD}' || true")
    assert history.strip() == "0"
    assert "LUNA_CONNECTION_KEYS" not in compose("exec", "-T", "worker", "env") and "LUNA_SIGNING_KEY" not in compose("exec", "-T", "connector", "env")
