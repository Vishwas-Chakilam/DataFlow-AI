"""Sign-in against a provider made of locally generated keys: every way a response can be refused."""

import base64
import hashlib
import json
import logging
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import ECKey, OctKey, RSAKey

from luna_api import oidc
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import identity, settings

ISSUER, CLIENT = "https://id.example.test/realm", "luna"
RULES = {"claim": "groups", "rules": [
    {"value": "reviewers", "tenant": "northside", "role": "reviewer", "raw_access": True, "model_download": True},
    {"value": "viewers", "tenant": "northside", "role": "viewer"}]}
ENV = {
    "LUNA_ENV": "customer", "LUNA_AUTH_MODE": "oidc", "LUNA_DATABASE_URL": "x", "LUNA_S3_ENDPOINT": "x", "LUNA_S3_BUCKET": "x", "LUNA_S3_ACCESS_KEY": "x",
    "LUNA_S3_SECRET_KEY": "x", "LUNA_TEMPORAL_ADDRESS": "x", "LUNA_SIGNING_KEY": "k" * 32, "LUNA_SCANNER_ADDRESS": "s:1", "LUNA_ALLOWED_HOSTS": "localhost",
    "LUNA_PUBLIC_URL": "https://localhost", "LUNA_OIDC_ISSUER": ISSUER, "LUNA_OIDC_CLIENT_ID": CLIENT, "LUNA_OIDC_CLIENT_SECRET": "not a/real+secret",
    "LUNA_OIDC_ACCESS": json.dumps(RULES), "LUNA_OIDC_LABEL": "Example sign-in",
}
KEY, OTHER_KEY = RSAKey.generate_key(2048, {"kid": "one"}), RSAKey.generate_key(2048, {"kid": "two"})


class Provider:
    def __init__(self):
        self.document = {
            "issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize", "token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/keys",
            "end_session_endpoint": ISSUER + "/logout", "code_challenge_methods_supported": ["S256"],
        }
        self.public_keys, self.requests, self.down = [KEY.as_dict(private=False)], [], False
        self.claims, self.sign, self.challenge = {}, lambda claims: jwt.encode({"alg": "RS256", "kid": "one"}, claims, KEY), None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        path = request.url.path.rsplit("/", 1)[-1]
        self.requests.append(path)
        if path == "openid-configuration":
            return httpx.Response(200, json=self.document)
        if path == "keys":
            return httpx.Response(200, json={"keys": self.public_keys})
        form = parse_qs(request.content.decode())
        assert base64.b64decode(request.headers["authorization"][6:]) == b"luna:not+a%2Freal%2Bsecret"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).rstrip(b"=").decode()
        if form["code"] != ["good-code"] or challenge != self.challenge:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": self.sign(self.claims), "access_token": "unused"})


class LoginRows:
    """Stands in for the login_transactions table. tests/e2e/test_oidc.py uses the real one."""

    def __init__(self):
        self.rows, self.found = {}, None

    def execute(self, statement, params=()):
        if statement.startswith("INSERT INTO login_transactions"):
            self.rows[params[0]] = dict(zip(("browser_hash", "state_hash", "nonce", "code_verifier", "return_to", "replaces"), params, strict=False))
        elif "browser_hash = %s" in statement:
            row = self.rows.get(params[0])
            self.found = self.rows.pop(params[0]) if row and row["state_hash"] == params[1] else None
        return self

    def fetchone(self):
        return self.found


@pytest.fixture
def provider(monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    rows, fake = LoginRows(), Provider()

    @contextmanager
    def tx():
        yield rows

    def admit(claims, id_token, replaces):
        rule = oidc.choose_rule(settings.oidc_settings().access, claims)
        return f"session-{rule.role}" if rule else None

    monkeypatch.setattr(oidc, "tx", tx)
    monkeypatch.setattr(oidc, "admit", admit)
    monkeypatch.setattr(oidc, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake)))
    for cache in (settings.settings, settings.oidc_settings):
        cache.cache_clear()
    oidc.metadata.clear()
    oidc.keys.clear()
    yield fake
    for cache in (settings.settings, settings.oidc_settings):
        cache.cache_clear()


