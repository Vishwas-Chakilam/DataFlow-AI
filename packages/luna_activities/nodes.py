"""Execute one graph node with exactly one committed result.

Temporal may run this activity more than once. The operation key (tenant, run, node, inputs,
parameters, recipe) names the result; a unique manifest row decides which attempt published it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from psycopg.types.json import Jsonb
from temporalio import activity

from luna_domain.contracts import Limits, Sensitivity
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY, GraphNode
from luna_domain.receipts import TERMINAL_RUN, Decision, JobResult, OutputRef, Receipt, StageStatus
from luna_platform.db import Row, audit, emit, tx
from luna_platform.settings import settings
from luna_platform.storage import storage
from luna_workflows.messages import NodeOutcome, NodeRequest

from .boundary import queued_seconds, safe_activity
from .records import LoadedRun, assert_permitted, load_run, previous_about, validated
from .supervisor import parse_result, run_job

log = logging.getLogger("luna.node")
CEILING = [Sensitivity.AGGREGATE, Sensitivity.INTERNAL, Sensitivity.RESTRICTED]
RETENTION = {"aggregate": "report", "internal": "model", "restricted": "row_level"}


@dataclass
class Prepared:
    run: LoadedRun
    node: GraphNode
    op_key: str
    token: str
    inputs: dict[str, list[Row]]
    context: dict
    committed: Receipt | None = None
    digests: dict[str, str] = field(default_factory=dict)


def _effective_contract(run: LoadedRun) -> dict:
    """The data contract with any date order set on the standardize stage, so cleaning, training
    and the exported scorer all read an ambiguous date the same way."""
    contract = run.data_contract.model_dump(mode="json")
    for node in run.graph.nodes:
        if node.kind == "standardize":
            contract["date_order"] = contract["date_order"] | node.params.get("date_order", {})
    return contract


def _inputs(conn, run: LoadedRun, node: GraphNode) -> dict[str, list[Row]]:
    if node.kind == "inspect":
        data = run.dataset
        return {"raw": [{"storage_key": data["storage_key"], "sha256": data["sha256"], "name": "raw", "node_id": "source"}]}
    found: dict[str, list[Row]] = {port: [] for port in REGISTRY[node.kind].inputs}
    for edge in run.graph.edges:
        if edge.target != node.id:
            continue
        row = conn.execute(
            """SELECT a.* FROM artifacts a JOIN node_states n ON n.run_id = a.run_id AND n.node_id = a.node_id
                WHERE a.run_id = %s AND a.tenant_id = %s AND a.node_id = %s AND a.port = %s
                  AND a.deleted_at IS NULL AND n.state = 'completed'
                ORDER BY a.created_at DESC LIMIT 1""",
            (run.row["id"], run.row["tenant_id"], edge.source, edge.source_port),
        ).fetchone()
        if row is not None:
            found[edge.target_port].append(row)
        elif node.kind != "publish":
            raise LunaError(ErrorCode.NOT_FOUND, "An input this stage needs is not available.")
    return found


def _prepare(request: NodeRequest, attempt: int, queued: float) -> Prepared:
    with tx() as conn:
        run = load_run(conn, request.tenant_id, request.run_id)
        graph = run.graph
        if len(graph.nodes) > 2:  # the two bootstrap stages run before a full plan exists
            graph = validated(graph, run)
        node = graph.node(request.node_id)
        spec = REGISTRY[node.kind]
        assert_permitted(conn, run, node.kind)
        inputs = _inputs(conn, run, node)
        context: dict = {}
        if node.kind == "publish":
            rows = conn.execute(
                "SELECT node_id, kind, state, reason, receipt FROM node_states WHERE run_id = %s ORDER BY node_id", (request.run_id,)
            ).fetchall()
            context["stages"] = [
                {"node_id": r["node_id"], "kind": r["kind"], "state": r["state"], "reason": r["reason"],
                 "receipt": r["receipt"]} for r in rows if r["kind"] != "publish"
            ]
            context["requested_model"] = run.prediction_contract is not None
            report = conn.execute(
                "SELECT storage_key FROM artifacts WHERE run_id = %s AND kind = 'model_report' AND deleted_at IS NULL"
                " ORDER BY created_at DESC LIMIT 1", (request.run_id,)
            ).fetchone()
            if report:
                context["model_view"] = json.loads(storage().read(report["storage_key"]))
        previous = previous_about(conn, run) if node.kind == "explore" else None
        if previous:
            context["previous"] = previous["about"]
        params = spec.params_model.model_validate(node.params).model_dump(mode="json")
        digests = {f"{port}.{i}": a["sha256"] for port, items in inputs.items() for i, a in enumerate(items)}
        identity = [
            request.tenant_id, request.run_id, node.id, spec.recipe_version, params, digests,
            _effective_contract(run), run.row["prediction_contract"],
            [(s["node_id"], s["state"]) for s in context.get("stages", [])],
            *([previous["artifact"]] if previous else []),
        ]
        op_key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        token = str(uuid.uuid4())
        existing = conn.execute(
            """INSERT INTO manifests (op_key, tenant_id, run_id, node_id, status, attempt_token)
               VALUES (%s, %s, %s, %s, 'reserved', %s)
               ON CONFLICT (op_key) DO UPDATE SET reserved_at = CASE WHEN manifests.status = 'reserved' THEN now() ELSE manifests.reserved_at END,
                 attempt_token = CASE WHEN manifests.status = 'reserved' THEN excluded.attempt_token ELSE manifests.attempt_token END
               RETURNING status, receipt""",
            (op_key, request.tenant_id, request.run_id, node.id, token),
        ).fetchone()
        assert existing
        committed = Receipt.model_validate(existing["receipt"]) if existing["status"] == "committed" else None
        # An attempt still marked "started" here belongs to a worker that never reported back.
        conn.execute(
            "UPDATE node_attempts SET outcome = 'lost', finished_at = now() WHERE run_id = %s AND node_id = %s AND outcome = 'started'",
            (request.run_id, node.id),
        )
        conn.execute(
            "INSERT INTO node_attempts (id, tenant_id, run_id, node_id, attempt, worker, queue_seconds, outcome, finished_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (token, request.tenant_id, request.run_id, node.id, attempt, os.environ.get("HOSTNAME", "worker"), queued,
             "recovered" if committed else "started", datetime.now(UTC) if committed else None),
        )
        conn.execute("UPDATE node_states SET attempts = attempts + 1 WHERE run_id = %s AND node_id = %s", (request.run_id, node.id))
        if committed:
            emit(conn, request.tenant_id, request.run_id, "node.recovered", {"node_id": node.id, "attempt": attempt})
            audit(conn, request.tenant_id, None, "node.recovered", "run", request.run_id, {"node_id": node.id, "attempt": attempt, "op_key": op_key})
        else:
            conn.execute(
                "UPDATE node_states SET state = 'active', progress = 0, progress_code = NULL, started_at = coalesce(started_at, now())"
                " WHERE run_id = %s AND node_id = %s", (request.run_id, node.id),
            )
            emit(conn, request.tenant_id, request.run_id, "node.state", {"node_id": node.id, "state": "active", "attempt": attempt})
    return Prepared(run, node, op_key, token, inputs, context, committed, digests)


def _download(prepared: Prepared, work: Path) -> dict[str, list[str]]:
    names: dict[str, list[str]] = {}
    for port, items in prepared.inputs.items():
        for i, item in enumerate(items):
            name = f"in-{port}-{i}-{item['node_id']}-{item['name']}"
            storage().get_file(item["storage_key"], work / name, item["sha256"])
            names.setdefault(port, []).append(name)
    return names


def _upload(prepared: Prepared, result: JobResult, out: Path) -> list[dict]:
    """Write to a location only this attempt uses. Nothing is visible until the manifest commits."""
    spec = REGISTRY[prepared.node.kind]
    ceiling = CEILING.index(spec.sensitivity_ceiling)
    declared = {o.name for o in result.outputs}
    if {p.name for p in out.iterdir()} != declared:
        raise LunaError(ErrorCode.INTERNAL, "This stage wrote files it did not declare.")
    stored = []
    for output in result.outputs:
        if output.port is not None:
            if output.port not in spec.outputs:
                raise LunaError(ErrorCode.INTERNAL, "This stage produced an output the plan does not allow.")
            if CEILING.index(output.sensitivity) > ceiling:
                raise LunaError(ErrorCode.POLICY_DENIED, "This stage produced data above its sensitivity ceiling.")
        artifact_id = str(uuid.uuid4())
        key = f"t/{prepared.run.row['tenant_id']}/runs/{prepared.run.row['id']}/{prepared.token}/{artifact_id}"
        size, digest = storage().put_file(key, out / output.name)
        stored.append(output.model_dump(mode="json") | {"id": artifact_id, "key": key, "sha256": digest, "bytes": size})
    return stored


def _origin(run: LoadedRun) -> list[Decision]:
    """An imported file's receipt says where it came from."""
    facts = run.dataset["origin"]
    if not facts:
        return []
    return [Decision(rule_id="INS-010", subject="inspect", outcome="imported", facts=facts,
                     reason=f"Imported from {facts['table']} in {facts['connection']} at {facts['imported_at']}.")]


