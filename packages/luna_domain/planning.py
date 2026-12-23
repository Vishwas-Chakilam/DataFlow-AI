"""What the planner may see and what it must return.

The observation holds opaque aliases (c1, c2, ...) and enumerated facts only. Column names,
cell values, filenames and free text never enter it. The server resolves aliases afterwards.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from .contracts import Budget, Policy, Strict, TaskType
from .graph import REGISTRY, REGISTRY_VERSION, Graph, GraphEdge, GraphNode, _column_refs
from .receipts import Decision

LogicalType = Literal["number", "integer", "date", "datetime", "boolean", "category", "identifier", "text", "empty"]


class ColumnFact(Strict):
    alias: str = Field(pattern=r"^c\d{1,4}$")
    logical_type: LogicalType
    null_fraction: float
    distinct_fraction: float
    distinct_count: int
    ambiguous_date_fraction: float = 0.0
    invalid_fraction: float = 0.0
    date_order_declared: bool = False
    sensitivity: Literal["none", "personal", "sensitive"] = "none"
    is_event_id: bool = False
    is_order: bool = False
    is_target: bool = False
    is_prediction_time: bool = False
    is_group: bool = False
    declared_feature: bool = False


class FieldHint(Strict):
    alias: str = Field(pattern=r"^c\d{1,4}$")
    kind: Literal["event_id", "order", "target", "prediction_time", "group", "feature", "day_first", "month_first", "subject"]


# A fact from an earlier run, reduced to this file's aliases, codes and counts. Evidence only: it permits nothing.
# Comments, not descriptions, and plain names: the schema is our own fixed text, whose words the egress check cannot flag.
class MemoryHint(Strict):
    id: str = Field(pattern=r"^m\d{1,2}$")
    kind: Literal["schema", "contract", "check", "plan", "outcome", "change", "review"]
    same_columns: bool  # the earlier file had exactly these columns and types
    runs: int = Field(ge=1)  # earlier runs that agree
    rule_id: str | None = Field(None, pattern=r"^[A-Z]{2,6}-\d{3}$")
    fields: list[FieldHint] = Field(default_factory=list)
    task: TaskType | None = None
    outcome: Literal["qualified", "not_qualified", "ineligible"] | None = None
    stages: list[str] = Field(default_factory=list)


class PlannerObservation(Strict):
    phase: Literal["initial", "replan"] = "initial"
    registry_version: str = REGISTRY_VERSION
    row_count: int
    columns: list[ColumnFact]
    has_prediction_contract: bool
    task: TaskType | None = None
    labeled_rows: int | None = None
    minority_rows: int | None = None
    undeclared_outcome_rows: int = Field(0, description="Rows whose outcome value has no declared meaning")
    duplicate_event_rows: int | None = None
    conflicting_event_rows: int | None = None
    policy: Policy
    budget: Budget
    current_graph: Graph | None = Field(None, description="Aliased graph, on replan only")
    finished_nodes: list[str] = Field(default_factory=list)
    stage_facts: dict[str, dict[str, float | int | str | None]] = Field(
        default_factory=dict, description="Numeric receipt facts by node ID, on replan only"
    )
    memories: list[MemoryHint] = Field(default_factory=list, max_length=10)


class PlanProposal(Strict):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    decisions: list[Decision]


class AgentStep(Strict):
    index: int
    tool: str
    outcome: Literal["ok", "rejected", "error"]
    detail: str = ""


class ModelCall(Strict):
    """What one request to a model provider took and used. Never what was said."""

    at: datetime
    seconds: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    error_code: str | None = None


class PlanOutcome(Strict):
    graph: Graph  # still aliased
    decisions: list[Decision]
    planner: str = Field(description="luna-rules/1 or provider:model")
    prompt_version: str
    fallback_reason: str | None = None
    steps: list[AgentStep] = Field(default_factory=list)
    calls: list[ModelCall] = Field(default_factory=list, description="Requests to a hosted model, used or not")
    guidance: dict[str, list[dict[str, Any]]] = Field(default_factory=dict, description="Own skills and presets this plan was given")


def alias_map(columns: list[str]) -> dict[str, str]:
    """Alias -> real column name, stable for a given column order."""
    return {f"c{i + 1}": name for i, name in enumerate(columns)}


def map_columns(graph: Graph, mapping: dict[str, str]) -> Graph:
    """Rewrite column-valued parameters. Raises KeyError for a name outside the mapping."""
    nodes = []
    for node in graph.nodes:
        params: dict[str, Any] = dict(node.params)
        spec = REGISTRY.get(node.kind)
        if spec:
            for field, column in _column_refs(spec.params_model, node.params):
                if isinstance(node.params[field], dict):
                    params[field] = {mapping[k]: v for k, v in node.params[field].items()}
                else:
                    params[field] = mapping[column]
        nodes.append(node.model_copy(update={"params": params}))
    return graph.model_copy(update={"nodes": nodes})
