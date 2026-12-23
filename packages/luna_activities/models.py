"""Work out which models a dataset supports, in the same kind of sandboxed job that runs use."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_domain.contracts import Budget, DataContract, Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.views import ModelIdeas
from luna_platform.db import tx
from luna_platform.storage import storage
from luna_workflows.messages import DatasetRef

from .boundary import safe_activity
from .records import current_policy
from .supervisor import run_job

SECONDS, MEMORY_MB = 300, 768
MESSAGES = {
    ErrorCode.RESOURCE_EXHAUSTED: "This dataset is too large to look for possible models. A run can still analyze it.",
    ErrorCode.JOB_TIMEOUT: "Looking for possible models took too long. Try again.",
    ErrorCode.POLICY_DENIED: "Your organization's policy does not allow data analysis.",
}


async def _ignore(_fraction: float, _code: str) -> None:
    return None


@activity.defn
@safe_activity
async def find_model_ideas(ref: DatasetRef) -> str:
    def load() -> dict | None:
        with tx() as conn:
            return conn.execute(
                "SELECT v.storage_key, v.sha256, v.file_format FROM model_ideas i JOIN dataset_versions v ON v.tenant_id = i.tenant_id AND v.id = i.dataset_version_id"
                " WHERE i.dataset_version_id = %s AND i.tenant_id = %s AND i.status = 'working' AND v.status = 'ready'", (ref.dataset_version_id, ref.tenant_id)).fetchone()

    source = await asyncio.to_thread(load)
    if source is None:
        return "nothing_to_do"
    policy = await asyncio.to_thread(current_policy, ref.tenant_id)
    if not policy.allow_profiling:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow data analysis.")
    with tempfile.TemporaryDirectory(prefix="luna-") as folder:
        work = Path(folder)
        await asyncio.to_thread(storage().get_file, source["storage_key"], work / "raw", source["sha256"])
        found, _ = await run_job("ideas", work, {
            "node_id": "ideas", "inputs": {"raw": ["raw"]}, "params": {}, "data_contract": DataContract().model_dump(mode="json"), "prediction_contract": None,
            "policy": policy.model_dump(mode="json"), "budget": Budget().model_dump(mode="json"), "limits": Limits().model_dump(mode="json"),
            "file_format": source["file_format"], "context": {},
        }, timeout_seconds=SECONDS, memory_mb=MEMORY_MB, on_progress=_ignore)
    ideas = ModelIdeas.model_validate(found)

    def save() -> None:
        with tx() as conn:  # a dataset deleted in the meantime keeps nothing
            conn.execute(
                "UPDATE model_ideas i SET status = 'done', result = %s, finished_at = now() FROM dataset_versions v"
                " WHERE i.dataset_version_id = %s AND i.tenant_id = %s AND i.status = 'working' AND v.id = i.dataset_version_id AND v.status = 'ready'",
                (Jsonb(ideas.model_dump(mode="json")), ref.dataset_version_id, ref.tenant_id))

    await asyncio.to_thread(save)
    return "done"


@activity.defn
@safe_activity
async def fail_model_ideas(ref: DatasetRef, code: str) -> None:
    message = MESSAGES.get(ErrorCode(code)) if code in list(ErrorCode) else None

    def work() -> None:
        with tx() as conn:
            conn.execute("UPDATE model_ideas SET status = 'failed', error_message = %s, finished_at = now()"
                         " WHERE dataset_version_id = %s AND tenant_id = %s AND status = 'working'",
                         (message or "The possible models could not be worked out. Try again.", ref.dataset_version_id, ref.tenant_id))

    await asyncio.to_thread(work)
