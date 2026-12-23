"""Node registry, typed graph and the single plan compiler.

`compile_graph` is used by the planner, the builder's validate and publish calls, and again
at the execution boundary. There is no second set of rules.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict, deque
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .algorithms import ALGORITHMS, Algorithm, algorithms_for
from .contracts import (
    WITH_OUTCOME,
    Budget,
    DataContract,
    DateOrder,
    Limits,
    Policy,
    PredictionContract,
    Sensitivity,
    Strict,
    TaskType,
)

REGISTRY_VERSION = "registry/1"


class PortType(StrEnum):
    TABLE = "table"
    PROFILE = "profile"
    INSIGHTS = "insights"
    SEGMENTS = "segments"
    MODEL = "model"
    BUNDLE = "bundle"
    REPORT = "report"
    EVIDENCE = "evidence"  # input-only: accepts any type


COLUMN = {"x-luna-column": True}


class InspectParams(Strict):
    delimiter: Literal["auto", ",", ";", "\t", "|"] = Field("auto", title="Delimiter")
    max_reject_fraction: float = Field(
        0.05, ge=0, le=0.5, title="Malformed-row limit",
        description="Stop if more than this share of rows is malformed.",
    )


class ProfileParams(Strict):
    top_values: int = Field(8, ge=1, le=25, title="Common values shown per column")


class StandardizeParams(Strict):
    trim_text: bool = Field(True, title="Trim and collapse spaces")
    parse_types: bool = Field(True, title="Convert numbers and dates")
    date_order: dict[str, DateOrder] = Field(
        default_factory=dict, max_length=500, title="Declared date order",
        description="Overrides the data contract. Undeclared ambiguous dates stay flagged.",
        json_schema_extra={"x-luna-column-map": True},
    )


class DeduplicateParams(Strict):
    key: str | None = Field(None, title="Event ID column", json_schema_extra=COLUMN)
    order_by: str | None = Field(None, title="Survivor order column", json_schema_extra=COLUMN)
    survivor: Literal["first", "last"] = Field("first", title="Keep which repeat")
    on_conflict: Literal["quarantine", "review"] = Field(
        "quarantine", title="Records that share an ID but disagree",
        description="Quarantine holds them back and continues. Review also pauses later stages.",
    )


class MissingParams(Strict):
    max_missing_fraction: float = Field(
        0.4, ge=0, le=1, title="Missingness limit for model fields",
        description="Above this, stages that depend on the field wait for review.",
    )
    on_exceed: Literal["review", "warn"] = Field("review", title="When the limit is exceeded")


class ExploreParams(Strict):
    max_charts: int = Field(8, ge=1, le=16, title="Maximum charts")
    min_group_size: int = Field(10, ge=2, le=1000, title="Smallest group shown")


class SegmentParams(Strict):
    max_clusters: int = Field(6, ge=2, le=10, title="Largest number of groups to try")
    min_group_size: int = Field(10, ge=2, le=1000, title="Smallest group shown")


class TrainParams(Strict):
    candidates: list[Algorithm] = Field(
        default_factory=lambda: ["linear", "forest"], min_length=1, max_length=len(ALGORITHMS),
        title="Models to train", description="Each is compared with a baseline, which is always included.",
    )
    split: Literal["time", "group", "random"] = Field("time", title="Holdout split")
    holdout_fraction: float = Field(0.2, ge=0.1, le=0.4, title="Holdout share")
    folds: int = Field(5, ge=3, le=10, title="Validation folds")
    promotion_margin: float = Field(
        0.02, ge=0, le=0.5, title="Required gain over baseline",
        description="Set before any trial runs.",
    )
    seed: int = Field(20260101, ge=0, le=2**31 - 1, title="Random seed")


class ExportParams(Strict):
    tolerance: float = Field(1e-4, gt=0, le=1e-2, title="Allowed numeric difference")


class PublishParams(Strict):
    include_cleaned_dataset: bool = Field(True, title="Offer the cleaned dataset")


class NodeSpec(BaseModel):
    kind: str
    title: str
    purpose: str
    recipe_version: str
    inputs: dict[str, PortType]
    outputs: dict[str, PortType]
    multi_inputs: list[str] = Field(default_factory=list)
    params_model: type[Strict] = Field(exclude=True)
    sensitivity_ceiling: Sensitivity
    queue: Literal["ingest", "train"]
    timeout_seconds: int
    memory_mb: int
    cost_units: int
    cancellable: bool = True

    @property
    def params_schema(self) -> dict[str, Any]:
        return self.params_model.model_json_schema()


def _spec(kind, title, purpose, inputs, outputs, params, *, queue="ingest", ceiling=Sensitivity.RESTRICTED,
          timeout=300, memory=768, cost=1, multi=(), version="1"):
    return NodeSpec(
        kind=kind, title=title, purpose=purpose, recipe_version=f"{kind}/{version}", inputs=inputs,
        outputs=outputs, params_model=params, queue=queue, sensitivity_ceiling=ceiling,
        timeout_seconds=timeout, memory_mb=memory, cost_units=cost, multi_inputs=list(multi),
    )


T = PortType
REGISTRY: dict[str, NodeSpec] = {
    s.kind: s
    for s in [
        _spec("inspect", "Inspect file", "Check structure and encoding, and set malformed rows aside",
              {}, {"table": T.TABLE}, InspectParams, version="2"),
        _spec("profile", "Profile columns", "Measure types, missing values, repeats and sensitivity",
              {"table": T.TABLE}, {"profile": T.PROFILE}, ProfileParams, ceiling=Sensitivity.AGGREGATE),
        _spec("standardize", "Standardize values", "Convert numbers, dates and missing-value markers",
              {"table": T.TABLE}, {"table": T.TABLE}, StandardizeParams),
        _spec("deduplicate", "Resolve repeats", "Merge exact repeats and hold back conflicting records",
              {"table": T.TABLE}, {"table": T.TABLE}, DeduplicateParams),
        _spec("missing", "Assess missing values", "Flag gaps by cause and check them against policy",
              {"table": T.TABLE}, {"table": T.TABLE}, MissingParams),
        _spec("explore", "Explore patterns", "Summarize distributions, trends and segment differences",
              {"table": T.TABLE}, {"insights": T.INSIGHTS}, ExploreParams, ceiling=Sensitivity.AGGREGATE),
        _spec("segment", "Find segments", "Group similar rows and test whether the groups are stable",
              {"table": T.TABLE}, {"segments": T.SEGMENTS}, SegmentParams, ceiling=Sensitivity.AGGREGATE,
              queue="train", timeout=600, cost=3),
        _spec("train", "Train and compare", "Train the chosen models, compare them with a baseline and score one holdout",
              {"table": T.TABLE}, {"model": T.MODEL}, TrainParams, ceiling=Sensitivity.RESTRICTED,
              queue="train", timeout=1200, memory=1536, cost=8),
        _spec("export", "Export and verify", "Package each model and check the package in a separate process",
              {"model": T.MODEL}, {"bundle": T.BUNDLE}, ExportParams, ceiling=Sensitivity.INTERNAL,
              queue="train", timeout=600, cost=2),
        _spec("publish", "Publish results", "Collect the evidence into a run summary and downloads",
              {"evidence": T.EVIDENCE}, {"report": T.REPORT}, PublishParams, multi=("evidence",)),
    ]
}


class GraphNode(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    kind: str = Field(max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] | None = Field(None, description="Canvas position; not hashed")


class GraphEdge(Strict):
    source: str
    source_port: str
    target: str
    target_port: str


class Graph(Strict):
    registry_version: str = REGISTRY_VERSION
    nodes: list[GraphNode] = Field(max_length=100)
    edges: list[GraphEdge] = Field(default_factory=list, max_length=400)

    def digest(self) -> str:
        body = {
            "registry": self.registry_version,
            "nodes": sorted(
                ({"id": n.id, "kind": n.kind, "params": n.params} for n in self.nodes), key=lambda n: n["id"]
            ),
            "edges": sorted([e.source, e.source_port, e.target, e.target_port] for e in self.edges),
        }
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def node(self, node_id: str) -> GraphNode:
        return next(n for n in self.nodes if n.id == node_id)


class Diagnostic(Strict):
    code: str
    message: str
    severity: Literal["error", "warning"] = "error"
    node_id: str | None = None
    field: str | None = None


class CompileContext(Strict):
    """Everything the compiler may consult. `columns` is None when no dataset is chosen yet."""

    policy: Policy = Field(default_factory=Policy)
    limits: Limits = Field(default_factory=Limits)
    budget: Budget = Field(default_factory=Budget)
    data_contract: DataContract | None = None
    prediction_contract: PredictionContract | None = None
    columns: list[str] | None = None


class CompiledPlan(Strict):
    graph: Graph  # params normalized with defaults filled in
    order: list[str]
    digest: str
    estimated_cost_units: int
    warnings: list[Diagnostic] = Field(default_factory=list)


class CompileResult(Strict):
    plan: CompiledPlan | None = None
    diagnostics: list[Diagnostic] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.plan is not None


def _column_refs(model: type[BaseModel], params: dict[str, Any]) -> list[tuple[str, str]]:
    refs: list[tuple[str, str]] = []
    for name, info in model.model_fields.items():
        extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
        value = params.get(name)
        if extra.get("x-luna-column") and value:
            refs.append((name, value))
        elif extra.get("x-luna-column-map") and value:
            refs.extend((name, column) for column in value)
    return refs


def _topological(nodes: list[str], edges: list[GraphEdge]) -> list[str]:
    indegree = dict.fromkeys(nodes, 0)
    downstream: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        indegree[e.target] += 1
        downstream[e.source].append(e.target)
    ready = deque(sorted(n for n, d in indegree.items() if d == 0))
    order: list[str] = []
    while ready:
        current = ready.popleft()
        order.append(current)
        for nxt in sorted(downstream[current]):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
    return order


def ancestors(graph: Graph, node_id: str) -> set[str]:
    parents: dict[str, set[str]] = defaultdict(set)
    for e in graph.edges:
        parents[e.target].add(e.source)
    seen: set[str] = set()
    stack = [node_id]
    while stack:
        for parent in parents[stack.pop()]:
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return seen


def compile_graph(graph: Graph, ctx: CompileContext) -> CompileResult:
    errors: list[Diagnostic] = []
    warnings: list[Diagnostic] = []

    def error(code: str, message: str, node: str | None = None, field: str | None = None) -> None:
        errors.append(Diagnostic(code=code, message=message, node_id=node, field=field))

    if graph.registry_version != REGISTRY_VERSION:
        error("REGISTRY_VERSION", f"This workflow uses {graph.registry_version}; this release runs {REGISTRY_VERSION}.")
    if not graph.nodes:
        error("EMPTY", "Add at least one stage.")
    if len(graph.nodes) > ctx.limits.max_graph_nodes:
        error("TOO_MANY_NODES", f"A workflow can have at most {ctx.limits.max_graph_nodes} stages.")

    ids = [n.id for n in graph.nodes]
    for duplicate in sorted({i for i in ids if ids.count(i) > 1}):
        error("DUPLICATE_ID", "Two stages share this ID.", duplicate)
    if errors:
        return CompileResult(diagnostics=errors)

    normalized: list[GraphNode] = []
    known: dict[str, NodeSpec] = {}
    for node in graph.nodes:
        spec = REGISTRY.get(node.kind)
        if spec is None:
            error("UNKNOWN_KIND", f"“{node.kind}” is not an available stage.", node.id)
            continue
        known[node.id] = spec
        try:
            params = spec.params_model.model_validate(node.params).model_dump(mode="json")
        except ValidationError as exc:
            for item in exc.errors(include_input=False, include_url=False, include_context=False):
                error("PARAMETER", item["msg"], node.id, ".".join(str(p) for p in item["loc"]) or None)
            continue
        if ctx.columns is not None:
            for field, column in _column_refs(spec.params_model, params):
                if column not in ctx.columns:
                    error("COLUMN_NOT_FOUND", "This column is not in the selected dataset.", node.id, field)
        normalized.append(GraphNode(id=node.id, kind=node.kind, params=params, position=node.position))

    incoming: dict[tuple[str, str], int] = defaultdict(int)
    seen_edges: set[tuple[str, str, str, str]] = set()
    valid_edges: list[GraphEdge] = []
    for e in graph.edges:
        source, target = known.get(e.source), known.get(e.target)
        if source is None or target is None:
            if e.source not in ids or e.target not in ids:
                error("DANGLING_EDGE", "A connection points to a stage that does not exist.",
                      e.source if e.source in ids else (e.target if e.target in ids else None))
            continue
        out_type, in_type = source.outputs.get(e.source_port), target.inputs.get(e.target_port)
        if out_type is None or in_type is None:
            error("UNKNOWN_PORT", "This connection uses a port the stage does not have.", e.target)
            continue
        if in_type not in (out_type, PortType.EVIDENCE):
            error("PORT_TYPE", f"{source.title} produces {out_type.value}, but {target.title} needs {in_type.value}.", e.target)
            continue
        key = (e.source, e.source_port, e.target, e.target_port)
        if key in seen_edges:
            error("DUPLICATE_EDGE", "These stages are already connected.", e.target)
            continue
        seen_edges.add(key)
        incoming[(e.target, e.target_port)] += 1
        if incoming[(e.target, e.target_port)] > 1 and e.target_port not in target.multi_inputs:
            error("PORT_OCCUPIED", f"{target.title} accepts one {in_type.value} input.", e.target)
            continue
        valid_edges.append(e)
    for node_id, spec in known.items():
        for port in spec.inputs:
            if incoming[(node_id, port)] == 0:
                error("MISSING_INPUT", f"{spec.title} needs a {port} input.", node_id)

    order = _topological(ids, valid_edges)
    if len(order) != len(ids):
        for node_id in sorted(set(ids) - set(order)):
            error("CYCLE", "This stage is part of a loop. Workflows must move forward.", node_id)
        return CompileResult(diagnostics=errors)

    by_kind: dict[str, list[str]] = defaultdict(list)
    for node_id, spec in known.items():
        by_kind[spec.kind].append(node_id)
    for kind in ("inspect", "profile", "publish"):
        if len(by_kind[kind]) != 1:
            title = REGISTRY[kind].title
            error("REQUIRED_STAGE", f"A workflow needs exactly one “{title}” stage; this one has {len(by_kind[kind])}.",
                  by_kind[kind][-1] if by_kind[kind] else None)
    for kind in ("train", "export", "segment"):
        for extra in by_kind[kind][1:]:
            error("REPEATED_STAGE", f"Only one “{REGISTRY[kind].title}” stage is allowed.", extra)

    clean = Graph(nodes=normalized, edges=valid_edges)
    policy = ctx.policy
    if not policy.allow_profiling:
        error("POLICY_PROFILING", "Your organization's policy does not allow data analysis.")
    for node_id in by_kind["train"]:
        above = {known[a].kind for a in ancestors(clean, node_id) if a in known}
        for needed in ("standardize", "deduplicate", "missing"):
            if needed not in above:
                error("TRAIN_ORDER", f"Training must come after “{REGISTRY[needed].title}”, so the holdout is fixed on resolved records.", node_id)
        if not policy.allow_training:
            error("POLICY_TRAINING", "Your organization's policy does not allow model training.", node_id)
        contract = ctx.prediction_contract
        if contract is None:
            error("NO_PREDICTION_CONTRACT", "Training needs a prediction objective: outcome, prediction time and allowed fields.", node_id)
        elif ctx.columns is not None:
            named = [contract.target_column, contract.prediction_time_column, contract.group_column, *contract.feature_columns]
            if any(c is not None and c not in ctx.columns for c in named):
                error("COLUMN_NOT_FOUND", "The prediction objective names a column that is not in this dataset.", node_id)
        if contract is not None:
            train = next((n for n in normalized if n.id == node_id), None)
            if train and train.params["split"] == "group" and not contract.group_column:
                error("GROUP_REQUIRED", "A group split needs a group column in the prediction objective.", node_id, "split")
            if train and contract.task in WITH_OUTCOME and train.params["split"] == "time" and not contract.prediction_time_column:
                error("TIME_REQUIRED", "Holding out the latest records needs a date column in the prediction objective.", node_id, "split")
            if train and not set(train.params["candidates"]) & set(algorithms_for(contract.task)):
                error("NO_MODEL", "None of the chosen models can be used for this goal.", node_id, "candidates")
    for node_id in by_kind["export"]:
        if not policy.allow_model_export:
            error("POLICY_EXPORT", "Your organization's policy does not allow model downloads.", node_id)
    for node in normalized:
        if node.kind == "deduplicate" and not node.params["key"] and not (
            ctx.data_contract and ctx.data_contract.event_id_column
        ):
            warnings.append(Diagnostic(
                code="NO_KEY", severity="warning", node_id=node.id, field="key",
                message="No event ID is declared, so repeated rows will be counted but not merged.",
            ))
        if node.kind in ("explore", "segment") and node.params["min_group_size"] < policy.min_group_size:
            error("POLICY_GROUP_SIZE", f"Policy requires groups of at least {policy.min_group_size}.", node.id, "min_group_size")
        if node.kind == "missing" and node.params["max_missing_fraction"] > policy.max_missing_fraction:
            error("POLICY_MISSINGNESS", f"Policy allows at most {policy.max_missing_fraction:.0%} missing values.", node.id, "max_missing_fraction")
        if node.kind == "publish" and node.params["include_cleaned_dataset"] and not policy.allow_cleaned_export:
            error("POLICY_CLEANED_EXPORT", "Your organization's policy does not allow cleaned-data downloads.", node.id, "include_cleaned_dataset")
        if known[node.id].memory_mb > ctx.budget.max_memory_mb:
            error("BUDGET_MEMORY", f"This stage needs {known[node.id].memory_mb} MB; the run budget allows {ctx.budget.max_memory_mb} MB.", node.id)

    consumed = {e.source for e in valid_edges}
    for node_id, spec in known.items():
        if spec.kind != "publish" and node_id not in consumed:
            warnings.append(Diagnostic(code="UNUSED_OUTPUT", severity="warning", node_id=node_id,
                                       message="Nothing uses this stage's output."))
    if errors:
        return CompileResult(diagnostics=errors + warnings)
    plan = CompiledPlan(graph=clean, order=order, digest=clean.digest(), warnings=warnings,
                        estimated_cost_units=sum(s.cost_units for s in known.values()))
    return CompileResult(plan=plan, diagnostics=warnings)


def bootstrap_graph() -> Graph:
    """The stages every Luna-planned run executes before a plan exists."""
    return Graph(
        nodes=[GraphNode(id="inspect", kind="inspect"), GraphNode(id="profile", kind="profile")],
        edges=[GraphEdge(source="inspect", source_port="table", target="profile", target_port="table")],
    )


__all__ = [
    "REGISTRY", "REGISTRY_VERSION", "CompileContext", "CompileResult", "CompiledPlan", "Diagnostic", "Graph",
    "GraphEdge", "GraphNode", "NodeSpec", "PortType", "TaskType", "ancestors", "bootstrap_graph", "compile_graph",
]