@pytest.fixture
def browser(provider):
    from luna_api.main import app

    return TestClient(app, base_url="https://localhost", follow_redirects=False)


def start(browser, provider, return_to="/runs?x=1", **claims) -> dict:
    """Open the sign-in address and prepare the ID token the provider will issue for it."""
    response = browser.get("/api/v1/auth/oidc/login", params={"return_to": return_to})
    assert response.status_code == 303, response.text
    query = {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}
    now = int(time.time())
    provider.challenge = query["code_challenge"]
    provider.claims = {"iss": ISSUER, "aud": CLIENT, "sub": "person-1", "exp": now + 300, "iat": now, "nonce": query["nonce"], "groups": ["viewers"]} | claims
    provider.claims = {k: v for k, v in provider.claims.items() if v is not ...}
    return query


def back(browser, query, **changes):
    params = {"code": "good-code", "state": query["state"], "iss": ISSUER} | changes
    return browser.get("/api/v1/auth/oidc/callback", params={k: v for k, v in params.items() if v is not None})


def assert_refused(response, status, text):
    assert response.status_code == status and text in response.text, (response.status_code, response.text)
    assert "luna_session" not in response.headers.get("set-cookie", "")


def stopped(caplog):
    return next(r for r in reversed(caplog.records) if r.msg == "sign_in_stopped")


def test_request_and_success(browser, provider):
    response = browser.get("/api/v1/auth/oidc/login")
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("__host-luna_login=") and all(p in cookie for p in ("httponly", "secure", "samesite=lax", "max-age=600", "path=/"))
    query = start(browser, provider)
    assert query["code_challenge_method"] == "S256" and query["response_type"] == "code" and query["redirect_uri"] == "https://localhost/api/v1/auth/oidc/callback"
    assert len({query["state"], query["nonce"], query["code_challenge"]}) == 3
    response = back(browser, query)
    assert response.status_code == 303 and response.headers["location"] == "/runs?x=1" and response.headers["referrer-policy"] == "no-referrer"
    session, login = response.headers.get_list("set-cookie")
    assert session.startswith("__Host-luna_session=session-viewer;") and "samesite=strict" in session.lower() and "HttpOnly" in session and "Max-Age=28800" in session
    assert login.startswith('__Host-luna_login="";') and "Max-Age=0" in login and "Secure" in login


@pytest.mark.parametrize("claims", [
    {"iss": "https://evil.example"}, {"iss": ISSUER + "/"}, {"iss": [ISSUER]}, {"aud": "another-app"}, {"aud": ["another-app"]}, {"aud": ...},
    {"aud": [CLIENT, "another-app"]}, {"aud": [CLIENT, "another-app"], "azp": "another-app"}, {"azp": "another-app"},
    {"nonce": "wrong"}, {"nonce": ...}, {"nonce": ["wrong"]}, {"exp": int(time.time()) - 120}, {"exp": ...}, {"exp": "9999999999"},
    {"iat": int(time.time()) + 600}, {"iat": int(time.time()) - 3600}, {"iat": ...}, {"nbf": int(time.time()) + 600},
    {"sub": ...}, {"sub": ""}, {"sub": "a\x00b"}, {"sub": "x" * 256}, {"sub": 7},
], ids=lambda c: str({k: "missing" if v is ... else v for k, v in c.items()})[:50])
def test_claims_that_are_refused(browser, provider, claims, caplog):
    query = start(browser, provider, **claims)
    assert_refused(back(browser, query), 401, "could not be verified")
    failed = stopped(caplog).luna["check"]
    assert failed in claims or (failed == "azp" and "aud" in claims)  # refused for the reason under test


