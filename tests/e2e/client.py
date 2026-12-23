"""A small HTTP client that uses only the public API, as the browser does. Standard library only."""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import secrets
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = os.environ.get("LUNA_PROJECT", "dataflow-test")  # never the stack people use
BASE = os.environ.get("LUNA_URL", "http://127.0.0.1:7390")  # "localhost" costs two seconds a request on Windows
COMPOSE = ["docker", "compose", "-p", PROJECT, "--env-file", str(ROOT / "infra/compose/.env"), "-f", str(ROOT / "infra/compose/compose.yml")]
GRANTS = {"viewer": (False, False), "analyst": (True, True), "reviewer": (True, True), "developer": (False, False)}
TERMINAL = {"completed", "completed_partial", "failed", "cancelled"}


class ApiError(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(f"{status} {body.get('code')}: {body.get('message')}")
        self.status, self.body, self.code = status, body, body.get("code")


def one_time_token(*command: str) -> str:
    done = subprocess.run([*COMPOSE, "exec", "-T", "api", "python", "-m", "luna_platform.accounts", *command], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]
    return done.stdout.strip()


class Organization:
    """A new organization for this test session. People join it through real one-time links."""

    def __init__(self, name: str):
        self.name = f"{name} {secrets.token_hex(3)}"
        self.slug = self.name.lower().replace(" ", "-")
        self.people: dict[str, tuple[str, str]] = {}
        self.admin = Luna(None)
        self.join(self.admin, one_time_token("new-organization"), "admin", organization=self.name, email=self.email("admin"))

    def email(self, role: str) -> str:
        return f"{role}@{self.slug}.example"

    def join(self, client: Luna, token: str, role: str, **more: str) -> None:
        password = secrets.token_urlsafe(18)
        client.adopt(client.post("/auth/link/accept", {"token": token, "name": f"Test {role}", "password": password} | more))
        self.people[role] = (self.email(role), password)

    def credentials(self, role: str) -> tuple[str, str]:
        if role not in self.people:
            raw, models = GRANTS[role]
            made = self.admin.post("/people/invitations", {"email": self.email(role), "role": role, "can_access_raw": raw, "can_download_models": models})
            self.join(Luna(None), made["token"], role)
        return self.people[role]


_organizations: dict[str, Organization] = {}


def organization(name: str = "First") -> Organization:
    if name not in _organizations:
        _organizations[name] = Organization(name)
    return _organizations[name]


class Luna:
    def __init__(self, role: str | None = "analyst", org: str = "First"):
        self.jar = http.cookiejar.CookieJar()
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""
        if role:
            email, password = organization(org).credentials(role)
            self.adopt(self.post("/auth/local", {"email": email, "password": password}))

    def adopt(self, session: dict) -> None:
        self.session, self.csrf = session, session["csrf_token"]

    def raw(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 60):
        url = BASE + (path if path.startswith("/api/") else "/api/v1" + path)
        request = urllib.request.Request(url, data=data, method=method, headers={"X-CSRF-Token": self.csrf} | (headers or {}))
        try:
            return self.http.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            text = exc.read()
            try:
                body = json.loads(text)
            except ValueError:
                body = {"code": "non_json", "message": text[:200].decode("utf-8", "replace")}
            raise ApiError(exc.code, body) from None

    def call(self, method: str, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        with self.raw(method, path, data, {"Content-Type": "application/json"}) as response:
            text = response.read()
        return json.loads(text) if text else None

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body or {})

    def patch(self, path, body):
        return self.call("PATCH", path, body)

    def project(self, name: str = "Acceptance") -> str:
        return self.post("/projects", {"name": f"{name} {uuid.uuid4().hex[:6]}"})["id"]

    def upload(self, project: str, path: Path, name: str | None = None, wait: bool = True) -> dict:
        data = path.read_bytes()
        ticket = self.post("/uploads", {"project_id": project, "filename": name or path.name, "bytes": len(data)})
        with self.raw("PUT", f"/uploads/{ticket['id']}/content", data,
                      {"X-Upload-Token": ticket["upload_token"], "Content-Type": "application/octet-stream"}):
            pass
        version = self.post(f"/uploads/{ticket['id']}/complete", {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        return self.wait_dataset(version["id"]) if wait else version

    def wait_dataset(self, version_id: str, timeout: float = 90) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            version = self.get(f"/dataset-versions/{version_id}")
            if version["status"] != "inspecting":
                return version
            time.sleep(0.4)
        raise AssertionError("inspection did not finish")

    def start(self, version_id: str, **body) -> str:
        return self.post("/runs", {"dataset_version_id": version_id} | body)["id"]

    def wait(self, run_id: str, until=lambda r: r["status"] in TERMINAL, timeout: float = 180) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            run = self.get(f"/runs/{run_id}")
            if until(run):
                return run
            time.sleep(0.4)
        states = {n["node_id"]: n["state"] for n in run["nodes"]}
        raise AssertionError(f"timed out: {run['status']} {states}")

    def command(self, run_id: str, action: str, node_id: str | None = None, command_id: str | None = None, revision: int | None = None) -> dict:
        revision = self.get(f"/runs/{run_id}")["revision"] if revision is None else revision
        return self.post(f"/runs/{run_id}/commands", {
            "command_id": command_id or str(uuid.uuid4()), "action": action, "expected_revision": revision, "node_id": node_id})

    def download(self, artifact_id: str) -> bytes:
        ticket = self.post(f"/artifacts/{artifact_id}/download")
        with self.raw("GET", ticket["url"]) as response:
            data = response.read()
            assert response.headers["X-Checksum-SHA256"] == hashlib.sha256(data).hexdigest()
        return data


def node(run: dict, node_id: str) -> dict:
    return next(n for n in run["nodes"] if n["node_id"] == node_id)