def _commit(prepared: Prepared, receipt: Receipt, stored: list[dict]) -> bool:
    """Publish the manifest, artifacts, receipt, state and event in one transaction."""
    run, node = prepared.run, prepared.node
    tenant, run_id = run.row["tenant_id"], run.row["id"]
    with tx() as conn:
        live = conn.execute(  # a late attempt must not add results to a run that ended or whose data was deleted
            "SELECT r.status, v.status AS data FROM runs r JOIN dataset_versions v ON v.id = r.dataset_version_id WHERE r.id = %s AND r.tenant_id = %s FOR UPDATE OF r",
            (run_id, tenant)).fetchone()
        if live["status"] in TERMINAL_RUN or live["data"] != "ready":
            raise LunaError(ErrorCode.CONFLICT, "The run ended before this stage finished.")
        won = conn.execute(
            "UPDATE manifests SET status = 'committed', receipt = %s, committed_at = now()"
            " WHERE op_key = %s AND attempt_token = %s AND status = 'reserved'",
            (Jsonb(receipt.model_dump(mode="json")), prepared.op_key, prepared.token),
        ).rowcount
        if not won:
            return False
        for a in stored:
            conn.execute(
                "INSERT INTO artifacts (id, tenant_id, run_id, node_id, op_key, name, kind, port, media_type, sensitivity,"
                " retention_class, storage_key, sha256, bytes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (a["id"], tenant, run_id, node.id, prepared.op_key, a["name"], a["kind"], a["port"], a["media_type"],
                 a["sensitivity"], RETENTION[a["sensitivity"]], a["key"], a["sha256"], a["bytes"]),
            )
        state = {StageStatus.REVIEW: "waiting", StageStatus.BLOCK: "failed"}.get(receipt.status, "completed")
        reason = next((d.reason for d in receipt.decisions if receipt.status is StageStatus.REVIEW and d.outcome == "review"), None)
        conn.execute(
            "UPDATE node_states SET state = %s, receipt = %s, progress = 1, reason = %s, finished_at = CASE WHEN %s = 'waiting' THEN NULL ELSE now() END"
            " WHERE run_id = %s AND node_id = %s",
            (state, Jsonb(receipt.model_dump(mode="json")), reason, state, run_id, node.id),
        )
        if state == "waiting":
            conn.execute(
                "INSERT INTO reviews (tenant_id, run_id, node_id, plan_digest, reason, expires_at)"
                " VALUES (%s, %s, %s, %s, %s, now() + make_interval(hours => %s)) ON CONFLICT DO NOTHING",
                (tenant, run_id, node.id, run.digest, reason or "This stage needs a decision.", run.policy.review_expiry_hours),
            )
        conn.execute("UPDATE node_attempts SET outcome = 'committed', finished_at = now() WHERE id = %s", (prepared.token,))
        emit(conn, tenant, run_id, "node.state", {"node_id": node.id, "state": state, "status": receipt.status})
        audit(conn, tenant, None, "node.committed", "run", run_id, {
            "node_id": node.id, "op_key": prepared.op_key, "status": receipt.status, "artifacts": [a["id"] for a in stored],
        })
    return True


