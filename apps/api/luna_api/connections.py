"""Connections to customers' data stores, and the tables or files imported through them.

Nothing here opens a connection: checks and imports are queued for the connector service. A password
goes in and never comes out; no response model has a field for it.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from cryptography import x509
from fastapi import APIRouter, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, SecretStr, field_validator

from luna_connect.egress import OFF, permitted
from luna_domain.contracts import MAX_COLUMNS, Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, audit, enqueue, tx
from luna_platform.sealing import seal
from luna_platform.settings import connector_settings
from luna_platform.triggers import detach, request_import

from .auth import CONFIGURE, EDIT, Current, Principal, require
from .queries import one

connector_settings()  # refuse to start with an incomplete configuration
router = APIRouter(prefix="/api/v1")
MOST = 200
Kind = Literal["postgresql", "mysql", "mongodb", "s3", "web"]  # SQL Server joins once its reader has been tried on a real one
Tls = Literal["verify", "unverified", "off"]


Host: Any = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9._:-]+$", description="The server's name or address, without a scheme or port")


class ConnectionFields(Strict):
    name: str = Field(min_length=1, max_length=120)
    host: str = Host
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$", description="The database, the bucket for s3, or the start of every path for web")
    username: str = Field(max_length=256, description="The user, the access key ID for s3, or for web the name of a header such as Authorization, if one is needed")
    region: str | None = Field(None, max_length=40, pattern=r"^[a-z0-9-]+$", description="Only for s3")
    tls: Tls = Field("verify", description="unverified encrypts without checking who answers; off sends everything in the clear")
    ca_pem: str | None = Field(None, max_length=100_000, description="Certificates of the authority that issued the server's certificate, if it is a private one")

    @field_validator("ca_pem")
    @classmethod
    def _certificates(cls, text: str | None) -> str | None:
        if not text or not text.strip():
            return None
        try:
            x509.load_pem_x509_certificates(text.encode("ascii"))
        except ValueError:
            raise ValueError("Paste certificates in PEM form") from None
        return text


class ConnectionCreate(ConnectionFields):
    kind: Kind
    password: SecretStr = Field(SecretStr(""), max_length=4096, description="The password, the secret key for s3, or the header's value for web. Stored encrypted and never returned.")


class ConnectionEdit(ConnectionFields):
    expected_revision: int
    ca_pem: str | None = Field(None, max_length=100_000, description="Left out keeps the stored certificates; null removes them")
    password: SecretStr | None = Field(None, max_length=4096, description="Needed again when the address, user or encryption changes")


class CatalogColumn(BaseModel):
    name: str
    type: str
    readable: bool
    marks_new_rows: bool


class CatalogTable(BaseModel):
    schema_name: str = Field(validation_alias="schema")
    table: str
    columns: list[CatalogColumn]


class ConnectionView(BaseModel):
    id: UUID
    name: str
    kind: Kind
    host: str
    port: int
    database: str
    username: str | None = Field(description="Only admins see it")
    region: str | None
    tls: Tls
    has_ca: bool | None = Field(description="Only admins see it")
    revision: int
    check_status: Literal["running", "ok", "failed"] | None
    check_message: str | None
    checked_at: datetime | None
    created_by: str
    created_at: datetime


class HostApproval(Strict):
    host: str = Host
    port: int = Field(ge=1, le=65535)


class ApprovedHost(BaseModel):
    id: UUID
    host: str
    port: int
    approved_by: str
    created_at: datetime


class ConnectionList(BaseModel):
    enabled: bool
    message: str | None = Field(description="Why connections cannot be used, when they are off")
    hosts: list[ApprovedHost] = Field(description="Servers an admin approved. Only admins see them.")
    connections: list[ConnectionView]


class SourceCreate(Strict):
    connection_id: UUID
    name: str = Field(min_length=1, max_length=200, description="The dataset that imports add versions to")
    schema_name: str | None = Field(None, max_length=128, description="Not used for s3 and web")
    table_name: str = Field(max_length=1024, pattern=r"^[^\x00-\x1f\x7f]*$", description="The table or collection, the prefix for s3, or the path for web")
    columns: list[str] = Field(default_factory=list, max_length=MAX_COLUMNS, description="Empty means every column that can be read")
    cursor_column: str | None = Field(None, max_length=128, description="A column that grows with every new row. Each import then brings only rows after the last one.")
    web: WebOptions | None = Field(None, description="Only for web")
    start_after: str | None = Field(None, max_length=40, pattern=r"^[0-9T:.+\- Z]+$", description="Skip rows up to this value of the cursor column")


class WebOptions(Strict):
    """How to read a JSON answer. Files need none of this."""

    records_at: str | None = Field(None, min_length=1, max_length=200, examples=["data.items"], description="Where the list of records is, if the answer holds more than one list")
    paging: Literal["none", "next_link", "page_number"] = "none"
    page_param: str = Field("page", pattern=r"^[A-Za-z0-9_.\[\]-]{1,40}$")


class ImportView(BaseModel):
    id: UUID
    seq: int
    status: Literal["queued", "running", "imported", "unchanged", "failed"]
    row_count: int | None
    dataset_version_id: UUID | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class SourceView(BaseModel):
    id: UUID
    project_id: UUID
    connection_id: UUID
    connection_name: str
    kind: Kind
    name: str
    schema_name: str | None
    table_name: str
    columns: list[str]
    cursor_column: str | None
    created_at: datetime
    last_import: ImportView | None


def _enabled() -> None:
    if not connector_settings().allow:
        raise LunaError(ErrorCode.CONNECTOR_OFF, OFF)


def _invalid(field: str, message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": field, "message": message}]})


HOSTS = "SELECT a.id, a.host, a.port, a.created_at, u.display_name AS approved_by FROM approved_hosts a JOIN users u ON u.id = a.approved_by WHERE a.tenant_id = %s"
CONNECTIONS = """SELECT c.id, c.name, c.kind, c.host, c.port, c.database_name AS database, c.username, c.region, c.tls, c.ca_pem IS NOT NULL AS has_ca, c.revision,
                        c.check_status, c.check_message, c.checked_at, c.created_at, u.display_name AS created_by
                   FROM connections c JOIN users u ON u.id = c.created_by WHERE c.tenant_id = %s"""


def _view(conn: Any, principal: Principal, connection_id: UUID) -> ConnectionView:
    return _shown(principal, one(conn.execute(CONNECTIONS + " AND c.id = %s", (principal.tenant_id, connection_id)).fetchone(), "connection"))


def _check_login(kind: str, username: str, password: str | None) -> None:
    if kind != "web":
        if not username or password == "":
            raise _invalid("password" if username else "username", "This kind of connection needs a user and a password.")
    elif not re.fullmatch(r"[A-Za-z0-9-]{0,100}", username) or username.lower() in ("host", "cookie", "content-length", "transfer-encoding", "connection"):
        raise _invalid("username", "Give the name of a header, such as Authorization or X-API-Key.")
    elif password and (not username or not re.fullmatch(r"[\x20-\x7e]+", password)):
        raise _invalid("password", "Give the header's name and its whole value, for example Bearer followed by the token.")


def _shown(principal: Principal, row: Row) -> ConnectionView:
    return ConnectionView(**row | ({} if principal.role in CONFIGURE else {"username": None, "has_ca": None}))


def _approved(conn: Any, tenant_id: str, host: str, port: int) -> str:
    """The connector checks this again each time, so removing an approval ends access at once."""
    host = permitted(host, port)
    if not conn.execute("SELECT 1 FROM approved_hosts WHERE tenant_id = %s AND host = %s AND port = %s", (tenant_id, host, port)).fetchone():
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, "This server is not approved yet. Ask an admin to approve its address and port.",
                        details={"fields": [{"field": "host", "message": "An admin has to approve this address and port first."}]})
    return host


def _start_check(conn: Any, tenant_id: str, connection_id: UUID) -> None:
    check_id = uuid.uuid4()
    conn.execute("UPDATE connections SET check_id = %s, check_status = 'running', check_code = NULL, check_message = NULL WHERE id = %s", (check_id, connection_id))
    enqueue(conn, tenant_id, "check_connection", str(check_id), {"connection_id": str(connection_id)})


@router.get("/connections")
def list_connections(principal: Current) -> ConnectionList:
    require(principal, *EDIT)
    allow = connector_settings().allow
    with tx() as conn:
        rows = conn.execute(CONNECTIONS + " ORDER BY lower(c.name) LIMIT %s", (principal.tenant_id, MOST)).fetchall()
        hosts = conn.execute(HOSTS + " ORDER BY a.host, a.port LIMIT %s", (principal.tenant_id, MOST)).fetchall() if principal.role in CONFIGURE else []
    return ConnectionList(enabled=bool(allow), message=None if allow else OFF, hosts=[ApprovedHost(**h) for h in hosts], connections=[_shown(principal, r) for r in rows])


@router.post("/connection-hosts", status_code=201)
def approve_host(body: HostApproval, principal: Current) -> ApprovedHost:
    """Let connections reach one server. The installation's own limit still applies."""
    require(principal, *CONFIGURE)
    host = permitted(body.host, body.port)
    with tx() as conn:
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))
        if conn.execute("SELECT count(*) AS n FROM approved_hosts WHERE tenant_id = %s", (principal.tenant_id,)).fetchone()["n"] >= MOST:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Your organization can approve {MOST} servers.")
        made = conn.execute("INSERT INTO approved_hosts (tenant_id, host, port, approved_by) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                            (principal.tenant_id, host, body.port, principal.user_id)).fetchone()
        if made:
            audit(conn, principal.tenant_id, principal.user_id, "connection_host.approve", "connection_host", made["id"], {"host": host, "port": body.port})
        return ApprovedHost(**conn.execute(HOSTS + " AND a.host = %s AND a.port = %s", (principal.tenant_id, host, body.port)).fetchone())


@router.delete("/connection-hosts/{host_id}", status_code=204)
def remove_host(host_id: UUID, principal: Current) -> None:
    """Connections to this server stop working until it is approved again."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        row = one(conn.execute("DELETE FROM approved_hosts WHERE id = %s AND tenant_id = %s RETURNING host, port", (host_id, principal.tenant_id)).fetchone(), "server")
        audit(conn, principal.tenant_id, principal.user_id, "connection_host.remove", "connection_host", host_id, row)


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionCreate, principal: Current) -> ConnectionView:
    """Stored encrypted, then checked by the connector service."""
    require(principal, *CONFIGURE)
    _enabled()
    _check_login(body.kind, body.username, body.password.get_secret_value())
    with tx() as conn:
        host = _approved(conn, principal.tenant_id, body.host, body.port)
        row: Row = {"id": uuid.uuid4(), "tenant_id": principal.tenant_id, "host": host, **body.model_dump(include={"kind", "port", "username", "tls"})}
        secret, key_id = seal(body.password.get_secret_value(), row)
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))
        if conn.execute("SELECT count(*) AS n FROM connections WHERE tenant_id = %s", (principal.tenant_id,)).fetchone()["n"] >= MOST:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Your organization can have {MOST} connections.")
        made = conn.execute(
            "INSERT INTO connections (id, tenant_id, name, kind, host, port, database_name, username, region, tls, ca_pem, secret, key_id, created_by)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, name) DO NOTHING RETURNING id",
            (row["id"], principal.tenant_id, body.name.strip() or "Untitled", body.kind, row["host"], body.port, body.database, body.username, body.region, body.tls,
             body.ca_pem, secret, key_id, principal.user_id)).fetchone()
        if made is None:
            raise LunaError(ErrorCode.CONFLICT, "A connection with this name already exists.")
        _start_check(conn, principal.tenant_id, made["id"])
        audit(conn, principal.tenant_id, principal.user_id, "connection.create", "connection", made["id"], {"kind": body.kind, "tls": body.tls})
        return _view(conn, principal, made["id"])


@router.get("/connections/{connection_id}")
def get_connection(connection_id: UUID, principal: Current) -> ConnectionView:
    require(principal, *EDIT)
    with tx() as conn:
        return _view(conn, principal, connection_id)


@router.get("/connections/{connection_id}/tables")
def list_tables(connection_id: UUID, principal: Current) -> list[CatalogTable]:
    """What the last check found. Check the connection again to refresh it."""
    require(principal, *EDIT)
    with tx() as conn:
        row = one(conn.execute("SELECT catalog FROM connections WHERE id = %s AND tenant_id = %s", (connection_id, principal.tenant_id)).fetchone(), "connection")
    return [CatalogTable(**t) for t in row["catalog"] or []]


@router.put("/connections/{connection_id}")
def edit_connection(connection_id: UUID, body: ConnectionEdit, principal: Current) -> ConnectionView:
    """A stored password is never sent anywhere new: changing where it goes, or how, needs it entered again."""
    require(principal, *CONFIGURE)
    _enabled()
    with tx() as conn:
        row = one(conn.execute("SELECT * FROM connections WHERE id = %s AND tenant_id = %s FOR UPDATE", (connection_id, principal.tenant_id)).fetchone(), "connection")
        if row["revision"] != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "Someone else changed this connection first. Reload to see their version.")
        _check_login(row["kind"], body.username, None if body.password is None else body.password.get_secret_value())
        wanted = {"host": _approved(conn, principal.tenant_id, body.host, body.port), "port": body.port, "username": body.username, "tls": body.tls,
                  "ca_pem": body.ca_pem if "ca_pem" in body.model_fields_set else row["ca_pem"]}
        if body.password is not None:
            secret, key_id = seal(body.password.get_secret_value(), row | wanted)
        elif any(row[k] != v for k, v in wanted.items()):
            raise _invalid("password", "Enter the password again when you change the address, user or encryption.")
        else:
            secret, key_id = row["secret"], row["key_id"]
        if conn.execute("SELECT 1 FROM connections WHERE tenant_id = %s AND name = %s AND id <> %s", (principal.tenant_id, body.name.strip(), connection_id)).fetchone():
            raise LunaError(ErrorCode.CONFLICT, "A connection with this name already exists.")
        conn.execute(
            "UPDATE connections SET name = %s, host = %s, port = %s, database_name = %s, username = %s, region = %s, tls = %s, ca_pem = %s, secret = %s, key_id = %s,"
            " catalog = NULL, revision = revision + 1, updated_at = now() WHERE id = %s",
            (body.name.strip() or "Untitled", wanted["host"], body.port, body.database, body.username, body.region, body.tls, wanted["ca_pem"], secret, key_id, connection_id))
        _start_check(conn, principal.tenant_id, connection_id)
        audit(conn, principal.tenant_id, principal.user_id, "connection.edit", "connection", connection_id, {"tls": body.tls, "password_changed": body.password is not None})
        return _view(conn, principal, connection_id)


@router.delete("/connections/{connection_id}", status_code=204)
def delete_connection(connection_id: UUID, principal: Current) -> None:
    """Removes the password and the import settings. Files already imported stay; triggers that used it pause."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM connections WHERE id = %s AND tenant_id = %s FOR UPDATE", (connection_id, principal.tenant_id)).fetchone(), "connection")
        sources = conn.execute("SELECT id FROM import_sources WHERE connection_id = %s AND tenant_id = %s", (connection_id, principal.tenant_id)).fetchall()
        detach(conn, principal.tenant_id, [r["id"] for r in sources])
        conn.execute("DELETE FROM connections WHERE id = %s AND tenant_id = %s", (connection_id, principal.tenant_id))
        audit(conn, principal.tenant_id, principal.user_id, "connection.delete", "connection", connection_id)


