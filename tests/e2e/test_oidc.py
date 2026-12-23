"""Sign-in against a real Keycloak, over TLS, with LUNA_ENV=customer. Starts and removes its own stack.

uv run pytest tests/e2e/test_oidc.py        needs ports 7390 and 7391 and about 1.3 GB of free memory
"""

from __future__ import annotations

import datetime
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[2]
LUNA, IDENTITY = "https://localhost:7390", "https://127.0.0.1:7391"
ISSUER = IDENTITY + "/realms/luna"
SESSION, LOGIN = "__Host-luna_session", "__Host-luna_login"
RULES = [
    {"value": "northside-reviewers", "tenant": "northside", "role": "reviewer", "raw_access": True, "model_download": True},
    {"value": "northside-analysts", "tenant": "northside", "role": "analyst", "raw_access": True},
    {"value": "southside-analysts", "tenant": "southside", "role": "analyst"},
    {"value": "nowhere", "tenant": "no-such-tenant", "role": "viewer"},
]
PEOPLE = {
    "ana": ["northside-analysts"], "rob": ["northside-reviewers", "northside-analysts"], "sam": ["southside-analysts"], "lee": ["northside-analysts"], "kim": ["northside-analysts"],
    "max": [], "nia": ["nowhere"],
}


def make_certificates(folder: Path) -> None:
    now = datetime.datetime.now(datetime.UTC)

    def issue(name: str, issuer_name: str, issuer_key, key, *extensions) -> x509.Certificate:
        builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)]))
                   .issuer_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, issuer_name)])).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(days=2))
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False))
        for extension, critical in extensions:
            builder = builder.add_extension(extension, critical)
        return builder.sign(issuer_key, hashes.SHA256())

    ca_key, key = ec.generate_private_key(ec.SECP384R1()), ec.generate_private_key(ec.SECP384R1())
    usage = x509.KeyUsage(*(n == "key_cert_sign" for n in (
        "digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")))
    ca = issue("Luna test CA", "Luna test CA", ca_key, ca_key, (x509.BasicConstraints(True, None), True), (usage, True))
    names = x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    server = issue("localhost", "Luna test CA", ca_key, key, (names, False))
    pem = serialization.Encoding.PEM
    for target in (folder / "api", folder / "certificates"):
        (target / "ca.pem").write_bytes(ca.public_bytes(pem))
        (target / "server.pem").write_bytes(server.public_bytes(pem))
        (target / "server.key").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def realm(client_secret: str, passwords: dict[str, str]) -> dict:
    return {
        "realm": "luna", "enabled": True, "sslRequired": "all", "groups": [{"name": n} for n in sorted({g for groups in PEOPLE.values() for g in groups})],
        "clients": [{
            "clientId": "luna", "secret": client_secret, "standardFlowEnabled": True, "directAccessGrantsEnabled": False, "publicClient": False,
            "redirectUris": [LUNA + "/api/v1/auth/oidc/callback"],
            "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": LUNA + "/"},
            "protocolMappers": [{"name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
                                 "config": {"claim.name": "groups", "full.path": "false", "id.token.claim": "true"}}],
        }],
        "users": [{"username": n, "enabled": True, "firstName": n.title(), "lastName": "Example", "email": f"{n}@example.test", "groups": groups,
                   "credentials": [{"type": "password", "value": passwords[n]}]} for n, groups in PEOPLE.items()],
    }