def _crash_if_armed(point: str, kind: str) -> None:
    """Development-only: kill this worker once at an armed point, exactly as a lost host would."""
    if not settings().fault_injection:
        return
    with tx() as conn:
        hit = conn.execute(
            "UPDATE dev_faults SET consumed_at = now() WHERE id = (SELECT id FROM dev_faults WHERE point = %s AND node_kind = %s"
            " AND consumed_at IS NULL LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING id", (point, kind),
        ).fetchone()
    if hit:
        log.error("fault_injected", extra={"luna": {"point": point, "node_kind": kind}})
        os._exit(137)


def _record_failure(prepared: Prepared, outcome: str, code: str) -> None:
    with tx() as conn:
        conn.execute("UPDATE node_attempts SET outcome = %s, error_code = %s, finished_at = now() WHERE id = %s", (outcome, code, prepared.token))
        emit(conn, prepared.run.row["tenant_id"], prepared.run.row["id"], "node.attempt",
             {"node_id": prepared.node.id, "outcome": outcome, "error_code": code})


def _set_reason(request: NodeRequest, exc: Exception) -> None:
    message = exc.message if isinstance(exc, LunaError) else "This stage hit an unexpected problem."
    with tx() as conn:
        conn.execute("UPDATE node_states SET reason = %s WHERE run_id = %s AND node_id = %s AND tenant_id = %s",
                     (message, request.run_id, request.node_id, request.tenant_id))


