"""Run one suggest, preview or build job and record its outcome."""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import Row, enqueue, tx
from luna_platform.runs import usage
from luna_platform.storage import storage
from luna_workflows.messages import JoinRef

from .boundary import safe_activity
from .supervisor import run_job

GONE = "One of these files was deleted, so they could not be combined."
SECONDS, MEMORY_MB = 300, 768


def _load(ref: JoinRef) -> tuple[Row | None, list[Row]]:
    with tx() as conn:
        job = conn.execute("SELECT * FROM join_jobs WHERE id = %s AND tenant_id = %s", (ref.job_id, ref.tenant_id)).fetchone()
        rows = {r["id"]: r for r in conn.execute(
            "SELECT v.*, d.name FROM dataset_versions v JOIN datasets d ON d.id = v.dataset_id WHERE v.id = ANY(%s) AND v.tenant_id = %s AND v.status = 'ready'",
            (job["source_ids"] if job else [], ref.tenant_id)).fetchall()}
    return job, [rows[i] for i in (job["source_ids"] if job else []) if i in rows]


@activity.defn
@safe_activity
async def run_join(ref: JoinRef) -> str:
    job, sources = await asyncio.to_thread(_load, ref)
    if job is None or job["status"] != "queued":
        return job["status"] if job else "removed"
    if len(sources) != len(job["source_ids"]):
        await asyncio.to_thread(_fail, ref, ErrorCode.CONFLICT, GONE)
        return "failed"
    with tempfile.TemporaryDirectory(prefix="luna-") as folder:
        work = Path(folder)
        files = []
        for index, source in enumerate(sources):
            await asyncio.to_thread(storage().get_file, source["storage_key"], work / f"raw{index}", source["sha256"])
            files.append({"id": str(source["id"]), "name": f"raw{index}", "label": source["name"], "file_format": source["file_format"]})
        spec = {"files": files, "recipe": job["recipe"], "sample": job["want_sample"], "limits": Limits().model_dump()}
        try:
            result, _ = await run_job(f"join_{job['kind']}", work, spec, timeout_seconds=SECONDS, memory_mb=MEMORY_MB, on_progress=_ignore)
            return await asyncio.to_thread(_store, job, result, work / "out")
        except LunaError as exc:
            if exc.retryable:
                raise
            await asyncio.to_thread(_fail, ref, exc.code, exc.message)
            return "failed"


async def _ignore(_fraction: float, _code: str) -> None:
    return None


def _store(job: Row, result: dict[str, Any], out: Path) -> str:
    """Save the file first, then accept it in one transaction. A file that is not accepted is removed again."""
    tenant, upload_id = job["tenant_id"], uuid.uuid4()
    key, path = None, out / ("combined.parquet" if job["kind"] == "build" else "sample.json")
    size, digest = 0, ""
    if path.exists():
        key = f"t/{tenant}/quarantine/{upload_id}/{uuid.uuid4()}" if job["kind"] == "build" else f"t/{tenant}/joins/{job['id']}/{uuid.uuid4()}"
        size, digest = storage().put_file(key, path)
    try:
        accepted = _accept(job, result, upload_id, key, size, digest)
    except LunaError:
        if key:
            storage().delete(key)
        raise
    if not accepted and key:
        storage().delete(key)
    return "done"