class Stack:
    def __init__(self, folder: Path):
        self.folder, self.passwords, self.admin_password, self.seen = folder, {n: secrets.token_urlsafe(16) for n in PEOPLE}, secrets.token_urlsafe(24), set()
        for name in ("api", "certificates", "realm"):
            (folder / name).mkdir()
        make_certificates(folder)
        client_secret = secrets.token_urlsafe(32)
        (folder / "api/client-secret").write_text(client_secret)
        (folder / "api/access.json").write_text(json.dumps({"claim": "groups", "rules": RULES}))
        (folder / "realm/luna.json").write_text(json.dumps(realm(client_secret, self.passwords)))
        self.seen |= {client_secret, *self.passwords.values()}
        self.env = os.environ | {"LUNA_OIDC_DIR": folder.as_posix(), "LUNA_OIDC_DB_PASSWORD": secrets.token_hex(16),
                                 "LUNA_OIDC_SIGNING_KEY": secrets.token_hex(32), "LUNA_OIDC_ADMIN_PASSWORD": self.admin_password}
        self.tls = ssl.create_default_context(cafile=str(folder / "api/ca.pem"))

    def compose(self, *args: str, timeout: int = 120, check: bool = True) -> str:
        command = ["docker", "compose", "-p", "luna-oidc", "--env-file", os.devnull, "-f", str(ROOT / "infra/compose/compose.oidc.yml"), *args]
        done = subprocess.run(command, env=self.env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        assert not check or done.returncode == 0, done.stderr[-1500:]
        return done.stdout + (done.stderr if args[0] == "logs" else "")

    def sql(self, statement: str) -> str:
        return self.compose("exec", "-T", "postgres", "psql", "-U", "luna", "-d", "luna", "-At", "-v", "ON_ERROR_STOP=1", "-c", statement).strip()

    def wait(self, url: str, seconds: int = 420) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                if httpx.get(url, verify=self.tls, timeout=5).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise AssertionError(f"{url} did not answer\n" + self.compose("logs", "--tail", "40", check=False)[-3000:])

    def admin(self, method: str, path: str, **options) -> httpx.Response:
        with httpx.Client(verify=self.tls, timeout=20) as client:
            token = client.post(f"{IDENTITY}/realms/master/protocol/openid-connect/token", data={
                "grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": self.admin_password}).json()["access_token"]
            response = client.request(method, f"{IDENTITY}/admin/realms/luna{path}", headers={"Authorization": f"Bearer {token}"}, **options)
        response.raise_for_status()
        return response

    def move(self, person: str, leave: str, join: str | None = None) -> None:
        user = self.admin("GET", f"/users?username={person}&exact=true").json()[0]["id"]
        groups = {g["name"]: g["id"] for g in self.admin("GET", "/groups").json()}
        self.admin("DELETE", f"/users/{user}/groups/{groups[leave]}")
        if join:
            self.admin("PUT", f"/users/{user}/groups/{groups[join]}")


class Browser:
    """Follows the pages a person would, one request at a time. Certificates are checked throughout."""

    def __init__(self, stack: Stack):
        self.stack, self.http, self.csrf = stack, httpx.Client(verify=stack.tls, timeout=30), ""

    def begin(self, return_to: str = "/") -> httpx.Response:
        response = self.http.get(LUNA + "/api/v1/auth/oidc/login", params={"return_to": return_to})
        assert response.status_code == 303, response.text
        assert response.headers["location"].startswith(ISSUER + "/protocol/openid-connect/auth?")
        return self.http.get(response.headers["location"])

    def callback_address(self, person: str, return_to: str = "/") -> str:
        """Sign in at the provider and stop at the redirect back to Luna."""
        page = self.begin(return_to)
        if page.status_code == 200:  # no provider session yet
            action = html.unescape(re.search(r'<form[^>]+action="([^"]+)"', page.text).group(1))
            page = self.http.post(action, data={"username": person, "password": self.stack.passwords[person], "credentialId": ""})
        assert page.status_code == 302, page.text[:500]
        address = page.headers["location"]
        assert address.startswith(LUNA + "/api/v1/auth/oidc/callback?")
        self.stack.seen |= {v[0] for k, v in parse_qs(urlsplit(address).query).items() if k in ("code", "state")}
        return address

    def sign_in(self, person: str, return_to: str = "/") -> httpx.Response:
        response = self.http.get(self.callback_address(person, return_to))
        if response.status_code == 303:
            self.csrf = self.session().json()["csrf_token"]
        return response

    def session(self) -> httpx.Response:
        return self.http.get(LUNA + "/api/v1/session")

    def call(self, method: str, path: str, **options) -> httpx.Response:
        return self.http.request(method, LUNA + "/api/v1" + path, headers={"X-CSRF-Token": self.csrf}, **options)

    def token_hash(self) -> str:
        return hashlib.sha256(self.http.cookies[SESSION].encode()).hexdigest()


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    made = Stack(tmp_path_factory.mktemp("oidc"))
    try:
        made.compose("build", "migrate", timeout=600)
        made.compose("up", "-d", "--wait", "postgres", timeout=120)
        made.compose("up", "-d", timeout=180)
        made.wait(ISSUER + "/.well-known/openid-configuration")
        made.wait(LUNA + "/api/v1/health", 60)
        made.sql("INSERT INTO tenants (slug, name) VALUES ('northside', 'Northside'), ('southside', 'Southside')")
        yield made
    finally:
        made.compose("down", "-v", "--remove-orphans", timeout=180)


@pytest.fixture
def browser(stack):
    return Browser(stack)


def another(stack) -> Browser:
    return Browser(stack)


def test_options_and_closed_development_sign_in(stack, browser):
    assert browser.http.get(LUNA + "/api/v1/auth/options").json() == {
        "mode": "oidc", "needs_setup": False, "login_url": "/api/v1/auth/oidc/login", "label": "Continue with the test provider"}
    assert browser.http.post(LUNA + "/api/v1/auth/dev", json={"subject": "northside-analyst"}).status_code == 404
    # Even a session left in the database by the development sign-in opens nothing.
    token = secrets.token_urlsafe(32)
    stack.sql("""WITH u AS (INSERT INTO users (issuer, subject, display_name) VALUES ('dev', 'left-over', 'Left over') RETURNING id),
      m AS (INSERT INTO memberships (tenant_id, user_id, role) SELECT t.id, u.id, 'admin' FROM tenants t, u WHERE t.slug = 'northside' RETURNING tenant_id, user_id)
      SELECT 1 FROM m""")
    stack.sql(f"""INSERT INTO sessions (token_hash, tenant_id, user_id, csrf_token, expires_at) SELECT '\\x{hashlib.sha256(token.encode()).hexdigest()}', m.tenant_id, m.user_id, 'x',
      now() + interval '1 hour' FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.subject = 'left-over'""")
    def visit() -> int:
        return httpx.get(LUNA + "/api/v1/session", headers={"Cookie": f"{SESSION}={token}"}, verify=stack.tls).status_code

    assert visit() == 401
    stack.sql(f"UPDATE users SET issuer = '{ISSUER}' WHERE subject = 'left-over'")
    assert visit() == 200  # only the issuer kept it out
    stack.sql("DELETE FROM sessions")


def test_sign_in_maps_the_claim_to_a_role(stack, browser):
    planted = secrets.token_urlsafe(32)
    browser.http.cookies.set(SESSION, planted, domain="localhost.local", path="/")
    response = browser.sign_in("ana", "/runs?tab=1")
    assert response.status_code == 303 and response.headers["location"] == "/runs?tab=1"
    cookies = " ".join(response.headers.get_list("set-cookie"))
    assert f"{SESSION}=" in cookies and "SameSite=strict" in cookies and "HttpOnly" in cookies and "Secure" in cookies
    assert planted not in cookies  # a value set before sign-in is never adopted
    view = browser.session().json()
    assert (view["display_name"], view["tenant_name"], view["role"], view["can_access_raw"], view["can_download_models"]) == ("Ana Example", "Northside", "analyst", True, False)
    hours = float(stack.sql(f"SELECT extract(epoch FROM expires_at - now()) / 3600 FROM sessions WHERE token_hash = '\\x{browser.token_hash()}'"))
    assert 7.9 < hours <= 8
    assert browser.call("POST", "/projects", json={"name": "Mine"}).status_code == 201
    browser.csrf = "wrong"
    assert browser.call("POST", "/projects", json={"name": "Mine"}).json()["code"] == "csrf_failed"
    assert stack.sql("SELECT count(*) FROM login_transactions") == "0"


def test_first_matching_rule_wins(browser):
    assert browser.sign_in("rob").status_code == 303
    view = browser.session().json()
    assert view["role"] == "reviewer" and view["can_download_models"] is True


def test_tenants_stay_apart(stack, browser):
    assert browser.sign_in("sam").status_code == 303
    assert browser.session().json()["tenant_name"] == "Southside"
    other = another(stack)
    other.sign_in("ana")
    project = other.call("POST", "/projects", json={"name": "Northside only"}).json()["id"]
    assert project not in browser.call("GET", "/projects").text
    assert browser.call("GET", f"/projects/{project}/datasets").json() == []


@pytest.mark.parametrize("person", ["max", "nia"])
def test_no_rule_means_no_entry(stack, browser, person):
    before = int(stack.sql("SELECT count(*) FROM audit_events WHERE action = 'sign_in.denied'"))
    response = browser.sign_in(person)
    assert response.status_code == 403 and "does not have access" in response.text and SESSION not in response.headers.get("set-cookie", "")
    assert browser.session().status_code == 401
    assert stack.sql(f"SELECT count(*) FROM users WHERE display_name ILIKE '{person}%'") == "0"
    subject = stack.admin("GET", f"/users?username={person}&exact=true").json()[0]["id"]
    recorded = stack.sql("SELECT object_id, tenant_id IS NULL, actor_id IS NULL FROM audit_events WHERE action = 'sign_in.denied' ORDER BY id DESC LIMIT 1")
    assert recorded == f"{hashlib.sha256(f'{ISSUER} {subject}'.encode()).hexdigest()}|t|t"
    assert int(stack.sql("SELECT count(*) FROM audit_events WHERE action = 'sign_in.denied'")) == before + 1


def test_losing_the_claim_removes_access(stack, browser):
    assert browser.sign_in("lee").status_code == 303
    stack.move("lee", "northside-analysts")
    assert another(stack).sign_in("lee").status_code == 403
    assert browser.session().status_code == 401  # the older session ended with the membership
    assert stack.sql("SELECT count(*) FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.display_name = 'Lee Example'") == "0"
    assert stack.sql("SELECT count(*) FROM audit_events a JOIN users u ON u.id = a.actor_id WHERE u.display_name = 'Lee Example' AND a.action = 'membership.remove'") == "1"


def test_changing_the_claim_moves_access(stack, browser):
    assert browser.sign_in("kim").status_code == 303
    stack.move("kim", "northside-analysts", "southside-analysts")
    moved = another(stack)
    assert moved.sign_in("kim").status_code == 303 and moved.session().json()["tenant_name"] == "Southside"
    assert browser.session().status_code == 401


def test_a_response_works_once_and_only_in_its_browser(stack, browser):
    address = browser.callback_address("ana")
    assert another(stack).http.get(address).status_code == 410
    cookie = browser.http.cookies[LOGIN]

    def answer(_) -> int:
        return httpx.get(address, headers={"Cookie": f"{LOGIN}={cookie}"}, verify=stack.tls, timeout=30).status_code

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(answer, range(4))) == [303, 410, 410, 410]
    assert answer(0) == 410


