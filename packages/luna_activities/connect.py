"""The connector's two jobs: check a connection, and import a table or file as a dataset version.

Credentials are opened here, used and dropped. Results and reasons go to PostgreSQL; Temporal only
sees a status word or an error code.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_connect.bucket import Bucket
from luna_connect.databases import DATABASES, Login, Pull
from luna_connect.documents import MongoDB
from luna_connect.egress import resolve
from luna_connect.table import Bounds
from luna_connect.web import Address, Web
from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, audit, enqueue, tx
from luna_platform.runs import usage
from luna_platform.sealing import unseal
from luna_platform.storage import storage
from luna_workflows.messages import CheckRef, ImportRef

from .boundary import recorded, safe_activity

READERS: dict[str, Any] = {**DATABASES, "mongodb": MongoDB, "s3": Bucket, "web": Web}
CHECK_ATTEMPTS, IMPORT_ATTEMPTS = 2, 3
IMPORT_SECONDS = 900


def connect(row: Row) -> Any:
    """Every use of a stored credential passes here: the approval and the address are checked before the password is opened."""
    with tx() as conn:
        approved = conn.execute("SELECT 1 FROM approved_hosts WHERE tenant_id = %s AND host = %s AND port = %s", (row["tenant_id"], row["host"], row["port"])).fetchone()
    if approved is None:
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, "This server is not approved. An admin can approve it under Integrations.")
    target = resolve(row["host"], row["port"])
    login = Login(row["username"], unseal(row), row["database_name"], row["tls"], row["ca_pem"], row["region"])
    return READERS[row["kind"]](target, login)


@activity.defn
@safe_activity
async def check_connection(ref: CheckRef) -> str:
    def work() -> tuple[str, str | None]:
        with tx() as conn:
            row = conn.execute("SELECT * FROM connections WHERE id = %s AND tenant_id = %s AND check_id = %s AND check_status = 'running'",
                               (ref.connection_id, ref.tenant_id, ref.check_id)).fetchone()
        if row is None:  # deleted, or a newer check took over
            return "ended", None
        catalog, error = None, None
        try:
            with connect(row) as source:
                catalog = source.catalog()
        except LunaError as exc:
            if exc.retryable and activity.info().attempt < CHECK_ATTEMPTS:
                raise
            error = exc
        with tx() as conn:
            changed = conn.execute(
                "UPDATE connections SET check_status = %s, check_code = %s, check_message = %s, checked_at = now(), catalog = coalesce(%s, catalog)"
                " WHERE id = %s AND check_id = %s AND check_status = 'running'",
                ("failed" if error else "ok", error and str(error.code), error and error.message, Jsonb(catalog) if catalog is not None else None,
                 ref.connection_id, ref.check_id)).rowcount
            if changed:
                audit(conn, ref.tenant_id, None, "connection.checked", "connection", ref.connection_id, {"error_code": error and str(error.code)})
        return ("failed", str(error.code)) if error else ("ok", None)

    async with recorded("check_connection", ref.tenant_id, ref.check_id) as record:
        status, record.error_code = await asyncio.to_thread(work)
    return status


def _reserve(ref: ImportRef) -> Row | None:
    """Mark the import as running and hold storage for the largest file it may write."""
    with tx() as conn:
        row = conn.execute(
            """SELECT i.status AS import_status, i.requested_by, s.*, s.id AS source_id, s.name AS dataset_name, to_jsonb(c) - 'secret' AS connection, c.secret
                 FROM imports i JOIN import_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id
                 JOIN connections c ON c.tenant_id = s.tenant_id AND c.id = s.connection_id WHERE i.id = %s AND i.tenant_id = %s FOR UPDATE OF i""",
            (ref.import_id, ref.tenant_id)).fetchone()
        if row is None or row["import_status"] not in ("queued", "running"):
            return None
        conn.execute("UPDATE imports SET status = 'running' WHERE id = %s", (ref.import_id,))
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (ref.tenant_id,))
        conn.execute("DELETE FROM uploads WHERE id = %s AND status <> 'completed'", (ref.import_id,))  # an earlier attempt's
        totals = usage(conn, ref.tenant_id)
        free = totals["quota_bytes"] - totals["used_bytes"]
        if free <= 0:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Your organization has used all its storage. Delete a dataset or ask an admin.")
        room = int(min(free, Limits().max_upload_bytes))
        key = f"t/{ref.tenant_id}/quarantine/{ref.import_id}/{uuid.uuid4()}"
        conn.execute(
            "INSERT INTO uploads (id, tenant_id, project_id, dataset_name, file_format, declared_bytes, storage_key, created_by, expires_at)"
            " VALUES (%s, %s, %s, %s, 'parquet', %s, %s, %s, now() + interval '1 hour')",
            (ref.import_id, ref.tenant_id, row["project_id"], row["dataset_name"], room, key, row["requested_by"]))
    return row | {"connection": row["connection"] | {"secret": row["secret"]}, "room": room, "storage_key": key}


def _read(job: Row, path: Path, stop: threading.Event) -> Row | None:
    """Fill `path`, or return None when the source holds nothing new."""
    limits = Limits()
    bounds = Bounds(limits.model_copy(update={"max_upload_bytes": job["room"]}), IMPORT_SECONDS, stop)
    with connect(job["connection"]) as source:
        if isinstance(source, Bucket):
            found = source.newest(job["table_name"])
            if found is None:
                raise LunaError(ErrorCode.SOURCE_NOT_FOUND, "There is no data file under this prefix.")
            if found.marker == job["marker"]:
                return None
            source.fetch(found, path, bounds)
            return {"file_format": found.file_format, "marker": found.marker, "position": None, "rows": None, "table": found.key}
        if isinstance(source, Web):
            got = source.fetch(Address(job["table_name"], **job["options"]), path, bounds)
            if got.rows == 0:
                raise LunaError(ErrorCode.EMPTY_FILE, "The answer holds no records.")
            return None if got.fingerprint == job["marker"] else {
                "file_format": got.file_format, "marker": got.fingerprint, "position": None, "rows": got.rows, "table": job["table_name"]}
        pulled = source.pull(Pull(job["schema_name"], job["table_name"], job["columns"], job["cursor_column"], job["cursor_value"]), path, bounds)
        if pulled is None:
            return None
        written, position = pulled
        if written.rows == 0:
            raise LunaError(ErrorCode.EMPTY_FILE, "This table has no rows.")
        if position is None and written.fingerprint == job["marker"]:
            return None
        return {"file_format": FileFormat.PARQUET, "marker": written.fingerprint, "position": position, "rows": written.rows,
                "table": f"{job['schema_name']}.{job['table_name']}"}


def _accept(ref: ImportRef, job: Row, got: Row, size: int, digest: str, read_at: datetime) -> None:
    """The version, its origin and the source's new position are committed together, then checked like any upload."""
    with tx() as conn:
        if not conn.execute("SELECT 1 FROM imports WHERE id = %s AND status = 'running' FOR UPDATE", (ref.import_id,)).fetchone():
            raise LunaError(ErrorCode.CONFLICT, "This import has already ended.")  # its connection was deleted meanwhile
        dataset = conn.execute(
            "INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s)"
            " ON CONFLICT (tenant_id, project_id, name) DO UPDATE SET name = excluded.name RETURNING id", (ref.tenant_id, job["project_id"], job["dataset_name"])).fetchone()
        origin = {"connection": job["connection"]["name"], "table": got["table"], "imported_at": read_at.isoformat(timespec="seconds"), "rows": got["rows"],
                  "new_rows_only": job["cursor_column"] is not None}
        version = conn.execute(
            """INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, created_by, origin)
               SELECT %s, %s, %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s, %s, %s FROM dataset_versions WHERE dataset_id = %s RETURNING id""",
            (ref.tenant_id, dataset["id"], ref.import_id, got["file_format"], size, digest, job["storage_key"], job["requested_by"], Jsonb(origin), dataset["id"])).fetchone()
        conn.execute("UPDATE uploads SET status = 'completed', file_format = %s, declared_bytes = %s, received_bytes = %s, received_sha256 = %s WHERE id = %s",
                     (got["file_format"], size, size, digest, ref.import_id))
        conn.execute("UPDATE import_sources SET marker = %s, cursor_value = coalesce(%s, cursor_value) WHERE id = %s", (got["marker"], got["position"], job["source_id"]))
        conn.execute("UPDATE imports SET status = 'imported', dataset_version_id = %s, row_count = %s, finished_at = now() WHERE id = %s",
                     (version["id"], got["rows"], ref.import_id))
        enqueue(conn, ref.tenant_id, "start_intake", str(version["id"]))
        audit(conn, ref.tenant_id, job["requested_by"], "import.finished", "dataset_version", version["id"], {"bytes": size, "sha256": digest})