@activity.defn
@safe_activity
async def execute_node(request: NodeRequest) -> NodeOutcome:
    info = activity.info()
    queued = queued_seconds()
    try:
        prepared = await asyncio.to_thread(_prepare, request, info.attempt, queued)
    except Exception as exc:  # refused before it started, for example by a policy that changed mid-run
        await asyncio.to_thread(_set_reason, request, exc)
        raise
    review_seconds = prepared.run.policy.review_expiry_hours * 3600
    if prepared.committed:
        return NodeOutcome(prepared.committed.status, recovered=True, review_seconds=review_seconds, queued_seconds=queued)
    try:
        receipt = await _execute(prepared)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(_record_failure, prepared, "cancelled", "cancelled"))
        raise
    except Exception as exc:
        code = exc.code if isinstance(exc, LunaError) else ErrorCode.INTERNAL
        await asyncio.to_thread(_record_failure, prepared, "failed", str(code))
        await asyncio.to_thread(_set_reason, request, exc)
        raise
    return NodeOutcome(receipt.status, review_seconds=review_seconds, queued_seconds=queued)


async def _execute(prepared: Prepared) -> Receipt:
    run, node = prepared.run, prepared.node
    spec = REGISTRY[node.kind]
    started = datetime.now(UTC)

    async def progress(fraction: float, code: str) -> None:
        def write() -> None:
            with tx() as conn:
                conn.execute("UPDATE node_states SET progress = %s, progress_code = %s WHERE run_id = %s AND node_id = %s",
                             (fraction, code, run.row["id"], node.id))
                emit(conn, run.row["tenant_id"], run.row["id"], "node.progress", {"node_id": node.id, "fraction": fraction, "code": code})
        await asyncio.to_thread(write)

    with tempfile.TemporaryDirectory(prefix="luna-") as folder:
        work = Path(folder)
        names = await asyncio.to_thread(_download, prepared, work)
        seconds, memory = min(spec.timeout_seconds, run.budget.max_seconds), min(spec.memory_mb, run.budget.max_memory_mb)
        # Training watches a slightly lower limit itself, so one large model is given up instead of the whole stage.
        context = prepared.context | {"score_python": os.environ.get("LUNA_SCORE_PYTHON", ""), "memory_mb": int(memory * 0.93)}
        raw, usage = await run_job(
            node.kind, work,
            {
                "node_id": node.id, "inputs": names, "params": spec.params_model.model_validate(node.params).model_dump(mode="json"),
                "data_contract": _effective_contract(run), "prediction_contract": run.row["prediction_contract"],
                "policy": run.policy.model_dump(mode="json"), "budget": run.budget.model_dump(mode="json") | {"max_seconds": seconds},
                "limits": Limits().model_dump(mode="json"), "file_format": run.dataset["file_format"], "context": context,
            },
            timeout_seconds=seconds, memory_mb=memory, on_progress=progress,
        )
        result = parse_result(raw)
        stored = await asyncio.to_thread(_upload, prepared, result, work / "out")
    receipt = Receipt(
        node_id=node.id, node_kind=node.kind, status=result.status, recipe_version=spec.recipe_version,
        input_digests=prepared.digests,
        outputs=[OutputRef(artifact_id=a["id"], port=a["port"], kind=a["kind"], digest=a["sha256"], bytes=a["bytes"]) for a in stored],
        rows=result.rows, checks=result.checks, warnings=result.warnings,
        decisions=(_origin(run) if node.kind == "inspect" else []) + result.decisions,
        metrics=result.metrics | usage, started_at=started, finished_at=datetime.now(UTC),
    )
    await asyncio.to_thread(_crash_if_armed, "before_commit", node.kind)
    if not await asyncio.to_thread(_commit, prepared, receipt, stored):
        raise LunaError(ErrorCode.INTERNAL, "Another attempt took over this stage.")
    await asyncio.to_thread(_crash_if_armed, "after_commit", node.kind)
    return receipt