def test_claims_within_tolerance(browser, provider):
    now = int(time.time())
    for claims in ({"exp": now - 30}, {"iat": now + 30}, {"aud": [CLIENT]}, {"aud": [CLIENT, "x"], "azp": CLIENT}):
        assert back(browser, start(browser, provider, **claims)).status_code == 303, claims


def encoded(part: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()


def hs256_with_public_key(claims):
    """The classic confusion: the provider's public key, used as an HMAC secret."""
    import hmac

    body = f"{encoded({'alg': 'HS256', 'kid': 'one'})}.{encoded(claims)}"
    mac = hmac.new(KEY.as_pem(private=False), body.encode(), hashlib.sha256).digest()
    return f"{body}.{base64.urlsafe_b64encode(mac).rstrip(b'=').decode()}"


def signed(header, claims):
    """A valid RS256 signature over any header."""
    from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
    from cryptography.hazmat.primitives.hashes import SHA256

    body = f"{header}.{encoded(claims)}"
    return f"{body}.{base64.urlsafe_b64encode(KEY.private_key.sign(body.encode(), PKCS1v15(), SHA256())).rstrip(b'=').decode()}"


def changed_after_signing(claims):
    head, _, signature = jwt.encode({"alg": "RS256", "kid": "one"}, claims, KEY).split(".")
    return ".".join([head, encoded(claims | {"groups": ["reviewers"]}), signature])


SECRET = OctKey.import_key("not a/real+secret-padded-to-a-good-length")
EC = ECKey.generate_key("P-256", {"kid": "one"})
FORGED = {  # name -> how it is made, and the check that must catch it
    "alg none": (lambda c: f"{encoded({'alg': 'none'})}.{encoded(c)}.", "algorithm"),
    "alg None": (lambda c: f"{encoded({'alg': 'None', 'kid': 'one'})}.{encoded(c)}.", "algorithm"),
    "hs256 with public key": (hs256_with_public_key, "algorithm"),
    "hs256 with client secret": (lambda c: jwt.encode({"alg": "HS256"}, c, SECRET), "algorithm"),
    "key not published": (lambda c: jwt.encode({"alg": "RS256", "kid": "one"}, c, OTHER_KEY), "BadSignatureError"),
    "key in header": (lambda c: jwt.encode({"alg": "RS256", "jwk": OTHER_KEY.as_dict(private=False)}, c, OTHER_KEY), "BadSignatureError"),
    "changed after signing": (changed_after_signing, "BadSignatureError"),
    "unknown kid": (lambda c: jwt.encode({"alg": "RS256", "kid": "nine"}, c, OTHER_KEY), "key"),
    "wrong key type": (lambda c: jwt.encode({"alg": "ES256", "kid": "one"}, c, EC), "key"),
    "not a token": (lambda c: "a.b", "DecodeError"), "not text": (lambda c: {"a": 1}, "id_token_missing"),
    "missing": (lambda c: None, "id_token_missing"), "non-ascii": (lambda c: "é.é.é", "DecodeError"),
}


@pytest.mark.parametrize(("sign", "check"), FORGED.values(), ids=FORGED)
def test_forged_tokens_are_refused(browser, provider, sign, check, caplog):
    query = start(browser, provider)
    provider.sign = sign
    assert_refused(back(browser, query), 401, "could not be verified")
    assert stopped(caplog).luna["check"] == check


def test_unlisted_header_parameters(browser, provider):
    """Ignored, as the standard asks, unless the token says they are critical."""
    for extra, status in (({"tenant_hint": "x", "x5c": ["A" * 3000]}, 303), ({"crit": ["tenant_hint"], "tenant_hint": "x"}, 401)):
        header = encoded({"alg": "RS256", "kid": "one"} | extra)
        provider.sign = lambda c, header=header: signed(header, c)
        assert back(browser, start(browser, provider)).status_code == status


def test_state_browser_and_replay(browser, provider):
    query = start(browser, provider)
    assert_refused(back(browser, query, state="wrong"), 410, "Start again")
    assert_refused(back(browser, query, state=None), 410, "Start again")
    other = TestClient(browser.app, base_url="https://localhost", follow_redirects=False)
    assert_refused(back(other, query), 410, "Start again")  # a response sent to somebody else's browser
    kept = dict(browser.cookies)
    assert back(browser, query).status_code == 303  # none of the above cancelled the real one
    browser.cookies.update(kept)
    assert_refused(back(browser, query), 410, "already used")


def test_a_failed_attempt_is_spent(browser, provider):
    query = start(browser, provider)
    kept = dict(browser.cookies)
    assert_refused(back(browser, query, code="bad-code"), 401, "could not be verified")
    browser.cookies.update(kept)
    assert_refused(back(browser, query), 410, "Start again")


def test_pkce_is_required(browser, provider):
    query = start(browser, provider)
    provider.challenge = "another-challenge"  # a code issued for a different sign-in
    assert_refused(back(browser, query), 401, "could not be verified")
    provider.document["code_challenge_methods_supported"] = ["plain"]
    oidc.metadata.clear()
    assert_refused(browser.get("/api/v1/auth/oidc/login"), 403, "not set up correctly")


def test_provider_response_errors(browser, provider):
    assert_refused(back(browser, start(browser, provider), iss="https://evil.example"), 401, "could not be verified")
    assert_refused(back(browser, start(browser, provider), code=None, error="access_denied", error_description="<b>text</b>"), 401, "not completed")
    assert_refused(back(browser, start(browser, provider), code=None), 401, "could not be verified")
    provider.document["authorization_response_iss_parameter_supported"] = True
    oidc.metadata.clear()
    assert_refused(back(browser, start(browser, provider), iss=None), 401, "could not be verified")


@pytest.mark.parametrize("change", [{"issuer": "https://evil.example"}, {"issuer": ISSUER + "/"}, {"token_endpoint": "http://id.example.test/token"}, {"jwks_uri": None}])
def test_discovery_must_match(browser, provider, change):
    provider.document |= change
    assert_refused(browser.get("/api/v1/auth/oidc/login"), 403, "not set up correctly")


def test_outage_is_reported_and_retried_slowly(browser, provider, monkeypatch):
    provider.down = True
    assert_refused(browser.get("/api/v1/auth/oidc/login"), 503, "not answering")
    provider.down = False
    assert_refused(browser.get("/api/v1/auth/oidc/login"), 503, "not answering")
    assert provider.requests == []
    monkeypatch.setattr(oidc, "RETRY_SECONDS", 0)
    assert browser.get("/api/v1/auth/oidc/login").status_code == 303


def test_key_rotation_and_refresh_limit(browser, provider, monkeypatch):
    assert back(browser, start(browser, provider)).status_code == 303
    provider.public_keys = [OTHER_KEY.as_dict(private=False), {"kty": "OKP", "crv": "unknown", "x": "AA", "kid": "z"}, {"kty": "RSA", "kid": "broken"}]
    provider.sign = lambda c: jwt.encode({"alg": "PS256", "kid": "two"}, c, OTHER_KEY, algorithms=["PS256"])
    for _ in range(3):
        assert_refused(back(browser, start(browser, provider)), 401, "could not be verified")
    assert provider.requests.count("keys") == 1  # refreshed too recently
    monkeypatch.setattr(oidc, "RETRY_SECONDS", 0)
    assert back(browser, start(browser, provider)).status_code == 303
    provider.sign = lambda c: jwt.encode({"alg": "RS256", "kid": "one"}, c, KEY)
    assert_refused(back(browser, start(browser, provider)), 401, "could not be verified")  # the withdrawn key


@pytest.mark.filterwarnings("ignore:Key size")
def test_short_and_encryption_keys_are_ignored(provider):
    provider.public_keys = [RSAKey.generate_key(1024, {"kid": "one"}).as_dict(private=False), KEY.as_dict(private=False) | {"use": "enc"},
                            {"kty": "oct", "kid": "one", "k": "c2VjcmV0"}]
    assert oidc.keys.get() == []


@pytest.mark.parametrize("path", [
    "//evil.example", "/\\evil.example", "\\\\evil.example", "https://evil.example", "javascript:alert(1)", "/\t/evil.example", "/\n/evil.example", " /x", "",
    "evil", "/api/v1/session", "/a\r\nSet-Cookie: x=y", "/" + "a" * 600, "/é",
])
def test_open_redirects_are_refused(browser, provider, path):
    assert oidc.safe_return_path(path) == "/"
    assert back(browser, start(browser, provider, return_to=path)).headers["location"] == "/"


def test_ordinary_paths_are_kept():
    for path in ("/", "/runs/1?tab=model#top", "/a//b", "/x?next=https://a.example/"):
        assert oidc.safe_return_path(path) == path


@pytest.mark.parametrize("groups", [..., [], ["strangers"], "Viewers", {"viewers": 1}, [["viewers"]], None, 5])
def test_unknown_or_removed_claim_is_denied(browser, provider, groups):
    assert back(browser, start(browser, provider)).status_code == 303
    response = back(browser, start(browser, provider, groups=groups))
    assert_refused(response, 403, "does not have access")
    assert "<script" not in response.text


def access(claim, *values):
    return settings.Access.model_validate({"claim": claim, "rules": [{"value": v, "tenant": "t", "role": "viewer"} for v in values]})


def test_mapping_order_nesting_and_email():
    mapping = settings.Access.model_validate(RULES)
    assert oidc.choose_rule(mapping, {"groups": ["viewers", "reviewers"]}).role == "reviewer"
    assert oidc.choose_rule(mapping, {"groups": "viewers"}).role == "viewer"
    nested = access(["realm_access", "roles"], "luna")
    assert oidc.choose_rule(nested, {"realm_access": {"roles": ["luna"]}}) and not oidc.choose_rule(nested, {"realm_access": ["luna"], "roles": ["luna"]})
    email = access("email", "a@example.test")
    assert oidc.choose_rule(email, {"email": "a@example.test", "email_verified": True})
    for verified in ({}, {"email_verified": False}, {"email_verified": "true"}, {"email_verified": 1}):
        assert oidc.choose_rule(email, {"email": "a@example.test"} | verified) is None


@pytest.mark.parametrize("change", [
    {"LUNA_OIDC_ISSUER": "http://id.example.test"}, {"LUNA_OIDC_ISSUER": ""}, {"LUNA_OIDC_CLIENT_SECRET": ""}, {"LUNA_PUBLIC_URL": "http://localhost"},
    {"LUNA_PUBLIC_URL": "https://elsewhere.example"}, {"LUNA_PUBLIC_URL": "https://localhost/app"}, {"LUNA_OIDC_SCOPES": "profile"},
    {"LUNA_OIDC_SESSION_HOURS": "0"}, {"LUNA_OIDC_SESSION_HOURS": "240"}, {"LUNA_OIDC_ACCESS": ""}, {"LUNA_OIDC_ACCESS": "[]"}, {"LUNA_OIDC_ACCESS_FILE": "missing"},
    *({"LUNA_OIDC_ACCESS": json.dumps(RULES | c)} for c in (
        {"rules": []}, {"claim": "preferred_username"}, {"claim": []}, {"extra": 1}, {"rules": [RULES["rules"][0]] * 2},
        {"rules": [{"value": "a", "tenant": "t", "role": "owner"}]}, {"rules": [{"value": "a", "tenant": "t", "role": "viewer", "raw_access": "yes"}]})),
])
def test_incomplete_configuration_is_refused(provider, monkeypatch, change):
    for name, value in change.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        settings.load_oidc_settings()


def test_a_rule_with_the_former_operator_role_stops_the_start(provider, monkeypatch):
    rules = {"claim": "groups", "rules": [{"value": "watchers", "tenant": "northside", "role": "operator"}]}
    monkeypatch.setenv("LUNA_OIDC_ACCESS", json.dumps(rules))
    with pytest.raises(RuntimeError, match=r"LUNA_OIDC_ACCESS is not valid \(rules\.0\.role: .*operator no longer exists.*admin.*developer"):
        settings.load_oidc_settings()


def test_secret_from_file(provider, monkeypatch, tmp_path):
    path = tmp_path / "secret"
    path.write_text("from-a-file\n")
    monkeypatch.setenv("LUNA_OIDC_CLIENT_SECRET_FILE", str(path))
    with pytest.raises(RuntimeError):
        settings.load_oidc_settings()  # both given
    monkeypatch.delenv("LUNA_OIDC_CLIENT_SECRET")
    loaded = settings.load_oidc_settings()
    assert loaded.client_secret == "from-a-file" and "from-a-file" not in repr(loaded)


def test_password_sign_in_is_closed(browser, provider, monkeypatch):
    options = browser.get("/api/v1/auth/options").json()
    assert options == {"mode": "oidc", "needs_setup": False, "login_url": "/api/v1/auth/oidc/login", "label": "Example sign-in"}
    assert browser.post("/api/v1/auth/local", json={"email": "ana@first.example", "password": "x"}).status_code == 404
    assert browser.post("/api/v1/auth/link/accept", json={"token": "t" * 43, "password": "x"}).status_code == 404

    asked = []

    class Rows:
        def execute(self, statement, params):
            asked.append((statement, params))
            return self

        def fetchone(self):
            return None

    @contextmanager
    def tx():
        yield Rows()

    monkeypatch.setattr(identity, "tx", tx)
    assert identity.load_principal(b"x") is None
    assert "u.issuer = %s" in asked[0][0] and asked[0][1] == (b"x", ISSUER)


def test_oidc_addresses_are_closed_with_passwords(browser, provider, monkeypatch):
    monkeypatch.setenv("LUNA_ENV", "local")
    monkeypatch.setenv("LUNA_AUTH_MODE", "local")
    settings.settings.cache_clear()
    for path in ("login", "callback"):
        assert browser.get(f"/api/v1/auth/oidc/{path}").status_code == 404
    with pytest.raises(RuntimeError):
        settings.load_oidc_settings()


def test_sign_out_address(provider):
    url = urlsplit(oidc.sign_out_url("the-token"))
    assert url.path.endswith("/logout") and parse_qs(url.query) == {
        "client_id": [CLIENT], "post_logout_redirect_uri": ["https://localhost/"], "id_token_hint": ["the-token"]}
    del provider.document["end_session_endpoint"]
    oidc.metadata.clear()
    assert oidc.sign_out_url("the-token") is None
    oidc.metadata.clear()
    provider.down = True
    assert oidc.sign_out_url("the-token") is None


def test_errors_are_coded_and_logs_hold_no_values(browser, provider, caplog):
    error = oidc.SignInError("rejected", "nonce")
    assert isinstance(error, LunaError) and error.code == ErrorCode.UNAUTHENTICATED and error.details == {"reason": "rejected"}
    with caplog.at_level(logging.DEBUG):
        query = start(browser, provider, groups=["strangers"], email="person@example.test", name="A Person")
        back(browser, query)
        back(browser, start(browser, provider, nonce="planted-value"))
        back(browser, start(browser, provider), code="planted-code")
    ours = [r for r in caplog.records if r.name.startswith("luna")]
    assert [(r.luna["reason"], r.luna["check"]) for r in ours if r.msg == "sign_in_stopped"] == [("not_permitted", "access_mapping"), ("rejected", "nonce"), ("rejected", "invalid_grant")]
    text = " ".join(str(vars(r)) for r in ours)
    for planted in ("strangers", "person", "planted", "good-code", query["state"], query["nonce"]):
        assert planted not in text
