"""Process settings from the environment. Nothing here has an unsafe default."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator

from luna_domain.contracts import Role, Strict


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} must be set")
    return value


def _value(name: str) -> str:
    """The variable itself, or the contents of the file named by NAME_FILE."""
    path = os.environ.get(f"{name}_FILE", "")
    if not path:
        return _required(name)
    if os.environ.get(name):
        raise RuntimeError(f"Set {name} or {name}_FILE, not both")
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        raise RuntimeError(f"{name}_FILE could not be read") from None
    if not value:
        raise RuntimeError(f"{name}_FILE is empty")
    return value


@dataclass(frozen=True)
class Settings:
    env: str
    auth_mode: str
    database_url: str = field(repr=False)
    s3_endpoint: str
    s3_bucket: str
    s3_access_key: str = field(repr=False)
    s3_secret_key: str = field(repr=False)
    temporal_address: str
    temporal_namespace: str
    signing_key: str = field(repr=False)
    allowed_hosts: tuple[str, ...]
    cookie_secure: bool
    scanner_address: str | None
    fault_injection: bool
    planner_model: str | None
    otel_metrics_url: str | None
    otel_url: str | None
    temporal_ui: bool
    storage_status_url: str | None
    connections: bool  # whether admins may connect data stores at all
    embedder_dir: str

    @property
    def is_local(self) -> bool:
        """One computer over plain http. Everywhere else cookies and addresses must be https."""
        return self.env == "local"


def _otel_url() -> str | None:
    value = (os.environ.get("LUNA_OTEL_URL") or "").rstrip("/")
    if not value:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise RuntimeError("LUNA_OTEL_URL must be the address of an OTLP/HTTP collector, such as http://collector:4318")
    return value


def load_settings() -> Settings:
    env = _required("LUNA_ENV")
    if env not in ("local", "customer"):
        raise RuntimeError("LUNA_ENV must be 'local' or 'customer'")
    auth_mode = _required("LUNA_AUTH_MODE")
    if auth_mode not in ("local", "oidc"):
        raise RuntimeError("LUNA_AUTH_MODE must be 'local' or 'oidc'")
    scanner = os.environ.get("LUNA_SCANNER_ADDRESS") or None
    if env == "customer" and not scanner:
        raise RuntimeError("LUNA_SCANNER_ADDRESS is required outside LUNA_ENV=local")
    # The connector and the memory service have a route out, so they do not get this key. The memory service holds no files either.
    role = os.environ.get("LUNA_WORKER_ROLES")
    outward, files = role in ("connect", "memory"), role != "memory"
    signing_key = "" if outward else _required("LUNA_SIGNING_KEY")
    if len(signing_key) < 32 and not outward:
        raise RuntimeError("LUNA_SIGNING_KEY must be at least 32 characters")
    return Settings(
        env=env,
        auth_mode=auth_mode,
        database_url=_required("LUNA_DATABASE_URL"),
        s3_endpoint=_required("LUNA_S3_ENDPOINT") if files else "",
        s3_bucket=_required("LUNA_S3_BUCKET") if files else "",
        s3_access_key=_required("LUNA_S3_ACCESS_KEY") if files else "",
        s3_secret_key=_required("LUNA_S3_SECRET_KEY") if files else "",
        temporal_address=_required("LUNA_TEMPORAL_ADDRESS"),
        temporal_namespace=os.environ.get("LUNA_TEMPORAL_NAMESPACE", "default"),
        signing_key=signing_key,
        allowed_hosts=tuple(h for h in os.environ.get("LUNA_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h),
        cookie_secure=env != "local",
        scanner_address=scanner,
        fault_injection=env == "local" and os.environ.get("LUNA_FAULT_INJECTION") == "1",
        planner_model=os.environ.get("LUNA_PLANNER_MODEL") or None,
        otel_metrics_url=os.environ.get("LUNA_OTEL_METRICS_URL") or None,
        otel_url=_otel_url(),
        temporal_ui=os.environ.get("LUNA_TEMPORAL_UI") == "on",
        storage_status_url=os.environ.get("LUNA_STORAGE_STATUS_URL") or None,
        connections=bool(os.environ.get("LUNA_CONNECTOR_ALLOW", "").strip()),
        embedder_dir=os.environ.get("LUNA_EMBEDDER_DIR") or "/opt/embedder",
    )


@lru_cache
def settings() -> Settings:
    return load_settings()


# --- connections to customers' data stores -------------------------------------------------------
# Loaded only by the API, which seals credentials, and the two services with a route out, which open them.

@dataclass(frozen=True)
class ConnectorSettings:
    allow: frozenset[tuple[str, int]]  # the most an admin may approve; "*" is any host, 0 any port. None means the feature is off
    keys: tuple[bytes, ...] = field(repr=False)  # the first seals; the others only open what they sealed

    def permits(self, host: str, port: int) -> bool:
        return any(h in ("*", host) and p in (0, port) for h, p in self.allow)


def split_address(entry: str) -> tuple[str, int]:
    """`host:port`, with an IPv6 address in brackets. `*` stands for any host or any port, and alone for both."""
    host, _, port = ("*:*" if entry.strip() == "*" else entry.strip()).rpartition(":")
    port = "0" if port == "*" else "" if port == "0" else port
    host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if not host or not port.isdecimal() or int(port) > 65535 or (host != "*" and any(c in host for c in "/*@ ")):
        raise RuntimeError("LUNA_CONNECTOR_ALLOW must list host:port entries separated by commas")
    return host.lower().rstrip("."), int(port)


def load_connector_settings() -> ConnectorSettings:
    allow = frozenset(split_address(e) for e in os.environ.get("LUNA_CONNECTOR_ALLOW", "").split(",") if e.strip())
    given = os.environ.get("LUNA_CONNECTION_KEYS") or os.environ.get("LUNA_CONNECTION_KEYS_FILE")
    keys = tuple(k.strip() for k in _value("LUNA_CONNECTION_KEYS").split(",")) if given else ()
    if any(len(k) != 64 or set(k.lower()) - set("0123456789abcdef") for k in keys):
        raise RuntimeError("LUNA_CONNECTION_KEYS must list keys of 64 hexadecimal characters, separated by commas")
    if allow and not keys:
        raise RuntimeError("LUNA_CONNECTION_KEYS must be set when LUNA_CONNECTOR_ALLOW is")
    return ConnectorSettings(allow, tuple(bytes.fromhex(k) for k in keys))


@lru_cache
def connector_settings() -> ConnectorSettings:
    return load_connector_settings()

@lru_cache
def seal_keys() -> tuple[bytes, ...]:
    """Keys that protect stored model API keys. The first seals; the rest still open what they sealed."""
    keys = [k.strip() for k in _value("LUNA_SEAL_KEY").split(",") if k.strip()]
    if not keys or any(len(k) != 64 or set(k.lower()) - set("0123456789abcdef") for k in keys):
        raise RuntimeError("LUNA_SEAL_KEY must hold keys of 64 hexadecimal characters, separated by commas")
    return tuple(bytes.fromhex(k) for k in keys)


# --- OpenID Connect ---------------------------------------------------------------------------
# Loaded only by the API, so that no other service needs the client secret.

SELF_CHOSEN_CLAIMS = {"preferred_username", "name", "nickname", "given_name", "family_name", "profile", "website"}


class AccessRule(Strict):
    value: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    role: Role
    raw_access: bool = Field(False, strict=True)
    model_download: bool = Field(False, strict=True)

    @field_validator("role", mode="before")
    @classmethod
    def _current(cls, role: object) -> object:
        if role == "operator":  # it became the admin role, which can do more, so nobody gets that without a decision
            raise ValueError("the role operator no longer exists. Choose admin for people who manage people, rules and connections,"
                             " or developer for people who only watch the system")
        return role


class Access(Strict):
    """Who may enter: the first rule whose value appears in the claim decides tenant, role and grants."""

    claim: list[str] = Field(min_length=1, description="A claim name, or the path to a nested claim")
    rules: list[AccessRule] = Field(min_length=1)

    @field_validator("claim", mode="before")
    @classmethod
    def _path(cls, claim: object) -> object:
        return [claim] if isinstance(claim, str) else claim

    @field_validator("claim")
    @classmethod
    def _trustworthy(cls, claim: list[str]) -> list[str]:
        if not all(claim) or claim[-1] in SELF_CHOSEN_CLAIMS:
            raise ValueError("people can change this claim themselves")
        return claim

    @field_validator("rules")
    @classmethod
    def _unique(cls, rules: list[AccessRule]) -> list[AccessRule]:
        if len({r.value for r in rules}) != len(rules):
            raise ValueError("a value appears twice")
        return rules


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    public_url: str
    label: str
    scopes: str
    access: Access
    ca_file: str | None
    session_hours: int


def _url(name: str, https_only: bool) -> str:
    value = _required(name)
    parts = urlsplit(value)
    if parts.scheme not in (("https",) if https_only else ("https", "http")) or not parts.hostname:
        raise RuntimeError(f"{name} must be an https address")
    if parts.username or parts.query or parts.fragment:
        raise RuntimeError(f"{name} must not contain credentials, a query or a fragment")
    return value


def session_issuer() -> str:
    """The issuer alone, for services that check a session but must not hold the client secret."""
    return _url("LUNA_OIDC_ISSUER", not settings().is_local)


def load_oidc_settings() -> OidcSettings:
    base = settings()
    if base.auth_mode != "oidc":
        raise RuntimeError("LUNA_AUTH_MODE is not 'oidc'")
    public_url = _url("LUNA_PUBLIC_URL", not base.is_local).rstrip("/")
    host = urlsplit(public_url).hostname or ""
    if urlsplit(public_url).path:
        raise RuntimeError("LUNA_PUBLIC_URL must not contain a path")
    if not any(h in ("*", host) or (h.startswith("*.") and host.endswith(h[1:])) for h in base.allowed_hosts):
        raise RuntimeError("LUNA_ALLOWED_HOSTS must include the host in LUNA_PUBLIC_URL")
    try:
        access = Access.model_validate_json(_value("LUNA_OIDC_ACCESS"))
    except ValidationError as exc:
        problems = ", ".join(".".join(map(str, e["loc"])) + ": " + e["msg"] for e in exc.errors()[:5])
        raise RuntimeError(f"LUNA_OIDC_ACCESS is not valid ({problems})") from None
    scopes = os.environ.get("LUNA_OIDC_SCOPES") or "openid profile"
    if "openid" not in scopes.split():
        raise RuntimeError("LUNA_OIDC_SCOPES must include openid")
    hours = os.environ.get("LUNA_OIDC_SESSION_HOURS") or "8"
    if not hours.isdecimal() or not 1 <= int(hours) <= 24:
        raise RuntimeError("LUNA_OIDC_SESSION_HOURS must be between 1 and 24")
    return OidcSettings(
        issuer=_url("LUNA_OIDC_ISSUER", not base.is_local),
        client_id=_required("LUNA_OIDC_CLIENT_ID"),
        client_secret=_value("LUNA_OIDC_CLIENT_SECRET"),
        public_url=public_url,
        label=os.environ.get("LUNA_OIDC_LABEL") or "Continue with your organization account",
        scopes=scopes,
        access=access,
        ca_file=os.environ.get("LUNA_OIDC_CA_FILE") or None,
        session_hours=int(hours),
    )


@lru_cache
def oidc_settings() -> OidcSettings:
    return load_oidc_settings()
