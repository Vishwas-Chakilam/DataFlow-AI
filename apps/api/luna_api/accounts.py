"""Sign-in with an email and password, one-time links, people and organization settings."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response
from psycopg import Connection
from psycopg.types.json import Jsonb

from luna_domain.contracts import Role
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import accounts
from luna_platform.db import Row, audit, tx
from luna_platform.settings import settings

from . import schemas as s
from .auth import ADMINISTER, Current, Principal, require, start_session
from .queries import one, tenant_policy, usage

router = APIRouter(prefix="/api/v1")
PEOPLE = """SELECT u.id, u.display_name, u.subject AS email, u.last_sign_in_at, m.role, m.can_access_raw, m.can_download_models,
                   m.disabled_at IS NOT NULL AS disabled FROM memberships m JOIN users u ON u.id = m.user_id WHERE m.tenant_id = %s"""


def session_view(principal: Principal) -> s.SessionView:
    with tx() as conn:
        totals, policy = usage(conn, principal.tenant_id), tenant_policy(conn, principal.tenant_id)
    return s.SessionView(
        user_id=uuid.UUID(principal.user_id), display_name=principal.display_name, tenant_name=principal.tenant_name, role=principal.role,
        can_access_raw=principal.can_access_raw, can_download_models=principal.can_download_models, csrf_token=principal.csrf_token,
        policy=policy, **totals,
    )


def _local(request: Request | None = None) -> None:
    if settings().auth_mode != "local":
        raise LunaError(ErrorCode.NOT_FOUND, "Accounts are managed by your organization's sign-in service.")
    # There is no session to protect yet, so refuse requests that another site makes the browser send.
    if request is not None and request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise LunaError(ErrorCode.CSRF_FAILED, "Sign in from the DataFlowAI page.")


# --- signing in -------------------------------------------------------------------------------

@router.post("/auth/local")
def sign_in(body: s.SignIn, request: Request, response: Response) -> s.SessionView:
    _local(request)
    member = accounts.sign_in(body.email, body.password.get_secret_value())
    return session_view(start_session(response, member.tenant_id, member.user_id))


@router.post("/auth/link")
def read_link(body: s.LinkToken, request: Request) -> s.LinkView:
    """What a one-time link is for. The token is in the body, so it reaches no address or log."""
    _local(request)
    with tx() as conn:
        link = accounts.open_link(conn, body.token)
        tenant = conn.execute("SELECT name FROM tenants WHERE id = %s", (link["tenant_id"],)).fetchone()
        person = conn.execute("SELECT subject FROM users WHERE id = %s", (link["user_id"],)).fetchone()
    return s.LinkView(purpose=link["purpose"], email=person["subject"] if person else link["email"], organization=tenant["name"] if tenant else None, role=link["role"])


@router.post("/auth/link/accept")
def accept_link(body: s.LinkAccept, request: Request, response: Response) -> s.SessionView:
    _local(request)
    member = accounts.accept(body.token, body.password.get_secret_value(), body.name, body.email, body.organization)
    return session_view(start_session(response, member.tenant_id, member.user_id))


@router.post("/account/password")
def change_password(body: s.PasswordChange, principal: Current, response: Response) -> s.SessionView:
    """Ends every session of this person, then starts a new one here."""
    _local()
    with tx() as conn:
        person = one(conn.execute("SELECT u.subject, c.password_hash FROM users u JOIN credentials c ON c.user_id = u.id WHERE u.id = %s", (principal.user_id,)).fetchone(), "account")
    accounts.sign_in(person["subject"], body.current.get_secret_value())  # counts wrong tries like any sign-in
    new = body.new.get_secret_value()
    accounts.check_password(new, person["subject"])
    with tx() as conn:
        accounts.set_password(conn, principal.user_id, new)
        audit(conn, principal.tenant_id, principal.user_id, "password.change", "user", principal.user_id)
    return session_view(start_session(response, principal.tenant_id, principal.user_id))


# --- people -----------------------------------------------------------------------------------

@router.get("/people")
def people(principal: Current) -> s.PeopleView:
    require(principal, *ADMINISTER)
    with tx() as conn:
        rows = conn.execute(PEOPLE + " ORDER BY u.display_name", (principal.tenant_id,)).fetchall()
        links = conn.execute(
            """SELECT i.*, u.display_name AS invited_by FROM invitations i JOIN users u ON u.id = i.created_by
                WHERE i.tenant_id = %s AND i.purpose = 'join' AND i.used_at IS NULL AND i.expires_at > now() ORDER BY i.created_at DESC""", (principal.tenant_id,)).fetchall()
    return s.PeopleView(managed_here=settings().auth_mode == "local", people=[_person(r) for r in rows], invitations=[s.InvitationView(**r) for r in links])


def _person(row: Row) -> s.PersonView:
    # With a sign-in service, the subject is that service's own identifier, not an email address.
    return s.PersonView(**(row | {"email": row["email"] if settings().auth_mode == "local" else None}))


@router.post("/people/invitations", status_code=201)
def invite(body: s.InvitationCreate, principal: Current) -> s.InvitationCreated:
    """The link is shown once, for the admin to pass on. Nothing is emailed."""
    require(principal, *ADMINISTER)
    _local()
    email = accounts.clean_email(body.email)
    with tx() as conn:
        if conn.execute("SELECT 1 FROM users WHERE issuer = %s AND subject = %s", (accounts.ISSUER, email)).fetchone():
            raise accounts.invalid("email", "This email already has an account.")
        conn.execute("DELETE FROM invitations WHERE tenant_id = %s AND purpose = 'join' AND email = %s AND used_at IS NULL", (principal.tenant_id, email))
        row, token = accounts.issue(conn, "join", accounts.JOIN, tenant_id=principal.tenant_id, email=email, role=body.role.value,
                                    can_access_raw=body.can_access_raw, can_download_models=body.can_download_models, created_by=principal.user_id)
        audit(conn, principal.tenant_id, principal.user_id, "member.invite", "invitation", row["id"], {"role": body.role.value})
    return s.InvitationCreated(**row, invited_by=principal.display_name, token=token)


@router.delete("/people/invitations/{invitation_id}", status_code=204)
def withdraw(invitation_id: uuid.UUID, principal: Current) -> None:
    require(principal, *ADMINISTER)
    with tx() as conn:
        one(conn.execute("DELETE FROM invitations WHERE id = %s AND tenant_id = %s AND purpose = 'join' AND used_at IS NULL RETURNING id", (invitation_id, principal.tenant_id)).fetchone(), "invitation")
        audit(conn, principal.tenant_id, principal.user_id, "member.invite_withdrawn", "invitation", invitation_id)


def _other_admin(conn: Connection[Row], tenant_id: str, user_id: uuid.UUID) -> bool:
    return conn.execute("SELECT 1 FROM memberships WHERE tenant_id = %s AND user_id <> %s AND role = 'admin' AND disabled_at IS NULL LIMIT 1", (tenant_id, user_id)).fetchone() is not None


@router.patch("/people/{user_id}")
def change_person(user_id: uuid.UUID, body: s.PersonChange, principal: Current) -> s.PersonView:
    require(principal, *ADMINISTER)
    _local()
    with tx() as conn:
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))  # two admins must not remove each other at once
        before = one(conn.execute(PEOPLE + " AND u.id = %s", (principal.tenant_id, user_id)).fetchone(), "person")
        after = before | {k: v for k, v in body.model_dump(mode="json", exclude_none=True).items()}
        if (after["role"] != Role.ADMIN or after["disabled"]) and not before["disabled"] and before["role"] == Role.ADMIN and not _other_admin(conn, principal.tenant_id, user_id):
            raise LunaError(ErrorCode.CONFLICT, "This is the only admin. Make someone else an admin first.")
        conn.execute(
            """UPDATE memberships SET role = %s, can_access_raw = %s, can_download_models = %s,
                      disabled_at = CASE WHEN %s THEN coalesce(disabled_at, now()) END WHERE tenant_id = %s AND user_id = %s""",
            (after["role"], after["can_access_raw"], after["can_download_models"], after["disabled"], principal.tenant_id, user_id))
        if after["disabled"]:
            conn.execute("DELETE FROM sessions WHERE tenant_id = %s AND user_id = %s", (principal.tenant_id, user_id))
            conn.execute("DELETE FROM invitations WHERE user_id = %s AND purpose = 'reset' AND used_at IS NULL", (user_id,))
        changed = {k: after[k] for k in ("role", "can_access_raw", "can_download_models", "disabled") if after[k] != before[k]}
        if changed:
            audit(conn, principal.tenant_id, principal.user_id, "member.change", "user", user_id, changed)
    return _person(after)


@router.post("/people/{user_id}/reset", status_code=201)
def reset_password(user_id: uuid.UUID, principal: Current) -> s.ResetCreated:
    """A link for the person to choose a new password. An admin never sees or sets it."""
    require(principal, *ADMINISTER)
    _local()
    with tx() as conn:
        person = one(conn.execute(PEOPLE + " AND u.id = %s", (principal.tenant_id, user_id)).fetchone(), "person")
        if person["disabled"]:
            raise LunaError(ErrorCode.CONFLICT, "This account is turned off. Turn it on first.")
        conn.execute("DELETE FROM invitations WHERE user_id = %s AND purpose = 'reset' AND used_at IS NULL", (user_id,))
        row, token = accounts.issue(conn, "reset", accounts.RESET, tenant_id=principal.tenant_id, user_id=user_id, created_by=principal.user_id)
        audit(conn, principal.tenant_id, principal.user_id, "password.reset_link", "user", user_id)
    return s.ResetCreated(token=token, expires_at=row["expires_at"])


# --- organization -----------------------------------------------------------------------------

@router.patch("/organization")
def change_organization(body: s.OrganizationChange, principal: Current) -> s.SessionView:
    """Rename the organization or change its rules. Runs already started keep the rules they began with."""
    require(principal, *ADMINISTER)
    with tx() as conn:
        if body.name is not None:
            conn.execute("UPDATE tenants SET name = %s WHERE id = %s", (body.name.strip(), principal.tenant_id))
            audit(conn, principal.tenant_id, principal.user_id, "organization.rename", "tenant", principal.tenant_id)
        if body.policy is not None:
            before, after = tenant_policy(conn, principal.tenant_id).model_dump(mode="json"), body.policy.model_dump(mode="json")
            conn.execute("UPDATE tenants SET policy = %s WHERE id = %s", (Jsonb(after), principal.tenant_id))
            audit(conn, principal.tenant_id, principal.user_id, "organization.policy", "tenant", principal.tenant_id, {k: v for k, v in after.items() if before[k] != v})
    return session_view(Principal(**{**principal.__dict__, "tenant_name": (body.name or principal.tenant_name).strip()}))
