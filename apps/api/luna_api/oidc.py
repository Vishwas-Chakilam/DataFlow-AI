"""OpenID Connect sign-in with one provider: authorization code flow, PKCE, and an explicit access mapping.

The provider proves who someone is. The mapping in LUNA_OIDC_ACCESS decides what they may do, and is
applied again at every sign-in. Logs carry fixed reason and check names, never tokens, codes or claims.
"""

from __future__ import annotations

import base64
import hmac
import html
import json
import logging
import re
import secrets
import ssl
import threading
import time
import unicodedata
from collections.abc import Callable
from functools import lru_cache
from typing import Any
from urllib.parse import quote_plus, urlencode

import httpx
from joserfc import jws, jwt
from joserfc.errors import JoseError
from joserfc.jwk import ECKey, RSAKey
from psycopg import Connection
from psycopg.types.json import Jsonb

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, audit, tx
from luna_platform.settings import Access, AccessRule, oidc_settings, settings

from .auth import digest, open_session

log = logging.getLogger("luna.oidc")
LOGIN_SECONDS = 600
LEEWAY = 60
KEEP_SECONDS, RETRY_SECONDS = 3600, 10
MAX_BYTES = 1024 * 1024
MAX_HINT = 4000  # a longer ID token would not fit in a sign-out address
CALLBACK = "/api/v1/auth/oidc/callback"
# Asymmetric only. "none" and the HMAC family are refused before any key is looked up.
KEY_TYPES = {"RS256": "RSA", "RS384": "RSA", "RS512": "RSA", "PS256": "RSA", "PS384": "RSA", "PS512": "RSA", "ES256": "EC", "ES384": "EC", "ES512": "EC"}
# Unlisted header parameters are ignored, as RFC 7515 asks, unless marked critical. Some providers send a certificate chain.
SIGNATURES = jws.JWSRegistry(algorithms=list(KEY_TYPES), strict_check_header=False)
SIGNATURES.max_header_length = 16 * 1024
REASONS = {
    "unavailable": (ErrorCode.INTERNAL, "The sign-in service is not answering. Try again in a moment."),
    "misconfigured": (ErrorCode.POLICY_DENIED, "Sign-in is not set up correctly. Contact your administrator."),
    "expired": (ErrorCode.CAPABILITY_EXPIRED, "This sign-in attempt has expired or was already used. Start again."),
    "cancelled": (ErrorCode.UNAUTHENTICATED, "Sign-in was not completed. Start again when you are ready."),
    "rejected": (ErrorCode.UNAUTHENTICATED, "The sign-in response could not be verified. Start again."),
    "not_permitted": (ErrorCode.FORBIDDEN, "Your account does not have access to DataFlowAI. Ask your administrator to grant it, then sign in again."),
}
PROVIDER_ERRORS = {"invalid_client": "misconfigured", "unauthorized_client": "misconfigured", "unsupported_grant_type": "misconfigured", "invalid_grant": "rejected"}


class SignInError(LunaError):
    """`check` names what failed, for the log. It is always one of our own words or a claim name we asked for."""

    def __init__(self, reason: str, check: str):
        super().__init__(*REASONS[reason], details={"reason": reason})
        self.reason, self.check = reason, check


# --- talking to the provider ------------------------------------------------------------------

@lru_cache
def client() -> httpx.Client:
    ca = oidc_settings().ca_file
    return httpx.Client(verify=ssl.create_default_context(cafile=ca) if ca else True, timeout=5, follow_redirects=False)


def _fetch(method: str, url: str, check: str, **options: Any) -> tuple[int, dict]:
    try:
        with client().stream(method, url, headers={"Accept": "application/json"}, **options) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise SignInError("unavailable", f"{check}_size")
        document = json.loads(body)
    except (httpx.HTTPError, httpx.InvalidURL):
        raise SignInError("unavailable", check) from None
    except ValueError:
        document = None
    if not isinstance(document, dict):
        raise SignInError("unavailable", f"{check}_format")
    return response.status_code, document


