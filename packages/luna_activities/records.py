"""Load run state and turn stored graphs into opaque workflow stubs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from luna_domain.contracts import Budget, DataContract, Limits, Policy, PredictionContract
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY, CompileContext, Graph, compile_graph
from luna_domain.views import AboutView, InsightsView
from luna_platform.db import Row, tx
from luna_platform.storage import storage
from luna_workflows.messages import NodeStub, PlanStub


@dataclass
class LoadedRun:
    row: Row
    dataset: Row
    graph: Graph
    digest: str
    policy: Policy
    budget: Budget
    data_contract: DataContract
    prediction_contract: PredictionContract | None

    @property
    def columns(self) -> list[str]:
        return list(self.dataset["inspection"]["columns"])

    def compile_context(self) -> CompileContext:
        return CompileContext(
            policy=self.policy, limits=Limits(), budget=self.budget, data_contract=self.data_contract,
            prediction_contract=self.prediction_contract, columns=self.columns,
        )


def load_run(conn: Any, tenant_id: str, run_id: str) -> LoadedRun:
    row = conn.execute(
        "SELECT * FROM runs WHERE id = %s AND tenant_id = %s", (run_id, tenant_id)
    ).fetchone()
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This run no longer exists.")
    dataset = conn.execute(
        "SELECT v.*, d.name AS dataset_name FROM dataset_versions v"
        " JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id"
        " WHERE v.id = %s AND v.tenant_id = %s", (row["dataset_version_id"], tenant_id),
    ).fetchone()
    if dataset is None or dataset["status"] != "ready":
        raise LunaError(ErrorCode.NOT_FOUND, "The dataset for this run is not available.")
    plan = conn.execute(
        "SELECT graph, digest FROM plan_revisions WHERE id = %s AND tenant_id = %s", (row["plan_revision_id"], tenant_id)
    ).fetchone()
    graph = Graph.model_validate(plan["graph"])
    if graph.digest() != plan["digest"]:
        raise LunaError(ErrorCode.GRAPH_INVALID, "The stored workflow does not match its recorded digest.")
    contract = row["prediction_contract"]
    return LoadedRun(
        row=row, dataset=dataset, graph=graph, digest=plan["digest"], policy=Policy.model_validate(row["policy"]),
        budget=Budget.model_validate(row["budget"]), data_contract=DataContract.model_validate(row["data_contract"]),
        prediction_contract=PredictionContract.model_validate(contract) if contract else None,
    )


def previous_about(conn: Any, run: LoadedRun) -> dict[str, Any] | None:
    """What the data was about in the run this one follows: the one chosen, else the last finished run of
    an earlier version of the same dataset. {"artifact", "about"}, or None."""
    row = conn.execute(
        """SELECT a.id, a.storage_key FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id
             JOIN artifacts a ON a.tenant_id = r.tenant_id AND a.run_id = r.id AND a.kind = 'insights' AND a.deleted_at IS NULL
            WHERE r.tenant_id = %(t)s AND v.status = 'ready' AND r.status IN ('completed','completed_partial') AND r.id <> %(r)s
              AND CASE WHEN %(b)s::uuid IS NULL THEN v.dataset_id = %(d)s AND v.number < %(n)s ELSE r.id = %(b)s END
            ORDER BY v.number DESC, r.created_at DESC, a.created_at DESC LIMIT 1""",
        {"t": run.row["tenant_id"], "r": run.row["id"], "b": run.row["baseline_run_id"], "d": run.dataset["dataset_id"], "n": run.dataset["number"]},
    ).fetchone()
    if row is None:
        return None
    view: AboutView | None = InsightsView.model_validate_json(storage().read(row["storage_key"])).about
    return {"artifact": str(row["id"]), "about": view.model_dump(mode="json")} if view else None


def current_policy(tenant_id: str) -> Policy:
    with tx() as conn:
        return Policy.model_validate(conn.execute("SELECT policy FROM tenants WHERE id = %s", (tenant_id,)).fetchone()["policy"])


def assert_permitted(conn: Any, run: LoadedRun, kind: str) -> None:
    """Re-check permissions against the tenant's current policy, not only the run's snapshot."""
    row = conn.execute("SELECT policy FROM tenants WHERE id = %s", (run.row["tenant_id"],)).fetchone()
    current = Policy.model_validate(row["policy"])
    needs = {"train": "allow_training", "export": "allow_model_export"}.get(kind, "allow_profiling")
    if not (getattr(current, needs) and getattr(run.policy, needs)):
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow this stage.")


def stub(graph: Graph, run: LoadedRun, *, needs_plan: bool = False, allow_replan: bool = False) -> PlanStub:
    nodes = []
    for node in graph.nodes:
        spec = REGISTRY[node.kind]
        parents = sorted({e.source for e in graph.edges if e.target == node.id})
        nodes.append(NodeStub(node.id, node.kind, spec.queue, min(spec.timeout_seconds, run.budget.max_seconds), parents))
    return PlanStub(graph.digest(), nodes, needs_plan, allow_replan, run.budget.max_seconds)


def validated(graph: Graph, run: LoadedRun) -> Graph:
    """Compile with the same compiler the builder uses; refuse anything it would refuse."""
    result = compile_graph(graph, run.compile_context())
    if result.plan is None:
        first = next(d for d in result.diagnostics if d.severity == "error")
        raise LunaError(ErrorCode.GRAPH_INVALID, f"The workflow is not valid: {first.message}")
    return result.plan.graph


def sync_nodes(conn: Any, tenant_id: str, run_id: str, graph: Graph) -> None:
    conn.execute(
        "DELETE FROM node_states WHERE run_id = %s AND state = 'queued' AND NOT (node_id = ANY(%s))",
        (run_id, [n.id for n in graph.nodes]),
    )
    for node in graph.nodes:
        conn.execute(
            "INSERT INTO node_states (tenant_id, run_id, node_id, kind, state) VALUES (%s, %s, %s, %s, 'queued')"
            " ON CONFLICT DO NOTHING", (tenant_id, run_id, node.id, node.kind),
        )
