"""A small real installation: PostgreSQL, a folder for files, and the product's own activities run one after another.

Set LUNA_TEST_DATABASE_URL to an empty database that may be erased. Without it these tests are skipped.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import random
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from temporalio.testing import ActivityEnvironment

from luna_activities.intake import inspect_upload
from luna_activities.nodes import execute_node
from luna_activities.runs import begin_run, plan_run, set_status
from luna_domain.assistant import RunSetup
from luna_domain.contracts import DataContract, PredictionContract, Role
from luna_platform import assistant_memory, conversations
from luna_platform.accounts import ISSUER
from luna_platform.db import Row, tx
from luna_platform.identity import Principal, load_principal
from luna_platform.runs import start_run
from luna_platform.storage import Storage
from luna_workflows.messages import DatasetRef, NodeRequest, PlanRequest, RunRef, StatusRequest

# Categories only: a model must never receive one of these unless an admin shares categories.
SECRETS = {"region": ["Zanzibarquay", "Quokkaville", "Xylophonia"], "status": ["overdueish", "paidish"], "industry": ["Falconry", "Glassblowing"]}


class Folder(Storage):
    """The storage interface on a folder."""

    def __init__(self, root: Path):
        self.root = root

    def ensure_bucket(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)

    def put_stream(self, key: str, source: Any, limit: int) -> tuple[int, str]:
        data = source.read()
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return len(data), hashlib.sha256(data).hexdigest()

    def stream(self, key: str) -> Iterator[bytes]:
        yield (self.root / key).read_bytes()

    def delete(self, key: str) -> None:
        (self.root / key).unlink(missing_ok=True)


def sales(rows: int = 600) -> bytes:
    rng, out = random.Random(7), io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["order_id", "issued", "region", "industry", "amount", "contact_email", "status"])
    for i in range(rows):
        late = rng.random() < (0.85 if i % 3 == 0 else 0.1)
        writer.writerow([f"ORD-{i:05d}", f"2025-{1 + i * 12 // rows:02d}-{rng.randint(1, 28):02d}", SECRETS["region"][i % 3], rng.choice(SECRETS["industry"]),
                         "" if i % 20 == 0 else f"{rng.uniform(20, 900):.2f}", f"person{i}@example.invalid", SECRETS["status"][0 if late else 1]])
    return out.getvalue().encode()


@dataclass
class World:
    tenants: dict[str, str] = field(default_factory=dict)
    projects: dict[str, str] = field(default_factory=dict)
    data: dict[str, str] = field(default_factory=dict)
    run_id: str = ""
    cookies: dict[bytes, str] = field(default_factory=dict)

    def tenant(self, name: str) -> str:
        with tx() as conn:
            self.tenants[name] = str(conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING id", (name, name.title())).fetchone()["id"])
        owner = self.person("admin", name)
        with tx() as conn:
            self.projects[name] = str(conn.execute("INSERT INTO projects (tenant_id, name, created_by) VALUES (%s, 'Sales', %s) RETURNING id", (self.tenants[name], owner.user_id)).fetchone()["id"])
        return self.tenants[name]

    def person(self, role: str = "analyst", tenant: str = "acme", raw: bool = True) -> Principal:
        cookie = secrets.token_urlsafe(16)
        token = hashlib.sha256(cookie.encode()).digest()
        with tx() as conn:
            user = conn.execute("INSERT INTO users (issuer, subject, display_name) VALUES (%s, %s, %s) RETURNING id", (ISSUER, f"{uuid.uuid4()}@example.invalid", role.title())).fetchone()["id"]
            conn.execute("INSERT INTO memberships (tenant_id, user_id, role, can_access_raw) VALUES (%s, %s, %s, %s)", (self.tenants[tenant], user, Role(role), raw))
            conn.execute("INSERT INTO sessions (token_hash, tenant_id, user_id, csrf_token, expires_at) VALUES (%s, %s, %s, 'csrf', now() + interval '1 hour')", (token, self.tenants[tenant], user))
        person = load_principal(token)
        assert person
        self.cookies[token] = cookie
        return person

    def browser(self, person: Principal) -> TestClient:
        """The API as this person's signed-in browser."""
        from luna_api.main import app

        return TestClient(app, cookies={"luna_session": self.cookies[person.token_hash]}, headers={"x-csrf-token": "csrf"})

    async def upload(self, owner: Principal, content: bytes, name: str, tenant: str = "acme") -> str:
        from luna_platform.storage import storage

        key, sha = f"t/{uuid.uuid4()}", hashlib.sha256(content).hexdigest()
        storage().put_stream(key, io.BytesIO(content), len(content))
        with tx() as conn:
            up = conn.execute("INSERT INTO uploads (tenant_id, project_id, dataset_name, file_format, declared_bytes, storage_key, status, created_by, expires_at)"
                              " VALUES (%s, %s, %s, 'csv', %s, %s, 'completed', %s, now()) RETURNING id", (self.tenants[tenant], self.projects[tenant], name, len(content), key, owner.user_id)).fetchone()["id"]
            dataset = conn.execute("INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s) RETURNING id", (self.tenants[tenant], self.projects[tenant], name)).fetchone()["id"]
            version = conn.execute("INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, created_by)"
                                   " VALUES (%s, %s, %s, 1, 'csv', %s, %s, %s, %s) RETURNING id", (self.tenants[tenant], dataset, up, len(content), sha, key, owner.user_id)).fetchone()["id"]
        assert await ActivityEnvironment().run(inspect_upload, DatasetRef(self.tenants[tenant], str(version))) == "ready"
        self.data[name] = str(version)
        return str(version)

    async def complete(self, owner: Principal, version: str, data: DataContract, prediction: PredictionContract | None = None) -> str:
        """A run through every stage, by the same activities the worker runs."""
        with tx() as conn:
            run = str(start_run(conn, owner.tenant_id, owner.user_id, RunSetup(dataset_version_id=version, data_contract=data, prediction_contract=prediction))["id"])
        env, tenant = ActivityEnvironment(), owner.tenant_id
        await env.run(begin_run, RunRef(tenant, run))
        await env.run(set_status, StatusRequest(tenant, run, "running"))
        for node in ("inspect", "profile"):
            await env.run(execute_node, NodeRequest(tenant, run, node))
        plan = await env.run(plan_run, PlanRequest(tenant, run, "initial"))
        done, waiting = {"inspect", "profile"}, [n for n in plan.nodes if n.id not in ("inspect", "profile")]
        while waiting:
            node = next(n for n in waiting if set(n.parents) <= done)
            outcome = await env.run(execute_node, NodeRequest(tenant, run, node.id))
            assert outcome.status in ("pass", "pass_with_warnings", "review"), (node.id, outcome)
            done.add(node.id)
            waiting.remove(node)
        await env.run(set_status, StatusRequest(tenant, run, "completed"))
        return run