@router.post("/connections/{connection_id}/check", status_code=202)
def check_connection(connection_id: UUID, principal: Current) -> ConnectionView:
    """Sign in and list the tables. The result appears on the connection."""
    require(principal, *CONFIGURE)
    _enabled()
    with tx() as conn:
        row = one(conn.execute("SELECT check_status FROM connections WHERE id = %s AND tenant_id = %s FOR UPDATE", (connection_id, principal.tenant_id)).fetchone(), "connection")
        if row["check_status"] != "running":
            _start_check(conn, principal.tenant_id, connection_id)
            audit(conn, principal.tenant_id, principal.user_id, "connection.check", "connection", connection_id)
        return _view(conn, principal, connection_id)


# --- imports ----------------------------------------------------------------------------------

SOURCES = """SELECT s.*, c.name AS connection_name, c.kind,
                    (SELECT to_jsonb(i) FROM imports i WHERE i.source_id = s.id ORDER BY i.seq DESC LIMIT 1) AS last_import
               FROM import_sources s JOIN connections c ON c.tenant_id = s.tenant_id AND c.id = s.connection_id WHERE s.tenant_id = %s"""


def _source(conn: Any, principal: Principal, source_id: UUID) -> SourceView:
    return SourceView(**one(conn.execute(SOURCES + " AND s.id = %s", (principal.tenant_id, source_id)).fetchone(), "import"))