def test_expired_attempt(stack, browser):
    address = browser.callback_address("ana")
    stack.sql("UPDATE login_transactions SET expires_at = now() - interval '1 second'")
    assert browser.http.get(address).status_code == 410


def test_signing_in_again_replaces_the_session(stack, browser):
    browser.sign_in("ana")
    old = browser.token_hash()
    assert browser.sign_in("ana").status_code == 303  # the provider still remembers the person: no form this time
    assert browser.token_hash() != old and stack.sql(f"SELECT count(*) FROM sessions WHERE token_hash = '\\x{old}'") == "0"


def test_sign_out_ends_both_sessions(stack, browser):
    browser.sign_in("ana")
    csrf, browser.csrf = browser.csrf, "wrong"
    assert browser.call("POST", "/auth/oidc/logout").status_code == 403
    browser.csrf, token = csrf, browser.http.cookies[SESSION]
    response = browser.call("POST", "/auth/oidc/logout")
    address = response.json()["redirect_url"]
    assert response.status_code == 200 and address.startswith(ISSUER + "/protocol/openid-connect/logout?") and SESSION not in browser.http.cookies
    stack.seen.add(parse_qs(urlsplit(address).query)["id_token_hint"][0])
    assert httpx.get(LUNA + "/api/v1/session", headers={"Cookie": f"{SESSION}={token}"}, verify=stack.tls).status_code == 401
    page = browser.http.get(address)
    assert page.status_code == 302 and page.headers["location"] == LUNA + "/"
    assert "<form" in browser.begin().text  # the provider asks for the password again
    actions = stack.sql("SELECT string_agg(action, ' ' ORDER BY a.id) FROM audit_events a JOIN users u ON u.id = a.actor_id WHERE u.display_name = 'Ana Example'").split()
    assert actions[:2] == ["membership.set", "session.start"] and actions.count("membership.set") == 1 and actions[-1] == "session.end"


