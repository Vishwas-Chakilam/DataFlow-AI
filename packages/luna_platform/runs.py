"""Starting a run. A person's request and a trigger pass through the same checks here."""

from __future__ import annotations

import uuid
from typing import Any, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from luna_domain.contracts import Budget, DataContract, Limits, Policy, PredictionContract
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import CompileContext, CompileResult, Graph, bootstrap_graph, compile_graph

from . import explorations
from .db import Row, audit, enqueue

LIMITS = Limits()


class RunRequest(Protocol):
    dataset_version_id: UUID
    data_contract: DataContract
    prediction_contract: PredictionContract | None
    plan_revision_id: UUID | None
    budget: Budget
    baseline_run_id: UUID | None
    skills: list[UUID] | None
    request_key: UUID | None


def one(row: Row | None, what: str) -> Row:
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, f"This {what} was not found.")
    return row


def tenant_policy(conn: Any, tenant_id: str) -> Policy:
    return Policy.model_validate(conn.execute("SELECT policy FROM tenants WHERE id = %s", (tenant_id,)).fetchone()["policy"])


def usage(conn: Any, tenant_id: str) -> Row:
    return conn.execute(
        """SELECT t.quota_bytes, t.quota_active_runs,
             (SELECT coalesce(sum(coalesce(received_bytes, declared_bytes)), 0) FROM uploads u WHERE u.tenant_id = t.id
                AND (u.status = 'reserved' OR u.status = 'received' OR EXISTS (SELECT 1 FROM dataset_versions v WHERE v.upload_id = u.id AND v.deleted_at IS NULL)))
             + (SELECT coalesce(sum(bytes), 0) FROM artifacts a WHERE a.tenant_id = t.id AND a.deleted_at IS NULL) AS used_bytes,
             (SELECT count(*) FROM runs r WHERE r.tenant_id = t.id AND r.status NOT IN ('completed','completed_partial','failed','cancelled')) AS active_runs
           FROM tenants t WHERE t.id = %s""", (tenant_id,),
    ).fetchone()


def dataset_version(conn: Any, tenant_id: str, version_id: UUID) -> Row:
    return one(conn.execute(
        "SELECT v.*, d.name AS dataset_name, d.project_id FROM dataset_versions v JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id"
        " WHERE v.id = %s AND v.tenant_id = %s", (version_id, tenant_id),
    ).fetchone(), "dataset")


def raise_invalid(result: CompileResult) -> None:
    errors = [d for d in result.diagnostics if d.severity == "error"]
    raise LunaError(ErrorCode.GRAPH_INVALID, errors[0].message, details={"diagnostics": [d.model_dump(mode="json") for d in result.diagnostics]})


def _check_contracts(body: RunRequest, columns: list[str]) -> None:
    named = [("data_contract.event_id_column", body.data_contract.event_id_column), ("data_contract.order_column", body.data_contract.order_column)]
    named += [("data_contract.date_order", c) for c in body.data_contract.date_order] + [("data_contract.units", c) for c in body.data_contract.units]
    named += [("data_contract.meanings", c) for c in body.data_contract.meanings]
    if p := body.prediction_contract:
        named += [("prediction_contract.target_column", p.target_column), ("prediction_contract.prediction_time_column", p.prediction_time_column),
                  ("prediction_contract.group_column", p.group_column)]
        named += [("prediction_contract.feature_columns", c) for c in p.feature_columns]
    missing = sorted({field for field, column in named if column and column not in columns})
    if missing:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Some chosen columns are not in this dataset.",
                        details={"fields": [{"field": f, "message": "Choose a column from this dataset."} for f in missing]})


