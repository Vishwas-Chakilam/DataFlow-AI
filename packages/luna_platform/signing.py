"""Short-lived, single-object capabilities for upload and download."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from luna_domain.errors import ErrorCode, LunaError

from .settings import settings


def _mac(body: bytes) -> bytes:
    return hmac.new(settings().signing_key.encode(), body, hashlib.sha256).digest()


def issue(purpose: str, object_id: str, tenant_id: str, user_id: str, ttl_seconds: int) -> tuple[str, int]:
    expires = int(time.time()) + ttl_seconds
    body = json.dumps([purpose, object_id, tenant_id, user_id, expires], separators=(",", ":")).encode()
    return ".".join(base64.urlsafe_b64encode(part).decode().rstrip("=") for part in (body, _mac(body))), expires


def verify(token: str, purpose: str, tenant_id: str, user_id: str) -> str:
    """Return the object ID, or raise. The caller must still authorize that object."""
    try:
        body, mac = (base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)) for p in token.split("."))
        valid = hmac.compare_digest(mac, _mac(body))
        got_purpose, object_id, got_tenant, got_user, expires = json.loads(body) if valid else (None,) * 5
    except (ValueError, TypeError) as exc:
        raise LunaError(ErrorCode.FORBIDDEN, "This link is not valid.") from exc
    if not valid or (got_purpose, got_tenant, got_user) != (purpose, tenant_id, user_id):
        raise LunaError(ErrorCode.FORBIDDEN, "This link is not valid.")
    if expires < time.time():
        raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "This link has expired. Request a new one.")
    return object_id