class Notes:
    """Long-term memory for these tests, in a list."""

    def __init__(self, *texts: str) -> None:
        self.on, self.kept, self.values = True, dict(enumerate(texts)), set[str]()

    def enabled(self, _conn: Any, _tenant: str) -> bool:
        return self.on

    def remember(self, _conn: Any, _person: Any, _project: str, _chat: str, text: str, _data: list[str], values: list[str]) -> assistant_memory.Memory:
        new, self.values = text not in self.kept.values(), set(values)
        if new:
            self.kept[len(self.kept)] = text
        return assistant_memory.Memory(str(next(k for k, v in self.kept.items() if v == text)), text, datetime.now(UTC), new=new)

    def recall(self, *_: Any) -> list[assistant_memory.Memory]:
        return [assistant_memory.Memory(str(k), v, datetime.now(UTC)) for k, v in self.kept.items()]

    def forget(self, _conn: Any, _person: Any, memory_id: str) -> bool:
        return self.kept.pop(int(memory_id), None) is not None


def conversation(person: Principal, project: str) -> str:
    with tx() as conn:
        return str(conn.execute("INSERT INTO conversations (tenant_id, project_id, user_id, title) VALUES (%s, %s, %s, 'New') RETURNING id", (person.tenant_id, project, person.user_id)).fetchone()["id"])


def question(person: Principal, chat: str, text: str, focus: Row | None = None) -> str:
    with tx() as conn:
        return str(conversations.ask(conn, person, chat, text, focus or {})["id"])


def message(message_id: str) -> Row:
    with tx() as conn:
        return conn.execute("SELECT * FROM messages WHERE id = %s", (message_id,)).fetchone()


def rows(query: str, *values: Any) -> list[Row]:
    with tx() as conn:
        return conn.execute(query, values).fetchall()


async def until(check: Any, seconds: float = 30) -> Any:
    for _ in range(int(seconds / 0.05)):
        if found := await asyncio.to_thread(check):
            return found
        await asyncio.sleep(0.05)
    raise AssertionError("this did not happen in time")
