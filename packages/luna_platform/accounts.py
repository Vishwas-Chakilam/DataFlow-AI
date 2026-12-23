"""Email and password accounts, and the one-time links that create them.

Nobody is given an account by default. The first link comes from the server's own command line:

    python -m luna_platform.accounts setup-link        a link for the first admin; nothing once someone has joined
    python -m luna_platform.accounts new-organization  a link for a further organization and its first admin
    python -m luna_platform.accounts reset EMAIL       a link to set a new password
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import timedelta
from threading import BoundedSemaphore

from psycopg import Connection

from luna_domain.contracts import Role
from luna_domain.errors import ErrorCode, LunaError

from .db import Row, audit, tx

ISSUER = "local"
MIN_PASSWORD, MAX_PASSWORD = 12, 200
EMAIL = re.compile(r"[^\s@<>\"']{1,64}@[^\s@<>\"']{1,185}\.[^\s@<>\"'.]{2,63}")
COMMON = ("password", "123456", "qwerty", "letmein", "welcome", "dataflow", "admin", "iloveyou", "abc123")
LOG_N, R, P = 15, 8, 3
FREE_TRIES, LONGEST_LOCK = 5, 900
JOIN, RESET, SETUP = timedelta(days=7), timedelta(hours=24), timedelta(hours=24)

# Each hash takes 32 MB, so only a few may run at once however many people sign in.
_hashing = BoundedSemaphore(3)


def _scrypt(password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    if not _hashing.acquire(timeout=10):
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Many people are signing in right now. Try again in a moment.")
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**log_n, r=r, p=p, maxmem=2**(log_n + 11), dklen=32)
    finally:
        _hashing.release()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    parts = [base64.b64encode(b).decode() for b in (salt, _scrypt(password, salt, LOG_N, R, P))]
    return "$".join(["scrypt", str(LOG_N), str(R), str(P), *parts])


def verify_password(password: str, stored: str) -> bool:
    _, log_n, r, p, salt, expected = stored.split("$")
    return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), int(log_n), int(r), int(p)), base64.b64decode(expected))


# Checked when an email is unknown, so that the answer takes as long as for a known one.
NOBODY = "$".join(["scrypt", str(LOG_N), str(R), str(P), base64.b64encode(bytes(16)).decode(), base64.b64encode(bytes(32)).decode()])


def clean_email(value: str) -> str:
    email = value.strip().lower()
    if not EMAIL.fullmatch(email):
        raise invalid("email", "Enter a full email address, such as name@example.com.")
    return email


def check_password(password: str, email: str) -> None:
    lowered = rest = password.lower()
    for word in COMMON:
        rest = rest.replace(word, "")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise invalid("password", f"Use {MIN_PASSWORD} to {MAX_PASSWORD} characters. Several unrelated words work well.")
    if len(set(lowered)) < 5 or email.split("@")[0] in lowered or len(rest) < 6:
        raise invalid("password", "This password is easy to guess. Several unrelated words work well.")


def invalid(field: str, message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": field, "message": message}]})


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def issue(conn: Connection[Row], purpose: str, lasts: timedelta, **values: object) -> tuple[Row, str]:
    """Store a one-time link and return it with its token, which is not kept."""
    token = secrets.token_urlsafe(32)
    row = {"token_hash": token_hash(token), "purpose": purpose, **values}
    columns = ", ".join(row)  # names come from this module's callers, never from a request
    created = conn.execute(
        f"INSERT INTO invitations ({columns}, expires_at) VALUES ({', '.join(['%s'] * len(row))}, now() + %s) RETURNING *",  # type: ignore[arg-type]  # noqa: S608
        (*row.values(), lasts),
    ).fetchone()
    assert created is not None
    return created, token


def open_link(conn: Connection[Row], token: str, claim: bool = False) -> Row:
    """The link behind a token. Claiming it uses it up, once, however many requests arrive together."""
    where = "token_hash = %s AND used_at IS NULL AND expires_at > now()"
    query = f"UPDATE invitations SET used_at = now() WHERE {where} RETURNING *" if claim else f"SELECT * FROM invitations WHERE {where}"  # noqa: S608
    row = conn.execute(query, (token_hash(token),)).fetchone()  # type: ignore[arg-type]
    if row is None:
        raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "This link has been used or has expired. Ask your administrator for a new one.")
    return row


@dataclass(frozen=True)
class Member:
    tenant_id: str
    user_id: str


def sign_in(email: str, password: str) -> Member:
    """One answer for a wrong password, an unknown email, a disabled account and a paused one."""
    with tx() as conn:
        row = conn.execute(
            """SELECT u.id AS user_id, m.tenant_id, c.password_hash, m.disabled_at, c.locked_until > now() AS locked
                 FROM users u JOIN credentials c ON c.user_id = u.id JOIN memberships m ON m.user_id = u.id
                WHERE u.issuer = %s AND u.subject = %s""", (ISSUER, email.strip().lower()),
        ).fetchone()
    right = verify_password(password, row["password_hash"] if row else NOBODY)
    if row and right and not row["locked"] and row["disabled_at"] is None:
        with tx() as conn:
            conn.execute("UPDATE credentials SET failures = 0, locked_until = NULL WHERE user_id = %s", (row["user_id"],))
            conn.execute("UPDATE users SET last_sign_in_at = now() WHERE id = %s", (row["user_id"],))
        return Member(str(row["tenant_id"]), str(row["user_id"]))
    if row and not right and not row["locked"]:
        with tx() as conn:
            failures = conn.execute("UPDATE credentials SET failures = failures + 1 WHERE user_id = %s RETURNING failures", (row["user_id"],)).fetchone()
            if failures and failures["failures"] >= FREE_TRIES:
                pause = min(LONGEST_LOCK, 30 * 2 ** (failures["failures"] - FREE_TRIES))
                conn.execute("UPDATE credentials SET locked_until = now() + make_interval(secs => %s) WHERE user_id = %s", (pause, row["user_id"]))
                audit(conn, str(row["tenant_id"]), str(row["user_id"]), "sign_in.paused", "user", row["user_id"], {"seconds": pause})
    raise LunaError(ErrorCode.UNAUTHENTICATED, "That email and password do not match. After several wrong tries, sign-in pauses for up to 15 minutes.")


def set_password(conn: Connection[Row], user_id: str, password: str) -> None:
    """Every session ends, because a new password usually means the old one is no longer trusted."""
    conn.execute(
        "INSERT INTO credentials (user_id, password_hash) VALUES (%s, %s) ON CONFLICT (user_id) DO UPDATE"
        " SET password_hash = excluded.password_hash, changed_at = now(), failures = 0, locked_until = NULL", (user_id, hash_password(password)))
    conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))


def _new_tenant(conn: Connection[Row], name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "organization"
    if conn.execute("SELECT 1 FROM tenants WHERE slug = %s", (slug,)).fetchone():
        slug = f"{slug}-{secrets.token_hex(3)}"
    row = conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING id", (slug, name)).fetchone()
    assert row is not None
    return str(row["id"])


def accept(token: str, password: str, name: str, email: str | None, organization: str | None) -> Member:
    """Use a link: join, start an organization, or set a new password."""
    with tx() as conn:
        link = open_link(conn, token, claim=True)
        if link["purpose"] == "reset":
            person = conn.execute("SELECT u.id, u.subject, m.tenant_id, m.disabled_at FROM users u JOIN memberships m ON m.user_id = u.id WHERE u.id = %s", (link["user_id"],)).fetchone()
            if person is None or person["disabled_at"] is not None:
                raise LunaError(ErrorCode.FORBIDDEN, "This account is turned off. Ask your administrator.")
            check_password(password, person["subject"])
            set_password(conn, str(person["id"]), password)
            audit(conn, str(person["tenant_id"]), str(person["id"]), "password.reset", "user", person["id"])
            return Member(str(person["tenant_id"]), str(person["id"]))

        if not name.strip():
            raise invalid("name", "Enter your name.")
        address = clean_email(link["email"] or email or "")
        check_password(password, address)
        if link["purpose"] == "organization":
            if not (organization or "").strip():
                raise invalid("organization", "Enter the name of your organization.")
            tenant, role, raw, models = _new_tenant(conn, str(organization).strip()), Role.ADMIN.value, True, True
        else:
            tenant, role, raw, models = str(link["tenant_id"]), link["role"], link["can_access_raw"], link["can_download_models"]
        user = conn.execute("INSERT INTO users (issuer, subject, display_name, last_sign_in_at) VALUES (%s, %s, %s, now()) ON CONFLICT DO NOTHING RETURNING id",
                            (ISSUER, address, name.strip())).fetchone()
        if user is None:
            raise LunaError(ErrorCode.CONFLICT, "This email already has an account. Sign in instead.")
        conn.execute("INSERT INTO memberships (tenant_id, user_id, role, can_access_raw, can_download_models) VALUES (%s, %s, %s, %s, %s)",
                     (tenant, user["id"], role, raw, models))
        set_password(conn, str(user["id"]), password)
        audit(conn, tenant, str(user["id"]), "member.join", "user", user["id"], {"role": role})
        return Member(tenant, str(user["id"]))


def main(command: list[str]) -> int:
    with tx() as conn:
        match command:
            case ["setup-link"]:
                conn.execute("SELECT pg_advisory_xact_lock(7301945)")
                if conn.execute("SELECT 1 FROM users WHERE issuer = %s LIMIT 1", (ISSUER,)).fetchone():
                    return 0
                conn.execute("DELETE FROM invitations WHERE purpose = 'organization' AND used_at IS NULL")
                print(issue(conn, "organization", SETUP)[1])
            case ["new-organization"]:
                print(issue(conn, "organization", SETUP)[1])
            case ["reset", email]:
                user = conn.execute("SELECT id FROM users WHERE issuer = %s AND subject = %s", (ISSUER, email.strip().lower())).fetchone()
                if user is None:
                    print("No account has this email.", file=sys.stderr)
                    return 1
                print(issue(conn, "reset", RESET, user_id=user["id"])[1])
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
