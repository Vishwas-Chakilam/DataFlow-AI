"""Answer one question about a finished run, in the same kind of bounded process as a stage."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_domain.contracts import Limits, Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY
from luna_platform.db import Row, tx
from luna_platform.storage import storage
from luna_workflows.messages import ExplorationRef

from .boundary import safe_activity
from .records import LoadedRun, assert_permitted, load_run, previous_about
from .supervisor import run_job

SECONDS = 60
MESSAGES = {
    ErrorCode.JOB_TIMEOUT: "This took too long to work out. Choose fewer dates or a filter.",
    ErrorCode.RESOURCE_EXHAUSTED: "This needs more memory than one question may use. Choose fewer dates or a filter.",
}
UNKNOWN = "This could not be worked out. Try again."


def cleaned_table(conn: Any, run: LoadedRun) -> Row:
    """The table the run's findings were made from, or the last cleaned one if it had no such stage."""
    order = {"missing": 0, "deduplicate": 1, "standardize": 2}
    explore = {n.id for n in run.graph.nodes if n.kind == "explore"}
    fed = {e.source for e in run.graph.edges if e.target in explore}
    rows = conn.execute(
        "SELECT a.storage_key, a.sha256, a.node_id, n.kind AS stage FROM artifacts a JOIN node_states n ON n.run_id = a.run_id AND n.node_id = a.node_id"
        " WHERE a.run_id = %s AND a.tenant_id = %s AND a.port = 'table' AND a.deleted_at IS NULL AND n.state = 'completed'", (run.row["id"], run.row["tenant_id"])).fetchall()
    rows = [r for r in rows if r["stage"] in order]
    if not rows:
        raise LunaError(ErrorCode.NOT_FOUND, "This run has no cleaned data to explore.")
    return min(rows, key=lambda r: (r["node_id"] not in fed, order[r["stage"]], r["node_id"]))


def _begin(ref: ExplorationRef) -> tuple[Row, LoadedRun, Row, dict[str, Any], dict[str, Any]] | None:
    with tx() as conn:
        row = conn.execute("UPDATE explorations SET status = 'running' WHERE id = %s AND tenant_id = %s AND status IN ('queued','running') RETURNING *",
                           (ref.exploration_id, ref.tenant_id)).fetchone()
        if row is None:
            return None  # answered already, or its data was deleted
        run = load_run(conn, ref.tenant_id, str(row["run_id"]))
        assert_permitted(conn, run, "explore")
        current = Policy.model_validate(conn.execute("SELECT policy FROM tenants WHERE id = %s", (ref.tenant_id,)).fetchone()["policy"])
        policy = run.policy.model_copy(update={"min_group_size": max(run.policy.min_group_size, current.min_group_size)}).model_dump(mode="json")
        context: dict[str, Any] = {"question": row["question"]}
        if row["kind"] == "findings" and (previous := previous_about(conn, run)):
            context["previous"] = previous["about"]
        return row, run, cleaned_table(conn, run), policy, context


def _finish(ref: ExplorationRef, status: str, result: dict | None, code: str | None = None, message: str | None = None) -> None:
    with tx() as conn:
        conn.execute("UPDATE explorations SET status = %s, result = %s, error_code = %s, error_message = %s, finished_at = now()"
                     " WHERE id = %s AND tenant_id = %s AND status IN ('queued','running')",
                     (status, Jsonb(result) if result is not None else None, code, message, ref.exploration_id, ref.tenant_id))


async def _quiet(_fraction: float, _code: str) -> None:
    return None


@activity.defn
@safe_activity
async def answer_question(ref: ExplorationRef) -> str:
    try:
        started = await asyncio.to_thread(_begin, ref)
        if started is None:
            return "done"
        row, run, table, policy, context = started
        node = next((n for n in run.graph.nodes if n.kind == "explore"), None)
        spec = REGISTRY["explore"]
        with tempfile.TemporaryDirectory(prefix="luna-") as folder:
            work = Path(folder)
            await asyncio.to_thread(storage().get_file, table["storage_key"], work / "table.parquet", table["sha256"])
            result, _ = await run_job(
                "ask", work,
                {
                    "node_id": "ask", "inputs": {"table": ["table.parquet"]}, "params": spec.params_model.model_validate(node.params if node else {}).model_dump(mode="json"),
                    "data_contract": run.data_contract.model_dump(mode="json") | row["meanings"], "prediction_contract": run.row["prediction_contract"],
                    "policy": policy, "budget": run.budget.model_dump(mode="json"), "limits": Limits().model_dump(mode="json"),
                    "file_format": run.dataset["file_format"], "context": context,
                },
                timeout_seconds=int(os.environ.get("LUNA_EXPLORE_SECONDS", SECONDS)), memory_mb=min(spec.memory_mb, run.budget.max_memory_mb), on_progress=_quiet,
            )
    except LunaError as exc:
        if exc.retryable:
            raise
        # the reason can name a column, so it is kept with the question and never in workflow history
        await asyncio.to_thread(_finish, ref, "failed", None, str(exc.code), UNKNOWN if exc.code == ErrorCode.INTERNAL else MESSAGES.get(exc.code, exc.message))
        return "failed"
    json.dumps(result, allow_nan=False)
    await asyncio.to_thread(_finish, ref, "done", result)
    return "done"


@activity.defn
@safe_activity
async def fail_exploration(ref: ExplorationRef, code: str) -> None:
    known = ErrorCode(code) if code in list(ErrorCode) else ErrorCode.INTERNAL
    await asyncio.to_thread(_finish, ref, "failed", None, str(known), MESSAGES.get(known, UNKNOWN))
