"""Typed stage receipts: the evidence every stage must return."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field, model_validator

from .contracts import Sensitivity, Strict


class StageStatus(StrEnum):
    PASS = "pass"  # noqa: S105  a status, not a password
    WARN = "pass_with_warnings"
    REVIEW = "review"
    BLOCK = "block"


class NodeState(StrEnum):
    QUEUED = "queued"
    ACTIVE = "active"
    WAITING = "waiting"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSING = "pausing"
    PAUSED = "paused"
    WAITING_REVIEW = "waiting_review"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    COMPLETED_PARTIAL = "completed_partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_RUN = frozenset(
    {RunStatus.COMPLETED, RunStatus.COMPLETED_PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED}
)


class ArtifactKind(StrEnum):
    TABLE = "table"  # parquet, row level
    REJECTS = "rejects"  # csv of malformed rows, restricted
    QUARANTINE = "quarantine"  # parquet of conflicting rows, restricted
    ROW_MAP = "row_map"  # source row -> outcome, restricted
    PROFILE = "profile"
    CLEANING = "cleaning"
    MISSINGNESS = "missingness"
    INSIGHTS = "insights"
    SEGMENTS = "segments"
    MODEL = "model"  # internal training output directory as zip
    MODEL_REPORT = "model_report"
    HISTORY = "history"  # past totals behind a forecast, when they need row-level access
    BUNDLE = "bundle"  # customer download
    PARITY = "parity"
    SUMMARY = "summary"
    CLEANED_CSV = "cleaned_csv"


class RowCounts(Strict):
    input: int = Field(ge=0)
    output: int = Field(ge=0)
    merged: int = Field(0, ge=0, description="Exact repeats folded into a survivor")
    quarantined: int = Field(0, ge=0, description="Held back for review; not deleted")
    rejected: int = Field(0, ge=0, description="Malformed rows written to the reject file")

    @model_validator(mode="after")
    def _conserve(self) -> RowCounts:
        if self.input != self.output + self.merged + self.quarantined + self.rejected:
            raise ValueError("row counts do not conserve")
        return self


class Check(Strict):
    rule_id: str
    label: str
    passed: bool
    detail: str = ""


class Decision(Strict):
    """A user-visible decision: rule, measured facts and a readable reason."""

    rule_id: str = Field(examples=["LEAK-001"])
    subject: str = Field(description="Column, node or run the decision is about")
    outcome: str
    reason: str
    facts: dict[str, Any] = Field(default_factory=dict)


class OutputRef(Strict):
    artifact_id: str
    port: str | None
    kind: ArtifactKind
    digest: str
    bytes: int


class Receipt(Strict):
    node_id: str
    node_kind: str
    status: StageStatus
    recipe_version: str
    input_digests: dict[str, str] = Field(default_factory=dict)
    outputs: list[OutputRef] = Field(default_factory=list)
    rows: RowCounts | None = None
    checks: list[Check] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    metrics: dict[str, float | int | str | None] = Field(default_factory=dict)
    started_at: datetime
    finished_at: datetime


class OutputFile(Strict):
    """A file a job wrote into its output directory."""

    name: str = Field(pattern=r"^[a-z0-9_.-]{1,80}$")
    kind: ArtifactKind
    media_type: str
    sensitivity: Sensitivity
    port: str | None = Field(None, description="Graph port this output feeds, if any")


class JobResult(Strict):
    """What a job function returns. The activity turns it into a Receipt."""

    status: StageStatus = StageStatus.PASS
    outputs: list[OutputFile] = Field(default_factory=list)
    rows: RowCounts | None = None
    checks: list[Check] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    metrics: dict[str, float | int | str | None] = Field(default_factory=dict)