def _check_choice(connection: Row, body: SourceCreate) -> None:
    """Only what the server itself listed can be chosen. The connector checks again before it reads."""
    if (body.web is not None) != (connection["kind"] == "web"):
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Paging and the place of the records are only for web addresses.")
    if connection["kind"] in ("s3", "web"):
        if body.columns or body.cursor_column or body.schema_name or body.start_after:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "Tables and columns do not apply to a bucket or a web address.")
        return
    table = next((t for t in connection["catalog"] or [] if (t["schema"], t["table"]) == (body.schema_name, body.table_name)), None)
    if table is None:
        raise _invalid("table_name", "This table is not on the connection's list. Check the connection again, then choose a table.")
    columns = {c["name"]: c for c in table["columns"]}
    if any(n not in columns or not columns[n]["readable"] for n in body.columns):
        raise _invalid("columns", "Choose columns from this table that hold text, numbers or dates.")
    if body.cursor_column and not (body.cursor_column in columns and columns[body.cursor_column]["marks_new_rows"]):
        raise _invalid("cursor_column", "Choose a column that holds whole numbers, dates or times.")
    if body.start_after and not body.cursor_column:
        raise _invalid("start_after", "Choose the column that marks new rows first.")


@router.get("/projects/{project_id}/sources")
def list_sources(project_id: UUID, principal: Current) -> list[SourceView]:
    require(principal, *EDIT)
    with tx() as conn:
        return [SourceView(**r) for r in conn.execute(SOURCES + " AND s.project_id = %s ORDER BY s.created_at DESC LIMIT %s", (principal.tenant_id, project_id, MOST)).fetchall()]


