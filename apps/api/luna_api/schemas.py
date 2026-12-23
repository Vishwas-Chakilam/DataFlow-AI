"""Request and response models. These define the OpenAPI contract the web client is generated from."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from luna_domain.contracts import (
    Budget,
    DataContract,
    FileFormat,
    Limits,
    Policy,
    PredictionContract,
    Role,
    Strict,
    TaskType,
)
from luna_domain.graph import Diagnostic, Graph
from luna_domain.planning import AgentStep
from luna_domain.questions import Question
from luna_domain.receipts import Decision, NodeState, Receipt, RunStatus
from luna_domain.views import ChartSpec


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool
    correlation_id: str
    details: dict[str, Any] = Field(default_factory=dict)


class AuthOptions(BaseModel):
    mode: Literal["local", "oidc"]
    needs_setup: bool = Field(False, description="Nobody has an account yet; the server printed a link for the first admin")
    login_url: str | None = Field(None, description="Navigate the page here to sign in; accepts ?return_to=/path. Not for fetch or form submission.")
    label: str | None = Field(None, description="Text for the sign-in button")


class SignIn(Strict):
    email: str = Field(max_length=254)
    password: SecretStr = Field(max_length=200)


class LinkToken(Strict):
    token: str = Field(min_length=20, max_length=100)


class LinkView(BaseModel):
    purpose: Literal["organization", "join", "reset"]
    email: str | None = Field(description="Already decided, so not asked for")
    organization: str | None
    role: Role | None


class LinkAccept(LinkToken):
    password: SecretStr = Field(max_length=200)
    name: str = Field("", max_length=120)
    email: str | None = Field(None, max_length=254, description="Only for a new organization")
    organization: str | None = Field(None, max_length=120, description="Only for a new organization")


class PasswordChange(Strict):
    current: SecretStr = Field(max_length=200)
    new: SecretStr = Field(max_length=200)


class PersonView(BaseModel):
    id: UUID
    display_name: str
    email: str | None
    role: Role
    can_access_raw: bool
    can_download_models: bool
    disabled: bool
    last_sign_in_at: datetime | None


class InvitationCreate(Strict):
    email: str = Field(max_length=254)
    role: Role
    can_access_raw: bool = False
    can_download_models: bool = False


class InvitationView(BaseModel):
    id: UUID
    email: str
    role: Role
    can_access_raw: bool
    can_download_models: bool
    invited_by: str
    expires_at: datetime


class InvitationCreated(InvitationView):
    token: str = Field(description="Shown once. The link is <address>/join#<token>")


class ResetCreated(BaseModel):
    token: str = Field(description="Shown once. The link is <address>/join#<token>")
    expires_at: datetime


class PeopleView(BaseModel):
    managed_here: bool = Field(description="False when a sign-in service decides who has access")
    people: list[PersonView]
    invitations: list[InvitationView]


class PersonChange(Strict):
    role: Role | None = None
    can_access_raw: bool | None = None
    can_download_models: bool | None = None
    disabled: bool | None = None


class OrganizationChange(Strict):
    name: str | None = Field(None, min_length=1, max_length=120)
    policy: Policy | None = None


class SignedOut(BaseModel):
    redirect_url: str | None = Field(description="Navigate the page here to sign out at the identity provider too; null if it offers no such page.")


class SessionView(BaseModel):
    user_id: UUID
    display_name: str
    tenant_name: str
    role: Role
    can_access_raw: bool
    can_download_models: bool
    csrf_token: str
    policy: Policy
    quota_bytes: int
    used_bytes: int
    quota_active_runs: int
    active_runs: int


class FormatSupport(BaseModel):
    format: FileFormat
    label: str
    extensions: list[str]


class Capabilities(BaseModel):
    formats: list[FormatSupport]
    not_supported: list[str]
    limits: Limits
    max_budget: Budget
    registry_version: str


class ProjectCreate(Strict):
    name: str = Field(min_length=1, max_length=120)


class ProjectView(BaseModel):
    id: UUID
    name: str
    created_at: datetime
    dataset_count: int
    run_count: int


class UploadCreate(Strict):
    project_id: UUID
    filename: str = Field(min_length=1, max_length=200)
    bytes: int = Field(gt=0)


class UploadTicket(BaseModel):
    id: UUID
    upload_token: str
    expires_at: datetime
    max_bytes: int


class UploadReceived(BaseModel):
    bytes: int
    sha256: str


class UploadComplete(Strict):
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class StructurePreview(BaseModel):
    columns: list[str]
    format: FileFormat | None = Field(None, description="What the content was read as; for a zip, the table inside it.")
    compression: Literal["gzip", "bzip2", "zstd", "zip"] | None = None
    sheet: str | None = Field(None, description="The workbook sheet that was read.")
    other_sheets: list[str] = Field(default_factory=list, description="Sheets that were not read.")
    header_row: int | None = None
    row_estimate: int | None = None
    delimiter: str | None = None
    encoding: str | None = None
    guessed_types: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class DatasetOrigin(BaseModel):
    """Where an imported file came from."""

    connection: str
    table: str
    imported_at: datetime
    rows: int | None
    new_rows_only: bool


class DatasetVersionView(BaseModel):
    id: UUID
    dataset_id: UUID
    dataset_name: str
    number: int
    file_format: FileFormat
    bytes: int
    sha256: str
    status: Literal["inspecting", "ready", "rejected", "deleted"]
    scan_verdict: Literal["clean", "infected", "not_scanned"] | None
    inspection: StructurePreview | None
    origin: DatasetOrigin | None = None
    error_code: str | None
    error_message: str | None
    created_at: datetime


class RunCreate(Strict):
    dataset_version_id: UUID
    data_contract: DataContract = Field(default_factory=DataContract)
    prediction_contract: PredictionContract | None = None
    plan_revision_id: UUID | None = Field(None, description="A published workflow revision. Omit to let Luna plan.")
    budget: Budget = Field(default_factory=Budget)
    baseline_run_id: UUID | None = Field(None, description="An earlier finished run to compare this one with.")
    skills: list[UUID] | None = Field(None, max_length=10, description="Your organization's skills Luna may use for this run. Omit for every one that is on")
    request_key: UUID | None = Field(None, description="Repeat-safe key: the same key returns the same run.")


class RunAccepted(BaseModel):
    id: UUID
    status: RunStatus


class RunListItem(BaseModel):
    id: UUID
    project_id: UUID
    dataset_version_id: UUID
    dataset_name: str
    dataset_version: int
    mode: Literal["luna", "template", "models"] = Field(description="models: a person chose which models to train")
    title: str | None = Field(None, description="The goal of its models, in everyday words")
    status: RunStatus
    has_prediction_contract: bool
    baseline_run_id: UUID | None = None
    error_message: str | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class PlanView(BaseModel):
    id: UUID
    number: int
    source: Literal["bootstrap", "luna", "replan", "template", "models"]
    graph: Graph
    digest: str
    previous_digest: str | None
    reason: str | None
    planner: str | None
    fallback_reason: str | None
    decisions: list[Decision]
    steps: list[AgentStep]
    guidance: dict[str, list[dict[str, Any]]] = Field(default_factory=dict, description="Own skills and plugin presets this plan was given, and what became of them")
    created_at: datetime


class NodeView(BaseModel):
    node_id: str
    kind: str
    state: NodeState
    progress: float
    progress_code: str | None
    attempts: int
    reason: str | None
    receipt: Receipt | None
    started_at: datetime | None
    finished_at: datetime | None


class ReviewView(BaseModel):
    id: UUID
    node_id: str
    reason: str
    status: Literal["open", "approved", "rejected", "expired", "cancelled"]
    expires_at: datetime
    decided_at: datetime | None


class CommandView(BaseModel):
    id: UUID
    action: Literal["pause", "resume", "cancel", "approve", "reject"]
    node_id: str | None
    status: Literal["accepted", "applied", "rejected"]
    detail: str | None


class RunView(RunListItem):
    revision: int
    last_seq: int
    data_contract: DataContract
    prediction_contract: PredictionContract | None
    budget: Budget
    skills: list[UUID] | None = Field(description="Your organization's skills this run was limited to; empty when it could use every one that was on")
    plan: PlanView
    plan_history: list[PlanView]
    nodes: list[NodeView]
    reviews: list[ReviewView]
    commands: list[CommandView]
    server_time: datetime


class CommandCreate(Strict):
    command_id: UUID
    action: Literal["pause", "resume", "cancel", "approve", "reject"]
    expected_revision: int
    node_id: str | None = Field(None, max_length=40)


class RunEvent(BaseModel):
    seq: int
    type: str
    data: dict[str, Any]
    created_at: datetime


class EventPage(BaseModel):
    events: list[RunEvent]
    last_seq: int
    run_status: RunStatus


class ArtifactView(BaseModel):
    id: UUID
    node_id: str
    name: str
    kind: str
    media_type: str
    sensitivity: Literal["aggregate", "internal", "restricted"]
    bytes: int
    sha256: str
    created_at: datetime
    downloadable: bool
    withheld_reason: str | None
    contains_records: bool = Field(False, description="A model file that holds past records or totals of very few records")


class LibrarySave(Strict):
    artifact_id: UUID
    name: str = Field(min_length=1, max_length=120)
    note: str = Field("", max_length=1000)


class LibraryEdit(Strict):
    name: str = Field(min_length=1, max_length=120)
    note: str = Field("", max_length=1000)


class LibraryItem(BaseModel):
    """A run output the organization keeps for reuse."""

    id: UUID
    name: str
    note: str
    saved_by: str
    saved_at: datetime
    run_id: UUID
    project_name: str
    dataset_name: str
    dataset_version: int
    artifact: ArtifactView


class AlgorithmView(BaseModel):
    """A kind of model, described for a business reader."""

    key: str
    name: str
    technical_names: dict[TaskType, str] = Field(description="By goal. A goal that is not listed cannot use it")
    how_it_works: str
    good_for: str
    limits: str
    deep_learning: bool


class DownloadTicket(BaseModel):
    url: str
    expires_at: datetime


class NodeSpecView(BaseModel):
    kind: str
    title: str
    purpose: str
    recipe_version: str
    inputs: dict[str, str]
    outputs: dict[str, str]
    multi_inputs: list[str]
    params_schema: dict[str, Any]
    timeout_seconds: int
    memory_mb: int
    cost_units: int


class RegistryView(BaseModel):
    version: str
    nodes: list[NodeSpecView]
    rules: dict[str, str] = Field(description="Rule ID -> plain explanation")


class TemplateCreate(Strict):
    name: str = Field(min_length=1, max_length=120)
    from_run_id: UUID | None = None
    from_revision_id: UUID | None = None


class RevisionView(BaseModel):
    id: UUID
    number: int
    digest: str
    created_at: datetime


class TemplateView(BaseModel):
    id: UUID
    name: str
    draft_graph: Graph
    draft_revision: int
    updated_at: datetime
    revisions: list[RevisionView]


class DraftUpdate(Strict):
    graph: Graph
    expected_revision: int
    name: str | None = Field(None, min_length=1, max_length=120)


class ValidateRequest(Strict):
    graph: Graph
    dataset_version_id: UUID | None = None
    data_contract: DataContract | None = None
    prediction_contract: PredictionContract | None = None
    budget: Budget = Field(default_factory=Budget)


class ValidationView(BaseModel):
    valid: bool
    diagnostics: list[Diagnostic]
    digest: str | None
    estimated_cost_units: int | None
    estimated_max_seconds: int | None = Field(None, description="Upper bound: the sum of stage time limits")


class PublishDraft(Strict):
    expected_revision: int


class ExplorationCreate(Strict):
    question: Question | None = Field(None, description="None: work out all findings of the run again")


class ExplorationView(BaseModel):
    id: UUID
    run_id: UUID
    kind: Literal["question", "findings"]
    status: Literal["queued", "running", "done", "failed"]
    question: Question | None
    chart: ChartSpec | None = Field(description="Set when a question is done. New findings are read from the run")
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class MeaningCorrection(Strict):
    label: str | None = Field(None, min_length=1, max_length=80)
    use: Literal["add_up", "average", "group", "ignore"] | None = None
    unit: str | None = Field(None, min_length=1, max_length=20)


class MeaningsUpdate(Strict):
    row_meaning: str | None = Field(None, max_length=120, description="Leave out to keep it; null goes back to the guess")
    columns: dict[str, MeaningCorrection | None] = Field(default_factory=dict, max_length=500, description="Only the columns to change; null goes back to the guess")


class DashboardCreate(Strict):
    project_id: UUID
    name: str = Field(min_length=1, max_length=120)


class TileCreate(Strict):
    run_id: UUID
    question: Question
    width: Literal["half", "full"] = "half"
    heading: str | None = Field(None, max_length=160, description="Replaces the sentence above the chart. Leave out to keep it up to date by itself")


class TileEdit(Strict):
    id: UUID
    width: Literal["half", "full"]
    heading: str | None = Field(None, max_length=160)


class DashboardEdit(Strict):
    name: str = Field(min_length=1, max_length=120)
    tiles: list[TileEdit] = Field(max_length=24, description="In the order to show them")
    expected_revision: int


class DashboardItem(BaseModel):
    id: UUID
    project_id: UUID
    project_name: str
    name: str
    tile_count: int
    updated_at: datetime


class TileView(BaseModel):
    id: UUID
    dataset_id: UUID
    dataset_name: str
    width: Literal["half", "full"]
    heading: str | None
    question: Question
    status: Literal["ready", "updating", "failed"] = Field(description="Of the newest finished run. The chart can be from an earlier one meanwhile")
    problem: str | None
    chart: ChartSpec | None
    run_id: UUID | None = Field(description="The run the chart comes from")
    dataset_version: int | None
    received_at: datetime | None = Field(description="When the data behind the chart was uploaded")


class DashboardView(BaseModel):
    id: UUID
    project_id: UUID
    project_name: str
    name: str
    revision: int
    updated_at: datetime
    tiles: list[TileView]


class DeletionView(BaseModel):
    id: UUID
    dataset_version_id: UUID
    status: Literal["pending", "completed"]
    requested_at: datetime
    completed_at: datetime | None
    receipt: dict[str, Any] | None


class AttemptView(BaseModel):
    node_id: str
    attempt: int
    worker: str
    outcome: str
    error_code: str | None
    queue_seconds: float | None
    started_at: datetime
    finished_at: datetime | None


class WorkerView(BaseModel):
    worker: str
    queues: list[str]
    seen_at: datetime
    healthy: bool


class OperationsView(BaseModel):
    runs_by_status: dict[str, int]
    outbox_waiting: int
    outbox_oldest_seconds: float | None
    open_reviews: int
    attempts_last_day: dict[str, int]
    queue_seconds_p95: float | None
    stored_bytes: int
    workers: list[WorkerView]
    missing_queues: list[str] = Field(description="Queues with no live worker")


class AuditView(BaseModel):
    id: int
    actor: str | None
    action: str
    object_type: str
    object_id: str
    detail: dict[str, Any]
    created_at: datetime


# --- how the service runs ---------------------------------------------------------------------

class TimelineAttempt(BaseModel):
    id: UUID
    source: Literal["stage", "work"]
    step: str = Field(description="The stage's ID, or the kind of other work such as plan_initial")
    attempt: int
    worker: str
    outcome: Literal["started", "committed", "recovered", "failed", "cancelled", "lost"]
    error_code: str | None
    queue_seconds: float | None = Field(description="How long this attempt waited for a free worker before it started")
    started_at: datetime
    finished_at: datetime | None


class TimelineReview(BaseModel):
    node_id: str
    status: str
    opened_at: datetime
    decided_at: datetime | None


class TimelinePause(BaseModel):
    paused_at: datetime
    resumed_at: datetime | None = None


class TimelineView(BaseModel):
    id: UUID
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    server_time: datetime
    attempts: list[TimelineAttempt]
    reviews: list[TimelineReview]
    pauses: list[TimelinePause]
    workflow_url: str | None = Field(description="This run in Temporal's dashboard, for those who may open it")


class ComponentView(BaseModel):
    component: str
    state: Literal["ok", "down", "off"]
    reason: str | None = Field(description="no_answer | too_slow | no_worker")
    since: datetime = Field(description="When it entered this state")
    response_seconds: float | None
    answered_share: float | None = Field(description="Share of checks it answered in the last 24 hours")
    version: str | None = None


class QueueView(BaseModel):
    queue: str
    state: Literal["ok", "down", "off"]
    workers: int | None
    last_poll: datetime | None = Field(description="When a worker last asked for work or reported")
    waiting: int | None = Field(description="Tasks waiting, for the whole installation")
    oldest_seconds: float | None
    running: int | None = Field(description="Stages or imports of this organization that are running; null for work that is not counted")


class DiskView(BaseModel):
    disk_total: int
    disk_free: int


class DatabaseView(BaseModel):
    bytes: int
    connections: int
    connections_allowed: int


class WorkView(BaseModel):
    runs_working: int
    runs_waiting_for_people: int
    stages_running: int
    files_checking: int
    imports_working: int = Field(description="Imports from connected data stores that wait or run")
    deliveries_waiting: int
    oldest_delivery_seconds: float | None
    delivery_seconds_p95: float | None


class SystemView(BaseModel):
    server_time: datetime
    checked_at: datetime | None
    late: bool = Field(description="The dispatcher, which does the measuring, has stopped reporting")
    components: list[ComponentView]
    queues: list[QueueView]
    disk: DiskView | None = Field(description="The disk that holds files; null when it cannot be read")
    database: DatabaseView | None
    signatures_at: datetime | None = Field(description="When the scanner's virus signatures were published")
    temporal_history_seconds: int | None = Field(description="How long Temporal keeps the history of finished work")
    work: WorkView
    stored_bytes: int
    quota_bytes: int
    workers: list[WorkerView]
    temporal: Literal["open", "off", "not_owner", "role"]
    temporal_url: str | None


class FailureCount(BaseModel):
    at: datetime = Field(description="Start of the hour or day, in UTC")
    code: str
    count: int


class DurationView(BaseModel):
    kind: str
    count: int
    median_seconds: float
    p95_seconds: float
    p95_wait_seconds: float | None


class RunTotals(BaseModel):
    finished: int
    failed: int
    median_seconds: float | None


class ModelUse(BaseModel):
    model: str
    purpose: str
    calls: int
    failed: int
    median_seconds: float
    p95_seconds: float
    input_tokens: int | None
    output_tokens: int | None
    last_error: str | None
    last_call: datetime


class ActivityView(BaseModel):
    days: int
    step: Literal["hour", "day"]
    until: datetime
    failures: list[FailureCount]
    durations: list[DurationView]
    runs: RunTotals
    planner_model: str | None = Field(description="The language model that plans runs; null when plans use the built-in rules")
    models: list[ModelUse]


class AlertView(BaseModel):
    id: UUID
    kind: str
    subject: str
    detail: dict[str, Any]
    opened_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None
    acknowledged_by: str | None
    acknowledged_at: datetime | None


class AlertRuleView(BaseModel):
    kind: str
    unit: Literal["minutes", "days", "percent", "times"]
    least: int
    most: int
    available: bool = Field(description="False for shared parts, unless this organization runs the installation")
    enabled: bool
    threshold: int


class AlertRuleChange(Strict):
    enabled: bool
    threshold: int


class AlertsView(BaseModel):
    alerts: list[AlertView]
    rules: list[AlertRuleView]