class Kept:
    """A provider document, kept for an hour. Whoever asks, it is fetched at most once every few seconds."""

    def __init__(self, load: Callable[[], Any]):
        self._load, self._lock = load, threading.Lock()
        self.clear()

    def clear(self) -> None:
        self._value, self._loaded, self._tried = None, 0.0, float("-inf")

    def get(self, refresh: bool = False) -> Any:
        with self._lock:
            now = time.monotonic()
            if now - self._loaded >= KEEP_SECONDS:
                self._value = None
            if (refresh or self._value is None) and now - self._tried >= RETRY_SECONDS:
                self._tried = now
                try:
                    self._value, self._loaded = self._load(), now
                except SignInError:
                    if self._value is None:
                        raise
            if self._value is None:
                raise SignInError("unavailable", "waiting_to_retry")
            return self._value


def _is_url(value: object) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://") if settings().is_local else "https://")


def _discover() -> dict:
    issuer = oidc_settings().issuer
    status, document = _fetch("GET", issuer.rstrip("/") + "/.well-known/openid-configuration", "discovery")
    if status != 200:
        raise SignInError("unavailable", "discovery_status")
    if document.get("issuer") != issuer:
        raise SignInError("misconfigured", "discovery_issuer")
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not _is_url(document.get(name)):
            raise SignInError("misconfigured", name)
    # Some providers support PKCE without announcing it. One that announces only weaker methods is refused.
    if "S256" not in (document.get("code_challenge_methods_supported") or ["S256"]):
        raise SignInError("misconfigured", "pkce")
    return document


def _load_keys() -> list[RSAKey | ECKey]:
    status, document = _fetch("GET", metadata.get()["jwks_uri"], "keys")
    if status != 200 or not isinstance(document.get("keys"), list):
        raise SignInError("unavailable", "keys_status")
    found: list[RSAKey | ECKey] = []
    for item in document["keys"]:
        if not isinstance(item, dict) or item.get("use", "sig") != "sig":
            continue
        try:  # one key we cannot use must not hide the others
            if item.get("kty") == "RSA":
                key = RSAKey.import_key(item)
                if key.public_key.key_size >= 2048:
                    found.append(key)
            elif item.get("kty") == "EC":
                found.append(ECKey.import_key(item))
        except (JoseError, ValueError, TypeError, KeyError):
            continue
    return found


metadata = Kept(_discover)
keys = Kept(_load_keys)


# --- checking what comes back -----------------------------------------------------------------

def _key_for(header: dict) -> RSAKey | ECKey:
    algorithm, kid = header["alg"], header.get("kid")

    def matching(candidates: list[RSAKey | ECKey]) -> list[RSAKey | ECKey]:
        return [k for k in candidates if k.key_type == KEY_TYPES[algorithm] and k.get("alg") in (None, algorithm) and (kid is None or k.get("kid") == kid)]

    found = matching(keys.get()) or matching(keys.get(refresh=True))  # an unknown key usually means the provider rotated
    if len(found) != 1:
        raise SignInError("rejected", "key")
    return found[0]


def verify_id_token(token: object, nonce: str) -> dict:
    """OpenID Connect Core 3.1.3.7. Returns the claims, or raises without saying what they were."""
    config = oidc_settings()
    if not isinstance(token, str):
        raise SignInError("rejected", "id_token_missing")
    try:
        header = jws.extract_compact(token.encode(), registry=SIGNATURES).headers()  # untrusted: only chooses among the provider's keys
        if header.get("alg") not in KEY_TYPES:
            raise SignInError("rejected", "algorithm")
        claims = jwt.decode(token, _key_for(header), registry=SIGNATURES).claims
        jwt.JWTClaimsRegistry(
            leeway=LEEWAY, iss={"essential": True, "value": config.issuer}, aud={"essential": True, "value": config.client_id},
            exp={"essential": True}, iat={"essential": True}, sub={"essential": True},
        ).validate(claims)
    except (JoseError, ValueError, TypeError) as exc:
        raise SignInError("rejected", str(getattr(exc, "claim", None) or type(exc).__name__)) from None
    sent, party, audience = claims.get("nonce"), claims.get("azp"), claims["aud"]
    if not isinstance(sent, str) or not hmac.compare_digest(sent.encode(), nonce.encode()):
        raise SignInError("rejected", "nonce")
    if party != config.client_id and (party is not None or (isinstance(audience, list) and len(audience) > 1)):
        raise SignInError("rejected", "azp")
    if claims["iat"] < time.time() - LOGIN_SECONDS - LEEWAY:
        raise SignInError("rejected", "iat")
    if not claims["sub"].isprintable() or not 0 < len(claims["sub"]) <= 255:
        raise SignInError("rejected", "sub")
    return claims


