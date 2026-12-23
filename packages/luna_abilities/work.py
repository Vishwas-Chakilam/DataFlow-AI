"""Runs a question in the same limited child process as every stage of a run."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from luna_activities.supervisor import run_job
from luna_domain.contracts import Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import Graph, ancestors
from luna_domain.questions import Question
from luna_platform.db import Row, tx
from luna_platform.runs import tenant_policy
from luna_platform.storage import storage

from .registry import Context

SECONDS, MEMORY_MB = 120, 768


def cleaned_table(conn: Any, tenant_id: str, run: Row) -> Row | None:
    """The table furthest along in a run: the one its results describe."""
    graph = Graph.model_validate(conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s", (run["plan_revision_id"], tenant_id)).fetchone()["graph"])
    depth = {n.id: len(ancestors(graph, n.id)) for n in graph.nodes}
    rows = conn.execute("SELECT node_id, storage_key, sha256, name FROM artifacts WHERE run_id = %s AND tenant_id = %s AND kind = 'table' AND deleted_at IS NULL ORDER BY created_at DESC", (run["id"], tenant_id)).fetchall()
    return max(rows, key=lambda r: depth.get(r["node_id"], -1), default=None)


def on_table(context: Context, version: Row, run: Row | None, question: Question | None, scope: str = "") -> dict[str, Any]:
    """The answer, or the list of columns when there is no question."""
    if version["status"] != "ready":
        raise LunaError(ErrorCode.CONFLICT, "This dataset is not ready yet.")
    with tx() as conn:
        policy = tenant_policy(conn, context.tenant_id)
        table = cleaned_table(conn, context.tenant_id, run) if run else None
    if not policy.allow_profiling:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's rules do not allow data analysis.")
    source, port = (table, "table") if table else (version, "raw")
    with tempfile.TemporaryDirectory(prefix="luna-question-") as folder:
        work = Path(folder)
        storage().get_file(source["storage_key"], work / "input", source["sha256"])
        spec = {"node_id": "query", "inputs": {port: ["input"]}, "params": {"question": question.model_dump(mode="json") if question else None,
                                                                          "raw_access": context.principal.can_access_raw, "scope": scope},
                "data_contract": run["data_contract"] if run else {}, "prediction_contract": run["prediction_contract"] if run else None, "policy": policy.model_dump(mode="json"),
                "budget": {"max_memory_mb": MEMORY_MB, "max_seconds": SECONDS}, "limits": Limits().model_dump(), "file_format": version["file_format"], "context": {}}

        async def ignore(_fraction: float, _code: str) -> None:
            return None

        asyncio.run(run_job("query", work, spec, timeout_seconds=SECONDS, memory_mb=MEMORY_MB, on_progress=ignore))
        return json.loads((work / "out" / "answer.json").read_text(encoding="utf-8"))
