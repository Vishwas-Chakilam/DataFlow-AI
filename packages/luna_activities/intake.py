"""Scan and inspect an uploaded file before anything else may use it."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import audit, tx
from luna_platform.scanner import scan
from luna_platform.settings import settings
from luna_platform.storage import storage
from luna_platform.studio import request_ideas
from luna_platform.triggers import fire_arrivals
from luna_workflows.messages import DatasetRef

from .boundary import recorded, safe_activity
from .supervisor import run_job

MESSAGES = {
    ErrorCode.SCANNER_UNAVAILABLE: "The malware scanner could not check this file, so it was not accepted. Try again later.",
    ErrorCode.MALWARE_DETECTED: "The malware scanner flagged this file, so it was not accepted.",
}


def _load(ref: DatasetRef) -> dict:
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM dataset_versions WHERE id = %s AND tenant_id = %s", (ref.dataset_version_id, ref.tenant_id)
        ).fetchone()
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This upload no longer exists.")
    return row


@activity.defn
@safe_activity
async def inspect_upload(ref: DatasetRef) -> str:
    row = await asyncio.to_thread(_load, ref)
    if row["status"] != "inspecting":
        return row["status"]
    async with recorded("check_file", ref.tenant_id, ref.dataset_version_id):
        return await _inspect(ref, row)


async def _inspect(ref: DatasetRef, row: dict) -> str:
    with tempfile.TemporaryDirectory(prefix="luna-") as folder:
        work = Path(folder)
        await asyncio.to_thread(storage().get_file, row["storage_key"], work / "raw", row["sha256"])
        address = settings().scanner_address
        if address:
            await asyncio.to_thread(scan, work / "raw", address)
        try:
            preview, _ = await run_job(
                "intake", work,
                {"inputs": {"raw": ["raw"]}, "file_format": row["file_format"], "limits": Limits().model_dump()},
                timeout_seconds=180, memory_mb=768, on_progress=_ignore,
            )
        except LunaError as exc:
            if exc.retryable:
                raise
            await asyncio.to_thread(_finish, ref, "rejected", "clean" if address else "not_scanned", None, exc.code, exc.message)
            return "rejected"
    await asyncio.to_thread(_finish, ref, "ready", "clean" if address else "not_scanned", preview, None, None)
    return "ready"


async def _ignore(_fraction: float, _code: str) -> None:
    return None


def _finish(ref: DatasetRef, status: str, verdict: str | None, preview: dict | None, code: str | None, message: str | None) -> None:
    with tx() as conn:
        changed = conn.execute(
            "UPDATE dataset_versions SET status = %s, scan_verdict = %s, inspection = %s, error_code = %s, error_message = %s"
            " WHERE id = %s AND tenant_id = %s AND status = 'inspecting'",
            (status, verdict, Jsonb(preview) if preview else None, code, message, ref.dataset_version_id, ref.tenant_id),
        ).rowcount
        if changed:
            if status == "ready":
                request_ideas(conn, ref.tenant_id, ref.dataset_version_id)
            audit(conn, ref.tenant_id, None, f"dataset.{status}", "dataset_version", ref.dataset_version_id,
                  {"scan": verdict, "error_code": code})
        if changed and status == "ready":
            fire_arrivals(conn, ref.tenant_id, ref.dataset_version_id)


@activity.defn
@safe_activity
async def reject_upload(ref: DatasetRef, code: str) -> None:
    known = ErrorCode(code) if code in list(ErrorCode) else ErrorCode.INTERNAL
    verdict = "infected" if known is ErrorCode.MALWARE_DETECTED else None
    message = MESSAGES.get(known, "This file could not be inspected, so it was not accepted.")
    await asyncio.to_thread(_finish, ref, "rejected", verdict, None, known, message)