def _exchange(code: str, verifier: str) -> object:
    config, document = oidc_settings(), metadata.get()
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": config.public_url + CALLBACK, "code_verifier": verifier}
    methods = document.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    options: dict[str, Any] = {}
    if "client_secret_basic" in methods:
        options["auth"] = httpx.BasicAuth(quote_plus(config.client_id), quote_plus(config.client_secret))
    elif "client_secret_post" in methods:
        form |= {"client_id": config.client_id, "client_secret": config.client_secret}
    else:
        raise SignInError("misconfigured", "client_authentication")
    status, answer = _fetch("POST", document["token_endpoint"], "token", data=form, **options)
    if status != 200:
        error = str(answer.get("error"))
        if error in PROVIDER_ERRORS:  # our own list, so it is safe to log
            raise SignInError(PROVIDER_ERRORS[error], error)
        raise SignInError("unavailable" if status >= 500 else "rejected", "token_status")
    return answer.get("id_token")


# --- access -----------------------------------------------------------------------------------

def choose_rule(access: Access, claims: dict) -> AccessRule | None:
    """The first rule whose value the claim holds. An email address counts only if the provider verified it."""
    value: Any = claims
    for part in access.claim:
        value = value.get(part) if isinstance(value, dict) else None
    if "email" in access.claim[-1].lower() and claims.get("email_verified") is not True:
        return None
    held = {v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str)}
    return next((rule for rule in access.rules if rule.value in held), None)


def _display_name(claims: dict) -> str:
    for name in ("name", "preferred_username"):
        if isinstance(claims.get(name), str):
            clean = "".join(c for c in claims[name] if unicodedata.category(c)[0] != "C").strip()[:120]
            if clean:
                return clean
    return "Member"


def _apply_rule(conn: Connection[Row], rule: AccessRule | None, claims: dict) -> tuple[str, str] | None:
    """Make the person's memberships exactly what the rule says. Losing one ends its sessions (foreign key)."""
    who = (oidc_settings().issuer, claims["sub"])
    tenant = conn.execute("SELECT id FROM tenants WHERE slug = %s", (rule.tenant,)).fetchone() if rule else None
    if rule and tenant is None:
        log.error("sign_in_rule_names_unknown_tenant")
    if tenant:
        user = conn.execute(
            "INSERT INTO users (issuer, subject, display_name) VALUES (%s, %s, %s)"
            " ON CONFLICT (issuer, subject) DO UPDATE SET display_name = excluded.display_name RETURNING id", (*who, _display_name(claims)),
        ).fetchone()
    else:
        user = conn.execute("SELECT id FROM users WHERE issuer = %s AND subject = %s FOR UPDATE", who).fetchone()
    if user is None:
        return None
    keep = tenant["id"] if tenant else None
    for lost in conn.execute("DELETE FROM memberships WHERE user_id = %s AND tenant_id IS DISTINCT FROM %s RETURNING tenant_id", (user["id"], keep)).fetchall():
        audit(conn, lost["tenant_id"], user["id"], "membership.remove", "user", user["id"])
    if not tenant or not rule:
        return None
    grants = (rule.role.value, rule.raw_access, rule.model_download)
    changed = conn.execute(
        """INSERT INTO memberships AS m (tenant_id, user_id, role, can_access_raw, can_download_models) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (tenant_id, user_id) DO UPDATE SET role = excluded.role, can_access_raw = excluded.can_access_raw,
             can_download_models = excluded.can_download_models
           WHERE (m.role, m.can_access_raw, m.can_download_models) IS DISTINCT FROM (excluded.role, excluded.can_access_raw, excluded.can_download_models)""",
        (keep, user["id"], *grants),
    ).rowcount
    if changed:
        audit(conn, tenant["id"], user["id"], "membership.set", "user", user["id"], dict(zip(("role", "raw_access", "model_download"), grants, strict=True)))
    return str(tenant["id"]), str(user["id"])


def admit(claims: dict, id_token: str, replaces: bytes | None) -> str | None:
    """Apply the mapping and open a session. A refusal is committed and recorded before it is reported."""
    config = oidc_settings()
    with tx() as conn:
        member = _apply_rule(conn, choose_rule(config.access, claims), claims)
        if member is None:
            conn.execute("INSERT INTO audit_events (action, object_type, object_id, detail) VALUES ('sign_in.denied', 'identity', %s, %s)",
                         (digest(f"{config.issuer} {claims['sub']}").hex(), Jsonb({"reason": "no_matching_rule"})))
            return None
        if replaces and (old := conn.execute("DELETE FROM sessions WHERE token_hash = %s RETURNING tenant_id, user_id", (replaces,)).fetchone()):
            audit(conn, old["tenant_id"], old["user_id"], "session.end", "user", old["user_id"], {"reason": "replaced"})
        return open_session(conn, *member, config.session_hours, id_token if len(id_token) <= MAX_HINT else None)


