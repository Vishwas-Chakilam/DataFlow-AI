"""JSON artifacts the workspace renders. Aggregate only unless the artifact says otherwise."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from .contracts import Aggregate, Period, PredictionContract, Strict, TaskType
from .planning import LogicalType
from .receipts import Decision, RowCounts


class ValueCount(Strict):
    value: str
    count: int


class ColumnProfile(Strict):
    name: str
    position: int
    logical_type: LogicalType
    type_confidence: float = Field(ge=0, le=1)
    candidate_roles: list[Literal["event_id", "order", "group", "target", "feature", "post_outcome"]] = Field(default_factory=list)
    null_count: int
    distinct_count: int
    invalid_count: int = 0
    ambiguous_date_count: int = 0
    leading_zero_count: int = 0
    sensitivity: Literal["none", "personal", "sensitive"] = "none"
    sensitivity_reason: str | None = None
    minimum: str | None = None
    maximum: str | None = None
    median: float | None = None
    top_values: list[ValueCount] = Field(default_factory=list, description="Omitted for sensitive and identifier columns")
    note: str | None = None


class ProfileView(Strict):
    row_count: int
    column_count: int
    exact_duplicate_rows: int
    schema_fingerprint: str
    sample_policy: str = Field(description="How rows were read, e.g. 'All 2,428 rows'")
    grain: Literal["declared", "unknown"]
    duplicate_event_rows: int | None = None
    conflicting_event_rows: int | None = None
    labeled_rows: int | None = None
    minority_rows: int | None = None
    undeclared_outcome_rows: int = Field(0, description="Rows whose outcome value has no declared meaning")
    time_column: str | None = None
    time_start: str | None = None
    time_end: str | None = None
    columns: list[ColumnProfile]


class CellChange(Strict):
    """One masked example of a change. `before`/`after` are None for sensitive columns."""

    row: int
    column: str
    before: str | None
    after: str | None
    rule_id: str


class RuleCount(Strict):
    rule_id: str
    label: str
    column: str | None = None
    affected: int
    denominator: int


class ControlTotal(Strict):
    """Sums over valid values of one numeric column. Held as text so no reader rounds them."""

    column: str
    unit: str | None = None
    source: str | None = Field(None, description="All rows read. Omitted when too few rows were removed to show safely")
    merged: str | None = None
    held_back: str | None = None
    analyzed: str


class CleaningView(Strict):
    """Written by both standardize and deduplicate."""

    stage: Literal["standardize", "deduplicate"]
    rows: RowCounts
    rules: list[RuleCount]
    examples: list[CellChange] = Field(max_length=60)
    survivor_rule: str | None = None
    totals: list[ControlTotal] = Field(default_factory=list, max_length=500)


class MissingByGroup(Strict):
    group: str
    missing: int
    total: int


class MissingColumn(Strict):
    column: str
    absent: int
    unknown: int
    inapplicable: int
    invalid: int
    ambiguous: int
    total: int
    denominator: int
    is_model_field: bool = False
    exceeds_policy: bool = False
    by_group: list[MissingByGroup] = Field(default_factory=list)
    group_label: str | None = None
    treatment: str


class MissingnessView(Strict):
    row_count: int
    policy_limit: float
    columns: list[MissingColumn]


class Axis(Strict):
    field: str
    label: str
    unit: str | None = None
    type: Literal["quantitative", "ordinal", "nominal", "temporal"]


class ChartRow(Strict):
    """Generic mark. x is always set; y is the measure; series splits marks."""

    x: str | float | int
    x2: float | None = Field(None, description="Upper edge for histogram bins")
    y: float | int | None
    series: str | None = None
    n: int = Field(description="Rows behind this mark. 0 with an empty y: hidden, because too few")
    note: Literal["rest", "partial"] | None = Field(None, description="rest: all smaller groups together. partial: the period is not complete")


Topic = Literal["volume", "total", "trend", "ranking", "composition", "difference", "relationship", "unusual", "spread", "change"]


class ChartSpec(Strict):
    """One finding: a sentence, the figures behind it and how they were made."""

    id: str
    kind: Literal["bar", "histogram", "line", "heatmap"]
    title: str = Field(description="States the finding in words")
    question: str
    x: Axis
    y: Axis
    series_label: str | None = None
    rows: list[ChartRow] = Field(max_length=500)
    denominator: int
    denominator_label: str
    time_range: str | None = None
    suppressed_groups: int = 0
    sampled: bool = False
    caveat: str | None = None
    score: float = Field(description="Rank by support and effect; higher first")
    source_columns: list[str]
    topic: Topic | None = None
    detail: str | None = Field(None, description="A second plain sentence")
    scope: str | None = Field(None, description="Which records were asked for, when not all of them")
    evidence: Literal["good", "thin"] = Field("good", description="thin: too few records to rely on")
    method: str | None = Field(None, description="Technical names and figures, for readers who want them")
    ask: dict[str, Any] | None = Field(None, description="A Question that gives the same chart on other data. None when no question can say it")


class Meaning(Strict):
    """What one column is taken to mean, and whether a person said so."""

    column: str
    label: str
    use: Literal["add_up", "average", "group", "date", "ignore", "hidden"]
    unit: str | None = None
    guessed: bool
    why: str


class AmountFact(Strict):
    """total is set only for numbers that can be added up."""

    column: str
    label: str
    unit: str | None = None
    total: float | None = None
    typical: float = Field(description="Median")
    middle_low: float
    middle_high: float
    records: int


class GapFact(Strict):
    label: str
    share: float = Field(description="Share of records without a usable value")


class AboutView(Strict):
    """What this data is about, from the data and from what people declared."""

    row_meaning: str | None
    row_guessed: bool
    row_why: str
    row_count: int
    column_count: int
    time_label: str | None = None
    time_start: str | None = None
    time_end: str | None = None
    complete_share: float = Field(description="Share of all cells with a usable value or a clear “does not apply”")
    full_columns: int
    gaps: list[GapFact] = Field(default_factory=list, max_length=5, description="The least complete columns")
    amounts: list[AmountFact] = Field(default_factory=list, max_length=6)
    groups: list[str] = Field(default_factory=list, max_length=6, description="Labels of the main categories")
    meanings: list[Meaning] = Field(default_factory=list)
    charts: list[ChartSpec] = Field(default_factory=list, max_length=3)


class InsightsView(Strict):
    row_count: int
    scope: str = Field(description="Which rows the charts describe")
    charts: list[ChartSpec]
    skipped: list[Decision] = Field(default_factory=list)
    association_note: str = "These are patterns in this data. They do not show what causes them."
    about: AboutView | None = Field(None, description="None for results written before this existed")


class SegmentGroup(Strict):
    label: str
    size: int
    share: float
    highlights: list[str]


class SegmentsView(Strict):
    eligible: bool
    reason: str
    method: str | None = None
    row_count: int = 0
    stability: float | None = Field(None, description="Mean adjusted Rand index over resamples")
    fields: list[str] = Field(default_factory=list)
    groups: list[SegmentGroup] = Field(default_factory=list)


class CandidateResult(Strict):
    name: str
    recipe: str = Field(description="baseline, or a model key such as forest")
    fold_scores: list[float]
    mean: float
    std: float
    fit_seconds: float
    status: Literal["selected", "evaluated", "skipped", "failed"]
    note: str | None = None


class SubgroupResult(Strict):
    column: str
    group: str
    n: int
    metric: float | None
    note: str | None = None


class CalibrationBin(Strict):
    predicted: float
    observed: float
    n: int


class Driver(Strict):
    """How much worse the model gets when one field is scrambled."""

    column: str
    share: float = Field(ge=0, le=1, description="Part of the total effect of all fields")


class ClassResult(Strict):
    """For a model with several answers: how each answer fares on held-out rows."""

    label: str
    n: int
    found: float = Field(description="Share of rows with this answer that the model got right")
    right_when_said: float | None = Field(None, description="Share of rows given this answer that really have it")


class GroupResult(Strict):
    label: str
    size: int
    share: float
    highlights: list[str]


class ForecastPoint(Strict):
    start: str = Field(description="First day of the period, as YYYY-MM-DD")
    value: float
    low: float | None = None
    high: float | None = None


class ModelResult(Strict):
    """One trained model, explained for a business reader. `details` in the other fields are for specialists."""

    recipe: str
    name: str
    technical_name: str
    how_it_works: str
    status: Literal["ready", "not_better", "failed", "skipped"] = Field(description="Only a ready model can be downloaded")
    recommended: bool = False
    headline: str = Field(description="How good it is, in everyday words")
    comparison: str | None = Field(None, description="What you would get without a model")
    why: str | None = Field(None, description="Why it is, or is not, recommended")
    weak_spots: list[str] = Field(default_factory=list)
    avoid_when: list[str] = Field(default_factory=list)
    drivers: list[Driver] = Field(default_factory=list)
    score: float | None = None
    baseline_score: float | None = None
    interval: list[float] | None = None
    fold_mean: float | None = None
    fold_std: float | None = None
    fit_seconds: float = 0
    metrics: dict[str, float] = Field(default_factory=dict)
    threshold: float | None = None
    confusion: dict[Literal["tp", "fp", "fn", "tn"], int] | None = None
    calibration: list[CalibrationBin] = Field(default_factory=list)
    residual_quantiles: dict[str, float] = Field(default_factory=dict)
    subgroups: list[SubgroupResult] = Field(default_factory=list)
    classes: list[ClassResult] = Field(default_factory=list)
    groups: list[GroupResult] = Field(default_factory=list)
    forecast: list[ForecastPoint] = Field(default_factory=list)
    backtest: list[ForecastPoint] = Field(default_factory=list, description="What it would have said about the held-out periods")
    file_name: str | None = Field(None, description="The download, once it passed its checks")
    has_onnx: bool = False
    holds_records: bool = Field(False, description="The file contains scaled past records, so it needs row-level access")
    note: str | None = None


class ModelView(Strict):
    outcome: Literal["qualified", "not_qualified", "ineligible"]
    outcome_reason: str
    title: str | None = None
    models: list[ModelResult] = Field(default_factory=list, description="Every model the person asked for, best first")
    history: list[ForecastPoint] = Field(default_factory=list, description="Forecasts only: past values, oldest first")
    period: Period | None = None
    aggregate: Aggregate | None = None
    task: TaskType | None = None
    prediction_unit: str | None = None
    target: str | None = None
    positive_label: str | None = None
    metric: str | None = Field(None, examples=["PR-AUC", "MAE"])
    metric_direction: Literal["higher", "lower"] | None = None
    metric_unit: str | None = None
    promotion_margin: float | None = None
    split_description: str | None = None
    train_rows: int = 0
    holdout_rows: int = 0
    unlabeled_rows: int = 0
    gap_rows: int = Field(0, description="Rows left out between training and holdout so late labels cannot leak")
    unresolved_rows: int = Field(0, description="Rows whose outcome is neither yes nor no yet, such as pending")
    unusable_rows: int = Field(0, description="Labeled rows left out for another stated reason, such as no prediction time")
    prevalence_train: float | None = None
    prevalence_holdout: float | None = None
    candidates: list[CandidateResult] = Field(default_factory=list)
    holdout_metrics: dict[str, float] = Field(default_factory=dict)
    baseline_holdout_metrics: dict[str, float] = Field(default_factory=dict)
    holdout_interval: list[float] | None = Field(None, description="95% bootstrap interval for the metric")
    threshold: float | None = None
    threshold_rule: str | None = None
    confusion: dict[Literal["tp", "fp", "fn", "tn"], int] | None = None
    calibration: list[CalibrationBin] = Field(default_factory=list)
    residual_quantiles: dict[str, float] = Field(default_factory=dict)
    subgroups: list[SubgroupResult] = Field(default_factory=list)
    features_used: list[str] = Field(default_factory=list)
    features_excluded: list[Decision] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    seed: int | None = None
    membership_fingerprints: dict[str, str] = Field(default_factory=dict)
    environment: dict[str, str] = Field(default_factory=dict)


class ParityCase(Strict):
    name: str
    rows: int
    max_abs_difference: float
    decisions_equal: bool
    passed: bool


class PackageCheck(Strict):
    """The finished download, opened in a separate process and compared with the trained model."""

    recipe: str
    name: str
    file_name: str
    passed: bool
    reason: str | None = None
    pickle_cases: list[ParityCase] = Field(default_factory=list)
    onnx_cases: list[ParityCase] = Field(default_factory=list)


class ParityView(Strict):
    passed: bool
    tolerance: float
    runtime: dict[str, str]
    cases: list[ParityCase]
    models: list[PackageCheck] = Field(default_factory=list)


Readiness = Literal["ready", "caution", "not_ready"]


class ModelIdea(Strict):
    """A model that this data could support, worked out from the data itself."""

    id: str = Field(description="Stays the same while the data and the goal stay the same")
    task: TaskType
    title: str
    target: str | None = None
    answers: list[str] = Field(default_factory=list, description="For yes/no goals: the answers one could look for, rarer first")
    why: list[str]
    concerns: list[str] = Field(default_factory=list)
    readiness: Readiness
    rows: int = Field(description="Records, or periods for a forecast, that can be used")
    fields_used: list[str] = Field(default_factory=list)
    fields_left_out: list[Decision] = Field(default_factory=list)
    algorithms: list[str] = Field(default_factory=list, description="Models that make sense for this amount of data")
    contract: PredictionContract


class ModelIdeas(Strict):
    row_count: int
    ideas: list[ModelIdea]
    nothing_fits: str | None = Field(None, description="Set when no idea is ready: what is missing")


class Finding(Strict):
    title: str
    detail: str
    node_id: str
    tone: Literal["good", "attention", "neutral"]


class SummaryView(Strict):
    headline: str
    findings: list[Finding]
    source_rows: int
    analyzed_rows: int
    merged_rows: int
    quarantined_rows: int
    rejected_rows: int
    model_outcome: Literal["qualified", "not_qualified", "ineligible", "not_requested"]
    model_reason: str


class RunLabel(Strict):
    run_id: UUID
    dataset_version_id: UUID
    dataset_name: str
    dataset_version: int
    finished_at: datetime | None


class CountChange(Strict):
    key: str
    label: str
    before: int
    after: int


class ColumnChange(Strict):
    column: str
    before: str
    after: str


class PossibleRename(Strict):
    before: str
    after: str
    reason: str


class ControlTotalChange(Strict):
    column: str
    unit: str | None
    unit_changed: bool = False
    before: str | None
    after: str | None


class GapChange(Strict):
    """Share of values that could not be used, from 0 to 1."""

    column: str
    before: float
    after: float


class ModelChange(Strict):
    metric: str | None
    outcome_before: str | None
    outcome_after: str | None
    score_before: float | None
    score_after: float | None
    note: str


class ComparisonView(Strict):
    baseline: RunLabel
    current: RunLabel
    available: bool
    reason: str | None = None
    attention: list[str] = Field(default_factory=list, description="Changes a person should check first")
    settings_changed: list[str] = Field(default_factory=list)
    columns_added: list[str] = Field(default_factory=list)
    columns_removed: list[str] = Field(default_factory=list)
    columns_retyped: list[ColumnChange] = Field(default_factory=list)
    possible_renames: list[PossibleRename] = Field(default_factory=list)
    counts: list[CountChange] = Field(default_factory=list)
    rows_balanced: bool = True
    totals: list[ControlTotalChange] = Field(default_factory=list)
    gaps: list[GapChange] = Field(default_factory=list)
    model: ModelChange | None = None
    period_before: tuple[str | None, str | None] = (None, None)
    period_after: tuple[str | None, str | None] = (None, None)
    limits: list[str] = Field(default_factory=list)


VIEW_MODELS: dict[str, Any] = {
    "profile": ProfileView, "cleaning": CleaningView, "missingness": MissingnessView, "insights": InsightsView,
    "segments": SegmentsView, "model_report": ModelView, "parity": ParityView, "summary": SummaryView,
}
