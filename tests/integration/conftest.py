"""The API and the activities against real servers, without Temporal: `drain` does what the workflows would.

Start the servers first: python tests/integration/servers.py up postgres storage
"""

from __future__ import annotations

import dataclasses
import os
import socket
import uuid
from pathlib import Path

import pytest
from fastapi import Request
from servers import CERTS, HOST, SECRET, SERVERS

PG, S3 = SERVERS["postgres"][0], SERVERS["storage"][0]
ROOT = Path(__file__).resolve().parents[2]
ADMIN = f"postgresql://postgres:{SECRET}@127.0.0.1:{PG}"
os.environ |= {
    "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": f"{ADMIN}/luna_test", "LUNA_S3_ENDPOINT": f"http://127.0.0.1:{S3}", "LUNA_S3_BUCKET": "luna",
    "LUNA_S3_ACCESS_KEY": "tests", "LUNA_S3_SECRET_KEY": SECRET, "LUNA_TEMPORAL_ADDRESS": f"127.0.0.1:{SERVERS['temporal'][0]}", "LUNA_SIGNING_KEY": "k" * 32,
    "LUNA_CONNECTOR_ALLOW": f"{HOST}:*", "LUNA_CONNECTION_KEYS": "a1" * 32,
    "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("packages", "apps/worker")),  # for the inspection's own process
}


def is_up(name: str) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", SERVERS[name][0])) == 0


def needs(name: str):
    return pytest.mark.skipif(not is_up(name), reason=f"servers.py up {name}")


@pytest.fixture(scope="session")
def ca() -> str:
    return (CERTS / "ca.crt").read_text()


TENANTS = {"north": "North Supply", "south": "South Supply"}
ROLES = ("viewer", "analyst", "reviewer", "developer", "admin")


@pytest.fixture(scope="session")
def stack() -> dict:
    """An empty database with every migration, two organizations with one person per role, and a bucket."""
    if not (is_up("postgres") and is_up("storage")):
        pytest.skip("servers.py up postgres storage")
    import psycopg

    from luna_api.auth import Principal
    from luna_domain.contracts import Role
    from luna_platform.migrate import apply
    from luna_platform.storage import storage

    with psycopg.connect(ADMIN + "/postgres", autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS luna_test WITH (FORCE)")
        conn.execute("CREATE DATABASE luna_test")
    assert "0006_connections_triggers.sql" in apply(ROOT / "db/migrations")
    storage().ensure_bucket()
    people = {}
    with psycopg.connect(ADMIN + "/luna_test") as conn:
        conn.execute("ALTER TABLE memberships DROP CONSTRAINT IF EXISTS memberships_role_check")  # until the accounts migration names the new roles
        for slug, name in TENANTS.items():
            tenant = conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING id", (slug, name)).fetchone()[0]
            for role in ROLES:
                user = conn.execute("INSERT INTO users (issuer, subject, display_name) VALUES ('tests', %s, %s) RETURNING id", (f"{slug}-{role}", f"{role} of {slug}")).fetchone()[0]
                conn.execute("INSERT INTO memberships (tenant_id, user_id, role) VALUES (%s, %s, %s)", (tenant, user, role))
                people[f"{slug}-{role}"] = Principal(str(tenant), name, str(user), f"{role} of {slug}", Role(role), False, False, "", b"")
    return people


class Person:
    """Calls the API as somebody. How people sign in is tested elsewhere, so the identity is put in place directly."""

    def __init__(self, subject: str, principal: object):
        from fastapi.testclient import TestClient

        from luna_api.main import app

        self.principal, self.http = principal, TestClient(app, base_url="http://localhost", headers={"x-person": subject})

    def __call__(self, method: str, path: str, body: object = None, expect: int = 200, **kw):
        response = self.http.request(method, "/api/v1" + path, json=body, **kw)
        assert response.status_code == expect, response.text
        return response.json() if response.content else None


@pytest.fixture(scope="session")
def people(stack):
    from luna_api.auth import current
    from luna_api.main import app
    from luna_domain.errors import ErrorCode, LunaError

    def who(request: Request):
        if (name := request.headers.get("x-person")) not in stack:
            raise LunaError(ErrorCode.UNAUTHENTICATED, "Sign in to continue.")
        return stack[name]

    app.dependency_overrides[current] = who
    made = {role: Person(f"north-{role}", stack[f"north-{role}"]) for role in ROLES} | {"stranger": Person("south-admin", stack["south-admin"]), "outside": Person("", None)}
    for port in (PG, S3):
        made["admin"]("POST", "/connection-hosts", {"host": HOST, "port": port}, 201)
    yield made
    app.dependency_overrides.clear()


@pytest.fixture
def project(people) -> str:
    return people["analyst"]("POST", "/projects", {"name": f"Imports {uuid.uuid4().hex[:6]}"}, 201)["id"]


@pytest.fixture(autouse=True)
def reach_loopback(monkeypatch):
    """The address rules always refuse loopback, where the test servers are. Only this stand-in replaces them."""
    from luna_activities import connect
    from luna_connect.egress import Target

    monkeypatch.setattr(connect, "resolve", lambda host, port: Target(host, port, "127.0.0.1"))


@pytest.fixture
def drain(stack):
    """Carry out queued work as the dispatcher and workflows do, until none is left."""
    from temporalio.exceptions import ApplicationError
    from temporalio.testing import ActivityEnvironment

    from luna_activities import connect, intake
    from luna_platform import triggers
    from luna_platform.db import set_run_status, tx
    from luna_workflows.messages import CheckRef, DatasetRef, ImportRef

    async def run(run_ends: str = "completed", only: set[str] | None = None) -> list[str]:
        done, waiting, env = [], [], ActivityEnvironment()
        env.info = dataclasses.replace(env.info, attempt=3)  # the last one, which records why it failed
        while True:
            with tx() as conn:
                item = conn.execute("UPDATE outbox SET done_at = now() WHERE id = (SELECT id FROM outbox WHERE done_at IS NULL AND (%s::text[] IS NULL OR topic = ANY(%s))"
                                    " ORDER BY id LIMIT 1) RETURNING *", (only and list(only), only and list(only))).fetchone()
            if item is None:
                for firing in list(waiting):
                    with tx() as conn:
                        if triggers.advance(conn, *firing) == "done":
                            waiting.remove(firing)
                with tx() as conn:
                    more = conn.execute("SELECT 1 FROM outbox WHERE done_at IS NULL AND (%s::text[] IS NULL OR topic = ANY(%s))", (only and list(only), only and list(only))).fetchone()
                if more:
                    continue
                assert not waiting
                return done
            tenant, key = str(item["tenant_id"]), item["key"]
            done.append(item["topic"])
            match item["topic"]:
                case "check_connection":
                    await env.run(connect.check_connection, CheckRef(tenant, item["payload"]["connection_id"], key))
                case "start_import":
                    await env.run(connect.import_source, ImportRef(tenant, key))
                case "start_intake":
                    for left in (2, 1, 0):  # the workflow retries too: polars misreads the processor now and then on Windows
                        try:
                            await env.run(intake.inspect_upload, DatasetRef(tenant, key))
                            break
                        except ApplicationError as exc:
                            if exc.type != "internal" or not left:
                                raise
                case "fire_trigger":
                    with tx() as conn:
                        triggers.begin(conn, tenant, key)
                    waiting.append((tenant, key))
                case "start_run":
                    with tx() as conn:
                        set_run_status(conn, tenant, key, run_ends, "internal" if run_ends == "failed" else None)

    return run