# --- the flow ---------------------------------------------------------------------------------

def safe_return_path(value: str) -> str:
    """A path inside the web app. Browsers drop tabs and read a backslash as a slash, so only plain characters pass."""
    ok = len(value) <= 500 and re.fullmatch(r"/(?!/)[!-\[\]-~]*", value) and not value.startswith("/api/")
    return value if ok else "/"


def begin(return_to: str, session_token: str | None) -> tuple[str, str]:
    """Record a sign-in for this browser. Returns the provider's address and the browser's one-time secret."""
    config, document = oidc_settings(), metadata.get()
    browser, state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
    with tx() as conn:
        conn.execute("DELETE FROM login_transactions WHERE expires_at < now()")
        conn.execute(
            "INSERT INTO login_transactions (browser_hash, state_hash, nonce, code_verifier, return_to, replaces, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s))",
            (digest(browser), digest(state), nonce, verifier, safe_return_path(return_to), digest(session_token) if session_token else None, LOGIN_SECONDS),
        )
    query = urlencode({
        "response_type": "code", "client_id": config.client_id, "redirect_uri": config.public_url + CALLBACK, "scope": config.scopes, "state": state,
        "nonce": nonce, "code_challenge": base64.urlsafe_b64encode(digest(verifier)).rstrip(b"=").decode(), "code_challenge_method": "S256",
    })
    endpoint = document["authorization_endpoint"]
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}", browser


def take_transaction(browser: str, state: str) -> Row | None:
    """Commits on its own, so the row is spent even if a later step fails."""
    with tx() as conn:
        return conn.execute("DELETE FROM login_transactions WHERE browser_hash = %s AND state_hash = %s AND expires_at > now() RETURNING *",
                            (digest(browser), digest(state))).fetchone()


def finish(params: dict[str, str], browser: str | None) -> tuple[str, str]:
    """Handle the provider's response. Returns a new session token and the path to open."""
    config = oidc_settings()
    started = take_transaction(browser, params["state"]) if browser and params.get("state") else None
    if started is None:
        raise SignInError("expired", "transaction")
    if params.get("iss", config.issuer) != config.issuer:  # RFC 9207
        raise SignInError("rejected", "response_issuer")
    if "error" in params:
        raise SignInError("cancelled", "provider_refused")
    if "iss" not in params and metadata.get().get("authorization_response_iss_parameter_supported") is True:
        raise SignInError("rejected", "response_issuer")
    if not params.get("code"):
        raise SignInError("rejected", "code")
    id_token = _exchange(params["code"], started["code_verifier"])
    claims = verify_id_token(id_token, started["nonce"])
    token = admit(claims, str(id_token), started["replaces"])
    if token is None:
        raise SignInError("not_permitted", "access_mapping")
    return token, started["return_to"]


def sign_out_url(id_token: str | None) -> str | None:
    """Where to end the provider's own session (RP-initiated logout). Ours has already ended."""
    try:
        endpoint = metadata.get().get("end_session_endpoint")
    except SignInError:
        return None
    if not _is_url(endpoint):
        return None
    config = oidc_settings()
    query = {"client_id": config.client_id, "post_logout_redirect_uri": config.public_url + "/"} | ({"id_token_hint": id_token} if id_token else {})
    return f"{endpoint}{'&' if '?' in endpoint else '?'}{urlencode(query)}"


PAGE_HEADERS = {
    "Referrer-Policy": "no-referrer",  # the callback address holds a code
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


def stopped_page(message: str, retry_url: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Sign-in stopped - DataFlowAI</title>
<style>:root{{color-scheme:light dark}}body{{font:16px/1.5 system-ui,sans-serif;max-width:30rem;margin:18vh auto;padding:0 1.5rem}}h1{{font-size:1.25rem}}a{{color:inherit}}</style></head>
<body><main><h1>Sign-in stopped</h1><p role="alert">{html.escape(message)}</p><p><a href="{html.escape(retry_url)}">Sign in again</a></p></main></body></html>"""