def _close(ref: ImportRef, status: str, error: LunaError | None = None) -> None:
    with tx() as conn:
        conn.execute("UPDATE imports SET status = %s, error_code = %s, error_message = %s, finished_at = now() WHERE id = %s AND status IN ('queued','running')",
                     (status, error and str(error.code), error and error.message, ref.import_id))
        conn.execute("DELETE FROM uploads WHERE id = %s AND tenant_id = %s AND status = 'reserved'", (ref.import_id, ref.tenant_id))
        if error:
            audit(conn, ref.tenant_id, None, "import.failed", "import", ref.import_id, {"error_code": str(error.code)})


def run_import(ref: ImportRef, stop: threading.Event) -> str:
    job = _reserve(ref)
    if job is None:
        return "ended"
    read_at = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="luna-", ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "raw"
        got = _read(job, path, stop)
        if got is None:
            _close(ref, "unchanged")
            return "unchanged"
        size, digest = storage().put_file(job["storage_key"], path)
    try:
        _accept(ref, job, got, size, digest, read_at)
    except LunaError:
        with contextlib.suppress(LunaError):
            storage().delete(job["storage_key"])
        raise
    return "imported"


@activity.defn
@safe_activity
async def import_source(ref: ImportRef) -> str:
    stop = threading.Event()

    def work() -> tuple[str, str | None]:
        try:
            return run_import(ref, stop), None
        except LunaError as exc:
            if exc.retryable and activity.info().attempt < IMPORT_ATTEMPTS:
                raise
            _close(ref, "failed", exc)
            return "failed", str(exc.code)

    try:
        async with recorded("import_source", ref.tenant_id, ref.import_id) as record:
            status, record.error_code = await asyncio.to_thread(work)
        return status
    finally:
        stop.set()  # a cancelled activity leaves its thread behind, which then stops at the next batch
