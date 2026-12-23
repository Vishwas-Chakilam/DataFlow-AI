"""Workflow and activity messages. Opaque IDs, node kinds and status codes only.

Nothing here may carry column names, cell values, filenames, URLs or free text, because
Temporal keeps these payloads in workflow history.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ORCHESTRATION_QUEUE = "luna-orchestration"
QUEUES = {"ingest": "luna-ingest", "train": "luna-train", "control": "luna-control", "explore": "luna-explore"}
CONNECT_QUEUE = "luna-connect"  # served only by the connector, the one worker with a route out


@dataclass
class RunRef:
    tenant_id: str
    run_id: str


@dataclass
class DatasetRef:
    tenant_id: str
    dataset_version_id: str


@dataclass
class JoinRef:
    tenant_id: str
    job_id: str


@dataclass
class ExplorationRef:
    tenant_id: str
    exploration_id: str


@dataclass
class NodeStub:
    id: str
    kind: str
    queue: str
    timeout_seconds: int
    parents: list[str] = field(default_factory=list)


@dataclass
class PlanStub:
    digest: str
    nodes: list[NodeStub]
    needs_plan: bool = False
    allow_replan: bool = False
    max_seconds: int = 900


@dataclass
class PlanRequest:
    tenant_id: str
    run_id: str
    phase: str  # initial | replan


@dataclass
class NodeRequest:
    tenant_id: str
    run_id: str
    node_id: str


@dataclass
class NodeOutcome:
    status: str  # receipts.StageStatus
    recovered: bool = False
    review_seconds: int = 0
    queued_seconds: float = 0.0


@dataclass
class NodeMark:
    node_id: str
    state: str
    reason: str | None = None
    error_code: str | None = None


@dataclass
class MarkRequest:
    tenant_id: str
    run_id: str
    marks: list[NodeMark]


@dataclass
class StatusRequest:
    tenant_id: str
    run_id: str
    status: str
    error_code: str | None = None


@dataclass
class ReviewSettlement:
    tenant_id: str
    run_id: str
    node_id: str
    outcome: str  # approved | rejected | expired | cancelled


@dataclass
class Command:
    command_id: str
    action: str  # pause | resume | approve | reject
    node_id: str | None = None


@dataclass
class LiveStatus:
    status: str
    paused: bool
    states: dict[str, str]


@dataclass
class CheckRef:
    tenant_id: str
    connection_id: str
    check_id: str


@dataclass
class ImportRef:
    tenant_id: str
    import_id: str


@dataclass
class TriggerRef:
    tenant_id: str
    trigger_id: str


@dataclass
class FiringRef:
    tenant_id: str
    firing_id: str
