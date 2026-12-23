"""Run timelines, the System page, alerts and the Temporal gate, on an empty PostgreSQL server.

    LUNA_TEST_DATABASE_URL=postgresql://luna:test@127.0.0.1:55491/luna uv run pytest tests/database
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).parents[2]
SERVER = os.environ.get("LUNA_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not SERVER, reason="LUNA_TEST_DATABASE_URL is not set")
OK = {"bytes": 5, "connections": 2, "connections_allowed": 100}


def forget() -> None:
    from luna_platform.db import pool
    from luna_platform.settings import settings

    pool.cache_clear()
    settings.cache_clear()


@pytest.fixture(scope="module", autouse=True)
def database():
    name = f"luna_observe_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(SERVER, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    before = dict(os.environ)
    os.environ.update({
        "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": f"{SERVER.rsplit('/', 1)[0]}/{name}", "LUNA_S3_ENDPOINT": "http://127.0.0.1:1",
        "LUNA_S3_BUCKET": "test", "LUNA_S3_ACCESS_KEY": "test", "LUNA_S3_SECRET_KEY": "test", "LUNA_TEMPORAL_ADDRESS": "127.0.0.1:1", "LUNA_SIGNING_KEY": "k" * 40,
        "LUNA_ALLOWED_HOSTS": "testserver", "LUNA_TEMPORAL_UI": "on", "LUNA_CONNECTOR_ALLOW": "*", "LUNA_CONNECTION_KEYS": "ab" * 32})
    forget()
    from luna_platform.db import pool
    from luna_platform.migrate import apply

    assert "0012_observability.sql" in apply(ROOT / "db/migrations")
    yield
    pool().close()
    os.environ.clear()
    os.environ.update(before)
    forget()
    with psycopg.connect(SERVER, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def run_sql(sql: str, *params):
    from luna_platform.db import tx

    with tx() as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


class Organization:
    def __init__(self, name: str):
        self.id = run_sql("INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING id", name.lower() + uuid.uuid4().hex[:6], name)[0]["id"]
        self.admin = self.person("admin")

    def person(self, role: str) -> dict:
        user = run_sql("INSERT INTO users (issuer, subject, display_name) VALUES ('local', %s, %s) RETURNING id", uuid.uuid4().hex, f"The {role}")[0]["id"]
        run_sql("INSERT INTO memberships (tenant_id, user_id, role) VALUES (%s, %s, %s)", self.id, user, role)
        token = uuid.uuid4().hex
        run_sql("INSERT INTO sessions (token_hash, tenant_id, user_id, csrf_token, expires_at) VALUES (%s, %s, %s, 'c', now() + interval '1 hour')",
                hashlib.sha256(token.encode()).digest(), self.id, user)
        return {"user": user, "headers": {"cookie": f"luna_session={token}", "x-csrf-token": "c"}}

    def run(self, status: str = "running", minutes_ago: int = 0) -> str:
        user = self.admin["user"]
        project = run_sql("INSERT INTO projects (tenant_id, name, created_by) VALUES (%s, 'P', %s) RETURNING id", self.id, user)[0]["id"]
        dataset = run_sql("INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, 'salaries.csv') RETURNING id", self.id, project)[0]["id"]
        upload = run_sql("INSERT INTO uploads (tenant_id, project_id, dataset_name, file_format, declared_bytes, storage_key, created_by, expires_at)"
                         " VALUES (%s, %s, 'salaries.csv', 'csv', 1, %s, %s, now()) RETURNING id", self.id, project, uuid.uuid4().hex, user)[0]["id"]
        version = run_sql("INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, status, created_by)"
                          " VALUES (%s, %s, %s, 1, 'csv', 1, 'x', 'k', 'ready', %s) RETURNING id", self.id, dataset, upload, user)[0]["id"]
        return str(run_sql("INSERT INTO runs (tenant_id, project_id, dataset_version_id, mode, status, budget, policy, created_by, created_at, started_at)"
                           " VALUES (%s, %s, %s, 'luna', %s, '{}', '{}', %s, now() - make_interval(mins => %s), now()) RETURNING id",
                           self.id, project, version, status, user, minutes_ago)[0]["id"])

    def attempt(self, run: str, outcome: str, code: str | None = None, number: int = 1, node: str = "explore") -> None:
        run_sql("INSERT INTO node_states (tenant_id, run_id, node_id, kind, state) VALUES (%s, %s, %s, 'explore', 'completed') ON CONFLICT DO NOTHING", self.id, run, node)
        run_sql("INSERT INTO node_attempts (tenant_id, run_id, node_id, attempt, worker, outcome, error_code, queue_seconds, started_at, finished_at)"
                " VALUES (%s, %s, %s, %s, 'w', %s, %s, 0.5, now() - interval '10 seconds', now())", self.id, run, node, number, outcome, code)


@pytest.fixture(scope="module")
def client(database):
    from fastapi.testclient import TestClient

    from luna_api.main import app

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def first(database):
    return Organization("First")


@pytest.fixture(scope="module")
def second(first):
    return Organization("Second")


@pytest.fixture(autouse=True)
def clean(database):
    run_sql("DELETE FROM alerts")
    run_sql("DELETE FROM alert_rules")
    run_sql("DELETE FROM component_checks")


def checked(**changes):
    from luna_platform.health import Checked, record

    published = (datetime.now(UTC) - timedelta(days=9)).isoformat()
    results = {
        "database": Checked("ok", None, 0.002, OK), "storage": Checked("ok", None, 0.01, {"disk_total": 1000, "disk_free": 50}),
        "scanner": Checked("ok", None, 0.01, {"version": "ClamAV 1", "signatures_at": published}), "temporal": Checked("ok", None, 0.01, {"version": "1", "history_seconds": 86400}),
        "queue.ingest": Checked("ok", None, 0.01, {"workers": 1, "last_poll": published, "waiting": 2, "oldest_seconds": 3.5}),
    } | changes
    record(results)


# --- who may see what -------------------------------------------------------------------------

def test_only_developers_and_admins_of_the_first_organization_reach_temporal(client, first, second):
    def door(person):
        return client.get("/api/v1/system/temporal-access", headers=person["headers"]).status_code

    assert door(first.admin) == door(first.person("developer")) == 204
    assert {door(first.person(role)) for role in ("viewer", "analyst", "reviewer")} == {403}
    assert door(second.admin) == door(second.person("developer")) == 403
    assert client.get("/api/v1/system/temporal-access").status_code == 401
    run = second.run()
    assert client.get(f"/api/v1/runs/{run}/timeline", headers=second.admin["headers"]).json()["workflow_url"] is None
    assert client.get("/api/v1/system", headers=second.admin["headers"]).json()["temporal"] == "not_owner"


def test_the_dashboard_can_be_switched_off(client, first, monkeypatch):
    from luna_platform.settings import settings

    monkeypatch.setenv("LUNA_TEMPORAL_UI", "off")
    settings.cache_clear()
    assert client.get("/api/v1/system/temporal-access", headers=first.admin["headers"]).status_code == 403
    monkeypatch.setenv("LUNA_TEMPORAL_UI", "on")
    settings.cache_clear()


def test_roles_on_every_route(client, first):
    allowed = {"system": ("developer", "admin"), "system/activity": ("developer", "admin"), "alerts": ("developer", "admin")}
    for role in ("viewer", "analyst", "reviewer", "developer", "admin"):
        headers = first.person(role)["headers"]
        for path, roles in allowed.items():
            assert client.get(f"/api/v1/{path}", headers=headers).status_code == (200 if role in roles else 403), (role, path)
        changed = client.put("/api/v1/alerts/rules/stuck_work", json={"enabled": True, "threshold": 30}, headers=headers)
        assert changed.status_code == (200 if role == "admin" else 403)


# --- timeline ---------------------------------------------------------------------------------

def test_a_timeline_holds_every_attempt_in_order(client, first, second):
    from luna_platform import worklog
    from luna_platform.db import tx

    run = first.run()
    with tx() as conn:
        lost = worklog.begin(conn, str(first.id), "plan_initial", run, 1, "w1", 0.2, run)
        again = worklog.begin(conn, str(first.id), "plan_initial", run, 2, "w2", 0.1, run)
        worklog.end(conn, again, "committed")
        worklog.end(conn, lost, "failed")  # its worker comes back too late to change the record
    first.attempt(run, "failed", "job_crashed")
    first.attempt(run, "committed", number=2)
    seen = client.get(f"/api/v1/runs/{run}/timeline", headers=first.person("viewer")["headers"]).json()
    assert [(a["source"], a["step"], a["outcome"]) for a in seen["attempts"] if a["source"] == "work"] == [("work", "plan_initial", "lost"), ("work", "plan_initial", "committed")]
    assert {(a["attempt"], a["outcome"], a["error_code"]) for a in seen["attempts"] if a["source"] == "stage"} == {(1, "failed", "job_crashed"), (2, "committed", None)}
    assert seen["workflow_url"] is None  # a viewer
    assert client.get(f"/api/v1/runs/{run}/timeline", headers=first.admin["headers"]).json()["workflow_url"] == f"/temporal/namespaces/default/workflows/run-{run}"
    assert client.get(f"/api/v1/runs/{run}/timeline", headers=second.admin["headers"]).status_code == 404


# --- system -----------------------------------------------------------------------------------

def test_figures_that_cannot_be_read_are_absent_not_zero(client, first):
    from luna_platform.health import Checked

    empty = client.get("/api/v1/system", headers=first.admin["headers"]).json()
    assert empty["late"] and empty["checked_at"] is None and empty["disk"] is None and empty["components"] == []
    checked(storage=Checked("ok", None, 0.01, {}), scanner=Checked("down", "no_answer"), **{"queue.train": Checked("down", "no_worker", None, {"workers": 0, "last_poll": None, "waiting": 4, "oldest_seconds": 9})})
    seen = client.get("/api/v1/system", headers=first.admin["headers"]).json()
    assert not seen["late"] and seen["disk"] is None and seen["signatures_at"] is None and seen["database"] == OK
    assert {c["component"]: (c["state"], c["reason"]) for c in seen["components"]}["scanner"] == ("down", "no_answer")
    assert {q["queue"]: (q["state"], q["waiting"]) for q in seen["queues"]} == {"ingest": ("ok", 2), "train": ("down", 4)}


def test_since_marks_the_change_of_state(database):
    from luna_platform.health import Checked

    checked()
    run_sql("UPDATE component_checks SET since = now() - interval '1 hour'")
    checked(temporal=Checked("down", "no_answer"))
    since = {r["component"]: r["age"].total_seconds() for r in run_sql("SELECT component, now() - since AS age FROM component_checks")}
    assert since["temporal"] < 60 < since["database"]


def test_activity_counts_only_this_organization(client, first, second):
    mine, theirs = first.run(), second.run()
    for _ in range(2):
        first.attempt(mine, "failed", "storage_unavailable")
    first.attempt(mine, "lost")
    second.attempt(theirs, "failed", "job_timeout")
    run_sql("INSERT INTO model_calls (tenant_id, run_id, purpose, model, outcome, error_code, seconds, input_tokens, output_tokens) VALUES (%s, %s, 'plan', 'openai/x', 'ok', NULL, 2, 900, 100),"
            " (%s, %s, 'plan', 'openai/x', 'failed', 'timeout', 4, NULL, NULL)", first.id, mine, first.id, mine)
    for days in (1, 7, 30):
        seen = client.get(f"/api/v1/system/activity?days={days}", headers=first.admin["headers"]).json()
        codes = {f["code"]: f["count"] for f in seen["failures"]}
        assert codes["storage_unavailable"] == 2 and codes["worker_lost"] >= 1 and "job_timeout" not in codes
        assert [(m["model"], m["calls"], m["failed"], m["input_tokens"], m["last_error"]) for m in seen["models"]] == [("openai/x", 2, 1, 900, "timeout")]
    assert client.get("/api/v1/system/activity?days=31", headers=first.admin["headers"]).status_code == 422


# --- services that take their work from PostgreSQL ----------------------------------------------

def test_a_service_that_reads_rows_is_measured_like_a_worker(client, first):
    from luna_platform import health

    run_sql("DELETE FROM worker_heartbeats")
    run_sql("INSERT INTO worker_heartbeats (worker, queues, seen_at) VALUES ('a', '{agent}', now()), ('m', '{memory}', now() - interval '10 minutes')")
    run_sql("INSERT INTO luna_requests (tenant_id, kind, status, created_at) VALUES (%s, 'plan', 'queued', now() - interval '20 seconds'), (%s, 'tool', 'queued', now()), (%s, 'tool', 'active', now())",
            first.id, first.id, first.id)
    agent = health.rows("agent")
    assert (agent["workers"], agent["waiting"]) == (1, 1) and agent["oldest_seconds"] >= 20
    found = {}
    for role in ("memory", "tools"):
        with pytest.raises(health.Down) as down:
            health.rows(role)
        assert down.value.reason == "no_worker"
        found[role] = down.value.detail
    assert found["tools"]["last_poll"] is None and found["tools"]["waiting"] == 1
    assert found["memory"]["last_poll"] and found["memory"]["waiting"] == 0 and found["memory"]["oldest_seconds"] is None
    checked(**{"queue.agent": health.Checked("ok", None, 0.01, agent), "queue.memory": health.Checked("down", "no_worker", None, found["memory"])})
    seen = {q["queue"]: q for q in client.get("/api/v1/system", headers=first.admin["headers"]).json()["queues"]}
    assert (seen["agent"]["state"], seen["agent"]["waiting"], seen["memory"]["state"], seen["memory"]["workers"]) == ("ok", 1, "down", 0)


# --- imports ----------------------------------------------------------------------------------

def an_import(org, status="running", minutes_ago=0):
    from luna_platform.sealing import seal

    user, name = org.admin["user"], uuid.uuid4().hex
    project = run_sql("INSERT INTO projects (tenant_id, name, created_by) VALUES (%s, 'I', %s) RETURNING id", org.id, user)[0]["id"]
    row = run_sql("INSERT INTO connections (tenant_id, name, kind, host, port, database_name, username, secret, key_id, check_id, check_status, created_by)"
                  " VALUES (%s, %s, 'postgresql', 'db.example.com', 5432, 'd', 'u', 'x', 'x', %s, 'running', %s) RETURNING *", org.id, name, uuid.uuid4(), user)[0]
    secret, key = seal("secret", row)
    run_sql("UPDATE connections SET secret = %s, key_id = %s WHERE id = %s", secret, key, row["id"])
    source = run_sql("INSERT INTO import_sources (tenant_id, project_id, connection_id, name, table_name, created_by) VALUES (%s, %s, %s, %s, 't', %s) RETURNING id",
                     org.id, project, row["id"], name, user)[0]["id"]
    made = run_sql("INSERT INTO imports (tenant_id, source_id, status, requested_by, created_at) VALUES (%s, %s, %s, %s, now() - make_interval(mins => %s)) RETURNING id",
                   org.id, source, status, user, minutes_ago)[0]["id"]
    return row, str(made)


def test_imports_are_counted_and_noticed_when_stuck(client, first, second):
    from luna_platform import alerts
    from luna_platform.health import Checked

    run_sql("UPDATE runs SET status = 'completed'")
    checked(**{"queue.connect": Checked("ok", None, 0.01, {"workers": 1})})
    an_import(second, minutes_ago=90)
    for status in ("running", "queued", "failed"):
        an_import(first, status, minutes_ago=60)
    seen = client.get("/api/v1/system", headers=first.admin["headers"]).json()
    assert seen["work"]["imports_working"] == 2 and {q["queue"]: q["running"] for q in seen["queues"]}["connect"] == 1
    rule(client, first.admin, "stuck_work", 30)
    alerts.evaluate()
    assert open_alerts(client, first.admin)["stuck_work", "imports"]["detail"]["count"] == 2
    run_sql("UPDATE imports SET status = 'failed'")
    alerts.evaluate()
    assert open_alerts(client, first.admin) == {}


async def test_connector_work_is_recorded_with_its_outcome(first, monkeypatch):
    import contextlib

    from temporalio.testing import ActivityEnvironment

    from luna_activities import connect
    from luna_domain.errors import ErrorCode, LunaError
    from luna_workflows.messages import CheckRef, ImportRef

    class Source:
        def catalog(self):
            return []

    @contextlib.contextmanager
    def reached(_row):
        yield Source()

    def refused(_row):
        raise LunaError(ErrorCode.SOURCE_NOT_FOUND, "It is not there.")

    def recorded(subject):
        return [(r["work"], r["outcome"], r["error_code"], r["finished_at"] is not None) for r in run_sql("SELECT * FROM work_attempts WHERE subject = %s AND tenant_id = %s", subject, first.id)]

    good, _ = an_import(first)
    bad, unread = an_import(first)
    monkeypatch.setattr(connect, "connect", reached)
    assert await ActivityEnvironment().run(connect.check_connection, CheckRef(str(first.id), str(good["id"]), str(good["check_id"]))) == "ok"
    monkeypatch.setattr(connect, "connect", refused)
    assert await ActivityEnvironment().run(connect.check_connection, CheckRef(str(first.id), str(bad["id"]), str(bad["check_id"]))) == "failed"
    assert await ActivityEnvironment().run(connect.import_source, ImportRef(str(first.id), unread)) == "failed"
    assert recorded(good["check_id"]) == [("check_connection", "committed", None, True)]
    assert recorded(bad["check_id"]) == [("check_connection", "failed", "source_not_found", True)]
    assert recorded(unread) == [("import_source", "failed", "source_not_found", True)]


# --- alerts -----------------------------------------------------------------------------------

def rule(client, person, kind, threshold, enabled=True):
    return client.put(f"/api/v1/alerts/rules/{kind}", json={"enabled": enabled, "threshold": threshold}, headers=person["headers"])


def open_alerts(client, person):
    return {(a["kind"], a["subject"]): a for a in client.get("/api/v1/alerts", headers=person["headers"]).json()["alerts"] if a["resolved_at"] is None}


def test_nothing_is_watched_until_an_admin_asks(client, first):
    from luna_platform import alerts

    checked()
    first.run(minutes_ago=600)
    alerts.evaluate()
    view = client.get("/api/v1/alerts", headers=first.admin["headers"]).json()
    assert view["alerts"] == [] and not any(r["enabled"] for r in view["rules"]) and all(r["available"] for r in view["rules"])


def test_an_alert_opens_once_and_closes_when_its_cause_is_gone(client, first, monkeypatch):
    from luna_platform import alerts

    told = []
    monkeypatch.setattr(alerts, "CHANNELS", [lambda _conn, event, alert: told.append((event, alert["kind"]))])
    run_sql("UPDATE runs SET status = 'completed'")
    run = first.run(minutes_ago=60)
    paused = first.run("paused", minutes_ago=60)
    assert rule(client, first.admin, "stuck_work", 30).status_code == 200
    alerts.evaluate()
    alerts.evaluate()
    seen = open_alerts(client, first.admin)
    assert ("stuck_work", run) in seen and ("stuck_work", paused) not in seen and told == [("opened", "stuck_work")]
    taken = client.post(f"/api/v1/alerts/{seen['stuck_work', run]['id']}/acknowledge", headers=first.admin["headers"]).json()
    assert taken["acknowledged_by"] == "The admin"
    run_sql("UPDATE runs SET status = 'completed' WHERE id = %s", run)
    alerts.evaluate()
    assert open_alerts(client, first.admin) == {} and told[-1] == ("resolved", "stuck_work")


def test_shared_parts_are_watched_by_the_owner_only(client, first, second):
    from luna_platform import alerts
    from luna_platform.health import Checked

    checked(temporal=Checked("down", "no_answer"))
    run_sql("UPDATE component_checks SET since = now() - interval '10 minutes' WHERE component = 'temporal'")
    for kind, threshold in (("component_down", 5), ("disk_low", 10), ("old_signatures", 7)):
        assert rule(client, first.admin, kind, threshold).status_code == 200
        assert rule(client, second.admin, kind, threshold).status_code == 403
        # Even a rule stored some other way raises nothing for them.
        run_sql("INSERT INTO alert_rules (tenant_id, kind, enabled, threshold, updated_by) VALUES (%s, %s, true, %s, %s)", second.id, kind, threshold, second.admin["user"])
    alerts.evaluate()
    assert set(open_alerts(client, first.admin)) == {("component_down", "temporal"), ("disk_low", "storage"), ("old_signatures", "scanner")}
    assert open_alerts(client, second.admin) == {}
    rule(client, first.admin, "disk_low", 10, enabled=False)
    alerts.evaluate()
    assert ("disk_low", "storage") not in open_alerts(client, first.admin)


def test_repeated_failures_and_limits(client, first, second):
    from luna_platform import alerts

    run = second.run()
    for _ in range(3):
        second.attempt(run, "failed", "checksum_mismatch")
    assert rule(client, second.admin, "repeated_failures", 3).status_code == 200
    alerts.evaluate()
    assert open_alerts(client, second.admin)["repeated_failures", "checksum_mismatch"]["detail"]["count"] == 3
    assert rule(client, second.admin, "repeated_failures", 1).status_code == 422
    assert rule(client, second.admin, "unknown", 3).status_code == 404


# --- request ids ------------------------------------------------------------------------------

def test_a_request_id_reaches_the_answer_the_log_and_the_work_it_starts(client, first, capsys):
    import json

    from luna_platform import logs
    from luna_platform.db import enqueue, tx

    logs.configure()
    given = uuid.uuid4().hex
    answer = client.get(f"/api/v1/runs/{uuid.uuid4()}", headers=first.admin["headers"] | {"x-request-id": given})
    assert answer.json()["correlation_id"] == answer.headers["x-correlation-id"] == given
    line = next(json.loads(row) for row in capsys.readouterr().out.splitlines() if given in row)
    assert line["event"] == "request" and line["route"] == "/api/v1/runs/{run_id}" and line["status"] == 404
    forged = client.get("/api/v1/session", headers=first.admin["headers"] | {"x-request-id": "salaries.csv\n"}).headers["x-correlation-id"]
    assert len(forged) == 32 and forged != given
    too_large = client.post("/api/v1/projects", content=b"x" * 1_100_000, headers=first.admin["headers"] | {"x-request-id": given})
    assert too_large.status_code == 413 and too_large.json()["correlation_id"] == given
    with logs.bound(request_id=given), tx() as conn:
        enqueue(conn, first.id, "start_run", given)
    assert run_sql("SELECT payload FROM outbox WHERE key = %s", given)[0]["payload"] == {"request_id": given}