def test_provider_key_rotation(stack, browser):
    realm_id = stack.admin("GET", "").json()["id"]
    stack.admin("POST", "/components", json={"name": "rotated", "providerId": "rsa-generated", "providerType": "org.keycloak.keys.KeyProvider", "parentId": realm_id,
                                             "config": {"priority": ["500"], "enabled": ["true"], "active": ["true"], "algorithm": ["RS256"], "keySize": ["2048"]}})
    time.sleep(11)  # the shortest interval between two key downloads
    assert browser.sign_in("ana").status_code == 303


def test_provider_outage(stack, browser):
    """Existing sessions survive, a new sign-in says what is wrong, and nothing needs a restart afterwards."""
    browser.sign_in("ana")
    other = another(stack)
    held = other.callback_address("rob")
    stack.compose("pause", "identity")
    try:
        response = other.http.get(held)
    finally:
        stack.compose("unpause", "identity")
    assert response.status_code == 503 and "not answering" in response.text
    assert browser.session().status_code == 200
    assert other.sign_in("rob").status_code == 303


def test_records_hold_no_secrets(stack):
    logs = stack.compose("logs", "--no-log-prefix", "api")
    audit = stack.sql("SELECT string_agg(a::text, ' ') FROM audit_events a")
    assert "sign_in_stopped" in logs and "access_mapping" in logs and "sign_in_rule_names_unknown_tenant" in logs and "session.start" in audit
    assert len(stack.seen) > 20
    for text in (logs, audit):
        assert not [v for v in stack.seen if v in text]
        assert not re.search(r"eyJ[\w-]{10}|example\.test|northside-|Example", text)
