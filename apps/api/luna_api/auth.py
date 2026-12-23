"""Sessions, CSRF and role checks. Every request resolves a Principal server-side."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Annotated

from fastapi import Depends, Request, Response
from psycopg import Connection

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, audit, tx
from luna_platform.identity import (
    ADMINISTER,
    AUDIT,
    BUILD,
    CONFIGURE,
    EDIT,
    OPERATE,
    REVIEW,
    Principal,
    load_principal,
    require,
)
from luna_platform.settings import settings

__all__ = ["ADMINISTER", "AUDIT", "BUILD", "CONFIGURE", "EDIT", "OPERATE", "REVIEW", "Current", "Principal", "load_principal", "require"]

SESSION_HOURS = 8


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def cookie_name(name: str = "luna_session") -> str:
    """Over https the __Host- prefix stops a neighbouring subdomain from planting this cookie."""
    return f"__Host-{name}" if settings().cookie_secure else name


def current(request: Request) -> Principal:
    token = request.cookies.get(cookie_name())
    principal = load_principal(digest(token)) if token else None
    if principal is None:
        raise LunaError(ErrorCode.UNAUTHENTICATED, "Sign in to continue.")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent.encode(), principal.csrf_token.encode()):
            raise LunaError(ErrorCode.CSRF_FAILED, "Your session could not be confirmed. Reload the page and try again.")
    return principal


Current = Annotated[Principal, Depends(current)]


def open_session(conn: Connection[Row], tenant_id: str, user_id: str, hours: int, id_token: str | None = None) -> str:
    """Always a new token: nothing the browser sent before signing in is ever promoted to a session."""
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < now()")
    conn.execute(
        "INSERT INTO sessions (token_hash, tenant_id, user_id, csrf_token, expires_at, id_token) VALUES (%s, %s, %s, %s, now() + make_interval(hours => %s), %s)",
        (digest(token), tenant_id, user_id, secrets.token_urlsafe(24), hours, id_token),
    )
    audit(conn, tenant_id, user_id, "session.start", "user", user_id)
    return token


def set_session_cookie(response: Response, token: str, hours: int) -> None:
    response.set_cookie(cookie_name(), token, hours * 3600, path="/", secure=settings().cookie_secure, httponly=True, samesite="strict")


def start_session(response: Response, tenant_id: str, user_id: str) -> Principal:
    with tx() as conn:
        token = open_session(conn, tenant_id, user_id, SESSION_HOURS)
    set_session_cookie(response, token, SESSION_HOURS)
    principal = load_principal(digest(token))
    if principal is None:
        raise LunaError(ErrorCode.UNAUTHENTICATED, "Sign in to continue.")
    return principal


def end_session(response: Response, principal: Principal) -> str | None:
    """End the session and return the provider's ID token, if it had one."""
    with tx() as conn:
        row = conn.execute("DELETE FROM sessions WHERE token_hash = %s RETURNING id_token", (principal.token_hash,)).fetchone()
        audit(conn, principal.tenant_id, principal.user_id, "session.end", "user", principal.user_id)
    response.delete_cookie(cookie_name(), path="/", secure=settings().cookie_secure, httponly=True, samesite="strict")
    return row["id_token"] if row else None