def _accept(job: Row, result: dict[str, Any], upload_id: uuid.UUID, key: str | None, size: int, digest: str) -> bool:
    tenant, build = job["tenant_id"], job["kind"] == "build"
    with tx() as conn:
        if build:
            conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (tenant,))  # serialize quota checks
        # A deletion takes these rows exclusively, so it either sees what is recorded here or is seen here.
        ready = conn.execute("SELECT status FROM dataset_versions WHERE id = ANY(%s) AND tenant_id = %s ORDER BY id FOR SHARE", (job["source_ids"], tenant)).fetchall()
        current = conn.execute("SELECT status FROM join_jobs WHERE id = %s FOR UPDATE", (job["id"],)).fetchone()
        if current is None or current["status"] != "queued":
            return False  # an earlier attempt already recorded this job
        if any(r["status"] != "ready" for r in ready) or len(ready) != len(job["source_ids"]):
            raise LunaError(ErrorCode.CONFLICT, GONE)
        version = _new_version(conn, job, upload_id, str(key), size, digest) if build else None
        if job["kind"] == "suggest":
            result = result | {"skipped": job["skipped"] | result["skipped"]}
        conn.execute("UPDATE join_jobs SET status = 'done', result = %s, sample_key = %s, output_version_id = %s, finished_at = now() WHERE id = %s",
                     (Jsonb(result), None if build else key, version, job["id"]))
    return True


def _new_version(conn: Any, job: Row, upload_id: uuid.UUID, key: str, size: int, digest: str) -> uuid.UUID:
    """The combined file becomes an ordinary dataset version and goes through the same scan and inspection as an upload."""
    tenant = job["tenant_id"]
    totals = usage(conn, str(tenant))
    if totals["used_bytes"] + size > totals["quota_bytes"]:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "The combined file would exceed your storage quota. Delete a dataset or ask an admin.")
    if job["target_dataset_id"]:
        dataset = conn.execute("SELECT id, name FROM datasets WHERE id = %s AND tenant_id = %s FOR UPDATE", (job["target_dataset_id"], tenant)).fetchone()
        alive = conn.execute("SELECT 1 FROM dataset_versions WHERE dataset_id = %s AND deleted_at IS NULL LIMIT 1", (dataset["id"],)).fetchone()
        if alive is None:
            raise LunaError(ErrorCode.CONFLICT, "The combined file was deleted in the meantime.")
    else:
        dataset = conn.execute("INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s) ON CONFLICT (tenant_id, project_id, name) DO NOTHING RETURNING id, name",
                               (tenant, job["project_id"], job["dataset_name"])).fetchone()
        if dataset is None:
            raise LunaError(ErrorCode.CONFLICT, "This project already has a file with this name. Choose another name.")
    conn.execute(
        """INSERT INTO uploads (id, tenant_id, project_id, dataset_name, file_format, declared_bytes, received_bytes, received_sha256, storage_key, status, created_by, expires_at)
           VALUES (%s, %s, %s, %s, 'parquet', %s, %s, %s, %s, 'completed', %s, now())""",
        (upload_id, tenant, job["project_id"], dataset["name"], size, size, digest, key, job["created_by"]))
    version = conn.execute(
        """INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, created_by)
           SELECT %s, %s, %s, coalesce(max(number), 0) + 1, 'parquet', %s, %s, %s, %s FROM dataset_versions WHERE dataset_id = %s RETURNING id""",
        (tenant, dataset["id"], upload_id, size, digest, key, job["created_by"], dataset["id"])).fetchone()["id"]
    for position, source in enumerate(job["source_ids"]):
        conn.execute("INSERT INTO dataset_sources (tenant_id, dataset_version_id, position, source_version_id) VALUES (%s, %s, %s, %s)", (tenant, version, position, source))
    enqueue(conn, tenant, "start_intake", str(version))
    return version


def _fail(ref: JoinRef, code: ErrorCode, message: str) -> None:
    with tx() as conn:
        conn.execute("UPDATE join_jobs SET status = 'failed', error_code = %s, error_message = %s, finished_at = now() WHERE id = %s AND tenant_id = %s AND status = 'queued'",
                     (code, message, ref.job_id, ref.tenant_id))


@activity.defn
@safe_activity
async def fail_join(ref: JoinRef, code: str) -> None:
    known = ErrorCode(code) if code in list(ErrorCode) else ErrorCode.INTERNAL
    message = "Checking these files took too long." if known is ErrorCode.JOB_TIMEOUT else "These files could not be combined because of a problem on the server. Try again."
    await asyncio.to_thread(_fail, ref, known, message)