@router.post("/projects/{project_id}/sources", status_code=201)
def create_source(project_id: UUID, body: SourceCreate, principal: Current) -> SourceView:
    """Choose what to import, and start the first import."""
    require(principal, *EDIT)
    _enabled()
    name = re.sub(r"[\x00-\x1f\x7f]", "", body.name).strip()
    if not name:
        raise _invalid("name", "Give the dataset a name.")
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, principal.tenant_id)).fetchone(), "project")
        connection = one(conn.execute("SELECT * FROM connections WHERE id = %s AND tenant_id = %s FOR SHARE", (body.connection_id, principal.tenant_id)).fetchone(), "connection")
        _check_choice(connection, body)
        if conn.execute("SELECT count(*) AS n FROM import_sources WHERE project_id = %s", (project_id,)).fetchone()["n"] >= MOST:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"A project can have {MOST} imports.")
        made = conn.execute(
            "INSERT INTO import_sources (tenant_id, project_id, connection_id, name, schema_name, table_name, columns, options, cursor_column, cursor_value, created_by)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, project_id, name) DO NOTHING RETURNING id",
            (principal.tenant_id, project_id, body.connection_id, name, body.schema_name, body.table_name, list(dict.fromkeys(body.columns)),
             Jsonb(body.web.model_dump() if body.web else {}), body.cursor_column,
             body.start_after, principal.user_id)).fetchone()
        if made is None:
            raise LunaError(ErrorCode.CONFLICT, "This project already has an import with this name.")
        audit(conn, principal.tenant_id, principal.user_id, "import_source.create", "import_source", made["id"], {"connection_id": str(body.connection_id)})
        request_import(conn, principal.tenant_id, made["id"], principal.user_id)
        return _source(conn, principal, made["id"])


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: UUID, principal: Current) -> None:
    """Stops importing. Files already imported stay."""
    require(principal, *EDIT)
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM import_sources WHERE id = %s AND tenant_id = %s FOR UPDATE", (source_id, principal.tenant_id)).fetchone(), "import")
        detach(conn, principal.tenant_id, [source_id])
        conn.execute("DELETE FROM import_sources WHERE id = %s AND tenant_id = %s", (source_id, principal.tenant_id))
        audit(conn, principal.tenant_id, principal.user_id, "import_source.delete", "import_source", source_id)


@router.post("/sources/{source_id}/imports", status_code=202)
def import_now(source_id: UUID, principal: Current) -> SourceView:
    """Joins the import already under way, if there is one."""
    require(principal, *EDIT)
    _enabled()
    with tx() as conn:
        _source(conn, principal, source_id)
        request_import(conn, principal.tenant_id, source_id, principal.user_id)
        return _source(conn, principal, source_id)


@router.get("/sources/{source_id}/imports")
def list_imports(source_id: UUID, principal: Current, before: Annotated[int | None, Query(ge=1)] = None, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[ImportView]:
    require(principal, *EDIT)
    with tx() as conn:
        _source(conn, principal, source_id)
        return [ImportView(**r) for r in conn.execute(
            "SELECT * FROM imports WHERE source_id = %s AND tenant_id = %s AND (%s::bigint IS NULL OR seq < %s) ORDER BY seq DESC LIMIT %s",
            (source_id, principal.tenant_id, before, before, limit)).fetchall()]
