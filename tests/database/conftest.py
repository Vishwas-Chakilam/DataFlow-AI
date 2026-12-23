"""Tests of the SQL itself, on an empty PostgreSQL server you start for them. Never point this at a server that holds data.

    docker run -d --rm --name luna-test-db --memory 256m -p 127.0.0.1:55491:5432 -e POSTGRES_USER=luna -e POSTGRES_PASSWORD=test postgres:17-alpine
    LUNA_TEST_DATABASE_URL=postgresql://luna:test@127.0.0.1:55491/luna uv run pytest tests/database
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

ROOT = Path(__file__).parents[2]
sys.path[:0] = [str(ROOT / "tests/unit/memory"), str(ROOT / "tests/unit/agent")]
ADMIN_URL = os.environ.get("LUNA_TEST_DATABASE_URL", "")


def pytest_collection_modifyitems(items):
    if not ADMIN_URL:
        for item in items:
            item.add_marker(pytest.mark.skip(reason="LUNA_TEST_DATABASE_URL is not set"))


@pytest.fixture(scope="session", autouse=True)
def database():
    """A fresh database per test session, dropped afterwards."""
    if not ADMIN_URL:
        yield None
        return
    name = f"luna_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    url = f"{ADMIN_URL.rsplit('/', 1)[0]}/{name}"
    os.environ.update({
        "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": url, "LUNA_S3_ENDPOINT": "http://127.0.0.1:1", "LUNA_S3_BUCKET": "test",
        "LUNA_S3_ACCESS_KEY": "test", "LUNA_S3_SECRET_KEY": "test", "LUNA_TEMPORAL_ADDRESS": "127.0.0.1:1", "LUNA_SIGNING_KEY": "test-only-" * 4,
        "LUNA_ALLOWED_HOSTS": "testserver", "LUNA_CONNECTOR_ALLOW": "*", "LUNA_CONNECTION_KEYS": "ab" * 32})
    from luna_platform.db import pool
    from luna_platform.migrate import apply
    from luna_platform.settings import settings

    settings.cache_clear()
    pool.cache_clear()
    assert "0007_memory.sql" in apply(ROOT / "db/migrations") and apply(ROOT / "db/migrations") == []
    with psycopg.connect(url, autocommit=True) as conn:  # the roles of the accounts migration, which is another change
        conn.execute("ALTER TABLE memberships DROP CONSTRAINT IF EXISTS memberships_role_check")
    yield url
    pool().close()
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def insert(conn, table: str, **values):
    names = ", ".join(values)
    return conn.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING id", tuple(values.values())).fetchone()["id"]


@pytest.fixture
def world(database):
    """An organization of its own for each test, with a neighbour, two projects and helpers to add datasets and runs."""
    from psycopg.types.json import Jsonb

    from luna_domain.contracts import Budget, Policy
    from luna_domain.graph import bootstrap_graph
    from luna_platform.db import tx

    def organization(slug: str) -> SimpleNamespace:
        with tx() as conn:
            tenant = insert(conn, "tenants", slug=f"{slug}-{uuid.uuid4().hex[:8]}", name=slug)
            user = insert(conn, "users", issuer="test", subject=uuid.uuid4().hex, display_name="Test person")
            projects = [insert(conn, "projects", tenant_id=tenant, name=n, created_by=user) for n in ("One", "Two")]
        return SimpleNamespace(id=tenant, user=user, project=projects[0], other_project=projects[1])

    def dataset(org, project=None, status="ready", columns=("invoice_id",)):
        with tx() as conn:
            upload = insert(conn, "uploads", tenant_id=org.id, project_id=project or org.project, dataset_name="d", file_format="csv", declared_bytes=1,
                            storage_key=uuid.uuid4().hex, created_by=org.user, expires_at=datetime.now(UTC))
            parent = insert(conn, "datasets", tenant_id=org.id, project_id=project or org.project, name=uuid.uuid4().hex)
            return insert(conn, "dataset_versions", tenant_id=org.id, dataset_id=parent, upload_id=upload, number=1, file_format="csv", bytes=1, sha256="x",
                          storage_key=uuid.uuid4().hex, status=status, inspection=Jsonb({"columns": list(columns)}), created_by=org.user)

    def run(org, version, project=None, **values):
        with tx() as conn:
            run_id = insert(conn, "runs", tenant_id=org.id, project_id=project or org.project, dataset_version_id=version, mode="luna", status="completed",
                            budget=Jsonb(Budget().model_dump()), policy=Jsonb(Policy().model_dump(mode="json")), created_by=org.user,
                            finished_at=datetime.now(UTC), **{k: Jsonb(v) if isinstance(v, dict) else v for k, v in values.items()})
            graph = bootstrap_graph()
            plan = insert(conn, "plan_revisions", tenant_id=org.id, source="bootstrap", run_id=run_id, number=0,
                          graph=Jsonb(graph.model_dump(mode="json")), digest=graph.digest())
            conn.execute("UPDATE runs SET plan_revision_id = %s WHERE id = %s", (plan, run_id))
            return run_id

    return SimpleNamespace(home=organization("home"), foreign=organization("foreign"), dataset=dataset, run=run)


@pytest.fixture
def memory_service(database):
    """The real memory service in this process, with word hashing in place of the sentence model."""
    import threading

    import numpy as np
    from memory_fakes import HashedEmbedder

    from luna_memory import main

    hashed, stop = HashedEmbedder(), threading.Event()
    service = main.Service(lambda text: np.array(hashed([text])[0], dtype="<f4").tobytes(), hashed.model)
    threads = [threading.Thread(target=main.run, args=(step, stop)) for step in (service.answer, lambda: service.embed_missing() + service.sync())]
    for thread in threads:
        thread.start()
    yield service
    stop.set()
    for thread in threads:
        thread.join(15)
