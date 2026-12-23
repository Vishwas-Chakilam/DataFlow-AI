"""Customer-declared data and prediction contracts, budgets and policy."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def label_key(value: str) -> str:
    """How outcome labels are compared: ignoring case and repeated spaces."""
    return " ".join(value.split()).casefold()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


ColumnName = str
DateOrder = Literal["day_first", "month_first"]
MAX_COLUMNS = 500


class ColumnMeaning(Strict):
    """What a person said a column means. It replaces Luna's guess, never a privacy rule."""

    label: str | None = Field(None, min_length=1, max_length=80, description="Name shown to readers")
    use: Literal["add_up", "average", "group", "ignore"] | None = Field(
        None, description="add_up: totals make sense, such as sales. average: they do not, such as a price. group: a code, not a quantity."
    )


class DataContract(Strict):
    """What one row means. Everything is optional; unknown grain is preserved, not guessed."""

    event_id_column: ColumnName | None = Field(
        None, description="Identifies one ingestion event. Exact repeats are merged."
    )
    order_column: ColumnName | None = Field(
        None, description="Timestamp giving a stable survivor order among repeats."
    )
    date_order: dict[ColumnName, DateOrder] = Field(
        default_factory=dict,
        max_length=MAX_COLUMNS,
        description="Declared day/month order for numeric dates that could be read either way.",
    )
    units: dict[ColumnName, str] = Field(default_factory=dict, max_length=MAX_COLUMNS)
    row_meaning: str | None = Field(None, max_length=120, examples=["one invoice"])
    meanings: dict[ColumnName, ColumnMeaning] = Field(default_factory=dict, max_length=MAX_COLUMNS)


class TaskType(StrEnum):
    BINARY = "binary"  # will something happen: yes or no
    MULTICLASS = "multiclass"  # which of several categories
    REGRESSION = "regression"  # how much
    FORECAST = "forecast"  # a total or average per day, week or month, ahead of time
    GROUPS = "groups"  # which records are alike; nothing is predicted
    UNUSUAL = "unusual"  # which records stand out; nothing is predicted


WITH_OUTCOME = frozenset({TaskType.BINARY, TaskType.MULTICLASS, TaskType.REGRESSION})
WITHOUT_OUTCOME = frozenset({TaskType.GROUPS, TaskType.UNUSUAL})
Period = Literal["day", "week", "month"]
Aggregate = Literal["sum", "average", "count"]


class PredictionContract(Strict):
    """What a model should learn. Required before any training."""

    task: TaskType = TaskType.BINARY
    title: str | None = Field(None, max_length=200, description="The goal in everyday words")
    prediction_unit: str = Field(min_length=1, max_length=120, examples=["one issued invoice"])
    target_column: ColumnName | None = Field(None, description="What to predict. Not used when grouping records or finding unusual ones.")
    positive_label: str | None = Field(None, max_length=120)
    negative_labels: list[str] = Field(
        default_factory=list, max_length=50,
        description="Values that mean the outcome did not happen. Needed when there are more than two outcomes; any other"
        " value, such as pending or disputed, is treated as unresolved and left out of training.",
    )
    prediction_time_column: ColumnName | None = Field(
        None, description="When the prediction would be made, e.g. the issue date. For a forecast, the date of each record."
        " Without one, records are held out at random instead of by time.",
    )
    horizon_days: int | None = Field(None, ge=1, le=3650)
    feature_columns: list[ColumnName] = Field(
        default_factory=list,
        max_length=MAX_COLUMNS,
        description="Fields known at prediction time. Everything else is excluded.",
    )
    group_column: ColumnName | None = None
    cost_false_positive: float = Field(1.0, gt=0, le=1e6)
    cost_false_negative: float = Field(1.0, gt=0, le=1e6)
    period: Period | None = Field(None, description="Forecasts only: one value per day, week or month")
    aggregate: Aggregate = Field("sum", description="Forecasts only: how records in one period are combined")
    periods_ahead: int | None = Field(None, ge=1, le=366, description="Forecasts only: how far ahead")

    @model_validator(mode="after")
    def _check(self) -> PredictionContract:
        if self.task is TaskType.BINARY and not self.positive_label:
            raise ValueError("positive_label is required for a binary target")
        if self.positive_label is not None and label_key(self.positive_label) in {label_key(v) for v in self.negative_labels}:
            raise ValueError("a value cannot mean both yes and no")
        if self.task in WITH_OUTCOME and self.target_column is None:
            raise ValueError("target_column is required")
        if self.task is TaskType.FORECAST:
            if self.prediction_time_column is None or self.period is None or self.periods_ahead is None:
                raise ValueError("a forecast needs a date column, a period and how far ahead to look")
            if self.target_column is None and self.aggregate != "count":
                raise ValueError("a forecast of a sum or average needs a target_column")
            if self.feature_columns:
                raise ValueError("a forecast uses past values of the target only")
        elif not self.feature_columns:
            raise ValueError("feature_columns needs at least one field")
        if self.task in WITHOUT_OUTCOME and self.target_column is not None:
            raise ValueError("this goal has no target")
        if self.target_column in self.feature_columns:
            raise ValueError("the target cannot also be a feature")
        if len(set(self.feature_columns)) != len(self.feature_columns):
            raise ValueError("feature_columns contains repeats")
        return self


class Budget(Strict):
    max_seconds: int = Field(900, ge=30, le=7200)
    max_memory_mb: int = Field(1536, ge=256, le=16384)
    max_trials: int = Field(8, ge=1, le=64)


class Policy(Strict):
    """Tenant policy snapshot pinned to a run and re-checked at each execution boundary."""

    version: str = "policy/1"
    allow_profiling: bool = True
    allow_training: bool = True
    allow_model_export: bool = True
    allow_cleaned_export: bool = True
    allow_external_provider: bool = False
    allow_baseline_export: bool = False
    max_missing_fraction: float = Field(0.4, ge=0, le=1)
    min_group_size: int = Field(10, ge=2, le=1000)
    min_labeled_rows: int = Field(200, ge=50)
    min_minority_rows: int = Field(40, ge=10)
    review_expiry_hours: int = Field(72, ge=1, le=720)
    max_budget: Budget = Field(default_factory=lambda: Budget(max_seconds=1800, max_memory_mb=2048, max_trials=16))


class Limits(Strict):
    max_upload_bytes: int = 100 * 1024 * 1024
    max_rows: int = 2_000_000
    max_columns: int = MAX_COLUMNS
    max_cell_chars: int = 32_768
    max_expanded_bytes: int = 1024 * 1024 * 1024
    max_graph_nodes: int = 24


class Role(StrEnum):
    VIEWER = "viewer"  # reads results
    ANALYST = "analyst"  # adds files, runs, edits workflows
    REVIEWER = "reviewer"  # also decides reviews and reads the audit log
    DEVELOPER = "developer"  # an analyst who also lets other systems start runs, and watches the system
    ADMIN = "admin"  # everything, including people and the organization's rules


class Sensitivity(StrEnum):
    """Ordered from least to most restricted."""

    AGGREGATE = "aggregate"  # counts and suppressed groups only
    INTERNAL = "internal"  # models and derived metadata
    RESTRICTED = "restricted"  # row-level customer data


class FileFormat(StrEnum):
    CSV = "csv"
    JSONL = "jsonl"
    PARQUET = "parquet"
    JSON = "json"
    XLSX = "xlsx"
    XLS = "xls"
    ARROW = "arrow"
    ORC = "orc"
    AVRO = "avro"
    ZIP = "zip"