def start_run(conn: Any, tenant: str, user_id: str, body: RunRequest, built: Graph | None = None) -> Row:
    """Check and record a new run, and queue its start in the same transaction. Repeating a request key returns the first run.

    `built` is a complete workflow made by the application itself, used when a person asked for certain models.
    """
    conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (tenant,))
    if body.request_key:
        seen = conn.execute("SELECT id, status FROM runs WHERE tenant_id = %s AND request_key = %s", (tenant, str(body.request_key))).fetchone()
        if seen:
            return seen
    conn.execute("SELECT 1 FROM dataset_versions WHERE id = %s AND tenant_id = %s FOR SHARE", (body.dataset_version_id, tenant))  # waits for a deletion
    version = dataset_version(conn, tenant, body.dataset_version_id)
    if version["status"] != "ready":
        raise LunaError(ErrorCode.CONFLICT, "This dataset is not ready to analyze.")
    columns = version["inspection"]["columns"]
    _check_contracts(body, columns)
    contract = explorations.with_meanings(body.data_contract, explorations.meanings_of(conn, tenant, version["dataset_id"]), columns, newer=False)
    policy, totals = tenant_policy(conn, tenant), usage(conn, tenant)
    if totals["active_runs"] >= totals["quota_active_runs"]:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, f"Your organization can have {totals['quota_active_runs']} active runs. Wait for one to finish.",
                        details={"active_runs": totals["active_runs"], "quota_active_runs": totals["quota_active_runs"]})
    if body.baseline_run_id:
        baseline = one(conn.execute("SELECT status FROM runs WHERE id = %s AND tenant_id = %s", (body.baseline_run_id, tenant)).fetchone(), "earlier run")
        if baseline["status"] not in ("completed", "completed_partial"):
            raise LunaError(ErrorCode.CONFLICT, "The earlier run has not finished, so there is nothing to compare with.")
    if totals["used_bytes"] >= totals["quota_bytes"]:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Your organization has used all its storage. Delete a dataset or ask an admin.",
                        details={"used_bytes": int(totals["used_bytes"]), "quota_bytes": totals["quota_bytes"]})
    over = [f for f in type(body.budget).model_fields if getattr(body.budget, f) > getattr(policy.max_budget, f)]
    if over:
        raise LunaError(ErrorCode.QUOTA_EXCEEDED, "This budget is above your organization's limit.", details={"fields": over})
    if body.skills and conn.execute("SELECT count(*) AS n FROM skills s LEFT JOIN plugins p ON p.id = s.plugin_id WHERE s.tenant_id = %s AND s.id = ANY(%s)"
                                    " AND s.enabled AND coalesce(p.enabled, true)", (tenant, body.skills)).fetchone()["n"] != len(set(body.skills)):
        raise LunaError(ErrorCode.NOT_FOUND, "A skill this run should use is no longer available. Choose again.")
    run_id, mode = uuid.uuid4(), "template" if body.plan_revision_id else "models" if built else "luna"
    graph = built or bootstrap_graph()
    if body.plan_revision_id:
        plan = one(conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s AND source = 'template'",
                                (body.plan_revision_id, tenant)).fetchone(), "workflow revision")
        graph = Graph.model_validate(plan["graph"])
    if mode != "luna":
        result = compile_graph(graph, CompileContext(
            policy=policy, limits=LIMITS, budget=body.budget, data_contract=body.data_contract,
            prediction_contract=body.prediction_contract, columns=columns))
        if result.plan is None:
            raise_invalid(result)
        elif built:
            graph = result.plan.graph
    conn.execute(
        "INSERT INTO runs (id, tenant_id, project_id, dataset_version_id, mode, data_contract, prediction_contract, budget, policy, request_key, created_by, baseline_run_id, skills)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (run_id, tenant, version["project_id"], version["id"], mode, Jsonb(contract.model_dump(mode="json")),
         Jsonb(body.prediction_contract.model_dump(mode="json")) if body.prediction_contract else None, Jsonb(body.budget.model_dump()),
         Jsonb(policy.model_dump(mode="json")), str(body.request_key) if body.request_key else None, user_id, body.baseline_run_id, body.skills),
    )
    plan_id = body.plan_revision_id
    if plan_id is None:
        plan_id = conn.execute(
            "INSERT INTO plan_revisions (tenant_id, source, run_id, number, graph, digest, reason) VALUES (%s, %s, %s, 0, %s, %s, %s) RETURNING id",
            (tenant, "models" if built else "bootstrap", run_id, Jsonb(graph.model_dump(mode="json")), graph.digest(),
             "Prepare the data and train the chosen models" if built else "Inspect and profile before planning"),
        ).fetchone()["id"]
    conn.execute("UPDATE runs SET plan_revision_id = %s WHERE id = %s", (plan_id, run_id))
    for node in graph.nodes:
        conn.execute("INSERT INTO node_states (tenant_id, run_id, node_id, kind, state) VALUES (%s, %s, %s, %s, 'queued')", (tenant, run_id, node.id, node.kind))
    enqueue(conn, tenant, "start_run", str(run_id))  # same transaction as the run
    audit(conn, tenant, user_id, "run.create", "run", run_id, {"mode": mode, "plan_digest": graph.digest()})
    return {"id": run_id, "status": "pending"}
