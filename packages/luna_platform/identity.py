"""Who is asking, and what they may do. Every service loads this from the database for itself."""

from __future__ import annotations

from dataclasses import dataclass

from luna_domain.contracts import Role, Sensitivity
from luna_domain.errors import ErrorCode, LunaError

from .accounts import ISSUER
from .db import tx
from .settings import session_issuer, settings

EDIT = (Role.ANALYST, Role.REVIEWER, Role.DEVELOPER, Role.ADMIN)
REVIEW = (Role.REVIEWER, Role.ADMIN)
BUILD = (Role.DEVELOPER, Role.ADMIN)
OPERATE = (Role.DEVELOPER, Role.ADMIN)
ADMINISTER = (Role.ADMIN,)
CONFIGURE = (Role.ADMIN,)  # connections, skills, plugins, memory stores and the language model
AUDIT = (Role.REVIEWER, Role.DEVELOPER, Role.ADMIN)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    tenant_name: str
    user_id: str
    display_name: str
    role: Role
    can_access_raw: bool
    can_download_models: bool
    csrf_token: str
    token_hash: bytes

    def may_read(self, sensitivity: str, kind: str) -> bool:
        if sensitivity == Sensitivity.AGGREGATE:
            return True
        if sensitivity == Sensitivity.INTERNAL:
            return kind == "bundle" and self.can_download_models
        return self.can_access_raw and (kind != "bundle" or self.can_download_models)  # some model files hold past records


def load_principal(token_hash: bytes) -> Principal | None:
    """Only identities from the current sign-in method count, so changing the method ends older sessions."""
    issuer = ISSUER if settings().auth_mode == "local" else session_issuer()
    with tx() as conn:
        row = conn.execute(
            """SELECT s.tenant_id, s.user_id, s.csrf_token, t.name, u.display_name, m.role, m.can_access_raw, m.can_download_models
                 FROM sessions s JOIN memberships m USING (tenant_id, user_id) JOIN tenants t ON t.id = s.tenant_id
                 JOIN users u ON u.id = s.user_id WHERE s.token_hash = %s AND s.expires_at > now() AND m.disabled_at IS NULL AND u.issuer = %s""", (token_hash, issuer),
        ).fetchone()
    if row is None:
        return None
    return Principal(
        tenant_id=str(row["tenant_id"]), tenant_name=row["name"], user_id=str(row["user_id"]), display_name=row["display_name"],
        role=Role(row["role"]), can_access_raw=row["can_access_raw"], can_download_models=row["can_download_models"],
        csrf_token=row["csrf_token"], token_hash=token_hash,
    )


def require(principal: Principal, *roles: Role) -> None:
    if principal.role not in roles:
        raise LunaError(ErrorCode.FORBIDDEN, f"Your role ({principal.role}) cannot do this.")
