"""What Luna may remember: which facts, in what shape, for how long.

Everything stored passes one of the strict models below. What is saved from runs holds rule codes, counts, shares, stage
kinds and column names of the run's own file; it has no field for a cell value, a category label, a reason someone typed
or a file name. Only a note holds free text. It is short, checked by `note_problem`, and never shown to the planner.
Pure functions only: no database, clock, network or model.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, TypeAdapter

from .contracts import DataContract, DateOrder, PredictionContract, Strict, TaskType
from .graph import REGISTRY
from .planning import FieldHint, LogicalType, MemoryHint
from .receipts import Decision, Receipt
from .views import ComparisonView, ModelView, ProfileView

PROJECT_CAP, TENANT_CAP = 200, 2000
MAX_FACTS = 16  # from one run
MAX_COLUMNS = 40  # named in one fact
RECALL_LIMIT = 6
# Cosine similarity of two layout descriptions, set on the labelled pairs in tests/unit/memory/test_retrieval.py
RECALL_THRESHOLD = 0.74
KEEP_PER_CONFIRMATION, MAX_CONFIRMATIONS = timedelta(days=30), 12

# Column names come from a file, so a "name" can be a value when the file has no header row.
_NAME = re.compile(r"[^\W\d_][\w .\-/()%#&:]{0,63}")
_VALUE_LIKE = re.compile(r"@|\d{5,}|\d{1,4}[./-]\d{1,2}[./-]\d{1,4}|https?:|www\.", re.I)


def safe_column(name: str) -> bool:
    """Whether a header looks like a header. One that could be an address, a date, a long number or a sentence is not kept."""
    return bool(_NAME.fullmatch(name)) and not _VALUE_LIKE.search(name) and len(name.split()) <= 6


def _column(name: str) -> str:
    if not safe_column(name):
        raise ValueError("not a plain column name")
    return name


def _stage(kind: str) -> str:
    if kind not in REGISTRY:
        raise ValueError("not a known stage")
    return kind


Column = Annotated[str, AfterValidator(_column)]
Columns = Annotated[list[Column], Field(max_length=MAX_COLUMNS)]
Stage = Annotated[str, AfterValidator(_stage)]
RuleId = Annotated[str, Field(pattern=r"^[A-Z]{2,6}-\d{3}$")]
Share = Annotated[float, Field(ge=0, le=1)]
Score = Annotated[float, Field(ge=-1e15, le=1e15, allow_inf_nan=False)]
ModelOutcome = Literal["qualified", "not_qualified", "ineligible"]
Role = Literal["event_id", "order", "target", "prediction_time", "group", "feature"]

CHECKS: dict[str, str] = {
    "LEAK-002": "{column} almost gave away the outcome on its own, so it was left out of the model.",
    "LEAK-003": "{column} fell after the prediction time and followed the outcome, so it was left out of the model.",
    "LEAK-004": "The model score was almost perfect, so a field may have revealed the outcome.",
    "DUP-002": "Some records shared an event ID but disagreed, so they were held back.",
    "MISS-001": "{column} was missing more often than the limit allows.",
    "STD-008": "Some dates in {column} could be read two ways, so they were left empty.",
}
_ABOUT_A_COLUMN = {rule for rule, text in CHECKS.items() if "{column}" in text}


class TypedColumn(Strict):
    name: Column
    type: LogicalType


class RoleColumn(Strict):
    name: Column
    role: Role


class Retyped(Strict):
    name: Column
    before: LogicalType
    after: LogicalType


class Renamed(Strict):
    before: Column
    after: Column


class SchemaFact(Strict):
    kind: Literal["schema"] = "schema"
    column_count: int = Field(ge=0)
    columns: list[TypedColumn] = Field(max_length=MAX_COLUMNS)


class ContractFact(Strict):
    kind: Literal["contract"] = "contract"
    roles: list[RoleColumn] = Field(max_length=MAX_COLUMNS + 5)
    date_order: dict[Column, DateOrder] = Field(default_factory=dict, max_length=MAX_COLUMNS)
    task: TaskType | None = None


class CheckFact(Strict):
    kind: Literal["check"] = "check"
    rule_id: Literal["LEAK-002", "LEAK-003", "LEAK-004", "DUP-002", "MISS-001", "STD-008"]
    column: Column | None = None
    target: Column | None = Field(None, description="What was being predicted; a leak means nothing for another outcome")
    share: Share | None = Field(None, description="Share of rows affected, to two decimals")


class PlanFact(Strict):
    kind: Literal["plan"] = "plan"
    stages: list[Stage] = Field(max_length=24)
    rules: list[RuleId] = Field(max_length=40, description="Why each stage was chosen or left out")


class OutcomeFact(Strict):
    kind: Literal["outcome"] = "outcome"
    outcome: ModelOutcome
    target: Column | None = None
    metric: Literal["PR-AUC", "MAE"] | None = None
    score: Score | None = None
    baseline: Score | None = None


class ChangeFact(Strict):
    kind: Literal["change"] = "change"
    added: Columns = Field(default_factory=list)
    removed: Columns = Field(default_factory=list)
    retyped: list[Retyped] = Field(default_factory=list, max_length=MAX_COLUMNS)
    renamed: list[Renamed] = Field(default_factory=list, max_length=MAX_COLUMNS)
    gaps: Columns = Field(default_factory=list, description="Columns whose share of missing values moved")
    row_change: float | None = Field(None, ge=-1, le=1e6, description="0.25 is a quarter more rows")
    settings_changed: bool = False


class ReviewFact(Strict):
    kind: Literal["review"] = "review"
    stage: Stage
    decision: Literal["approved", "rejected"]
    rules: list[RuleId] = Field(default_factory=list, max_length=10)


Topic = Literal["meaning", "preference", "decision", "caution"]
TOPICS: dict[str, str] = {
    "meaning": "What something means", "preference": "How we like it done", "decision": "A decision", "caution": "Something to watch",
}
NOTE_CHARS = 300
# Stand-ins are what the assistant sees in place of values, so a note with one would say nothing to anybody else
_STAND_IN = re.compile(r"\b(value|column|file)_\d+\b", re.I)
_LONG_NUMBER = re.compile(r"\d(?:[ .,()/-]?\d){6,}")
# Labels in a file that are also everyday words about data. Finding one in a note gives nothing away.
_EVERYDAY = frozenset({
    "yes", "no", "true", "false", "none", "null", "zero", "blank", "empty", "missing", "unknown", "other", "all", "any", "new", "old", "low", "medium", "high",
    "open", "closed", "active", "inactive", "paid", "unpaid", "day", "week", "month", "quarter", "year", "daily", "weekly", "monthly", "yearly", "total", "count",
})


def note_problem(text: str, values: Iterable[str] = ()) -> str | None:
    """Why a note cannot be kept, or nothing. `values` are cell values and labels that must not appear in it."""
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cn", "Zl", "Zp") for c in text):
        return "Use plain text on one line, without hidden characters."
    if not text.strip() or len(text) > NOTE_CHARS:
        return f"Write between 1 and {NOTE_CHARS} characters."
    if _STAND_IN.search(text):
        return "This contains a stand-in for a value. Say what holds in general, without the value."
    if _VALUE_LIKE.search(text) or _LONG_NUMBER.search(text):
        return "This looks like it contains an address, a date, a link or a long number. Leave it out."
    said = f" {_plain(text)} "
    for value in values:
        plain = _plain(str(value))
        if len(plain) >= 3 and plain not in _EVERYDAY and f" {plain} " in said:
            return "This quotes a value from the data. Describe the rule without the value."
    return None


def profile_values(profile: ProfileView) -> list[str]:
    """The labels of a file that a profile shows people. A note about the file must not repeat them."""
    return [v.value for c in profile.columns for v in c.top_values]


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def _note(text: str) -> str:
    text = text.strip()
    problem = note_problem(text)
    if problem:
        raise ValueError(problem)
    return text


NoteText = Annotated[str, AfterValidator(_note)]


class NoteFact(Strict):
    """Something a person said, or Luna worked out with them, that is worth knowing next time."""

    kind: Literal["note"] = "note"
    topic: Topic
    text: NoteText = Field(description="One short sentence that holds in general. No values from the data")
    why: NoteText = Field(description="Why this matters later")


Fact = Annotated[
    SchemaFact | ContractFact | CheckFact | PlanFact | OutcomeFact | ChangeFact | ReviewFact | NoteFact, Field(discriminator="kind")]
FACT: TypeAdapter[Any] = TypeAdapter(Fact)
KINDS = ("contract", "check", "outcome", "review", "change", "plan", "schema")  # most useful to a new plan first
_PER_KIND = {"check": 3}

WHY: dict[str, str] = {
    "schema": "Saved so Luna recognizes the same file layout next time.",
    "contract": "Saved because someone declared what the columns mean.",
    "check": "Saved because a check found a problem here.",
    "plan": "Saved to show which stages were used and why.",
    "outcome": "Saved because the model was compared with a baseline.",
    "change": "Saved because this run was compared with an earlier one.",
    "review": "Saved because a person decided on a review.",
}


@dataclass
class RunFacts:
    """The parts of a finished run that facts may be taken from."""

    profile: ProfileView
    data_contract: DataContract
    prediction_contract: PredictionContract | None = None
    receipts: list[Receipt] = field(default_factory=list)
    stages: list[str] = field(default_factory=list)
    plan_decisions: list[Decision] = field(default_factory=list)
    model: ModelView | None = None
    comparison: ComparisonView | None = None
    reviews: list[tuple[str, str]] = field(default_factory=list)  # (stage kind, approved | rejected)


def _names(names: Iterable[str]) -> list[str]:
    return [n for n in names if safe_column(n)][:MAX_COLUMNS]


def _contract(data: DataContract, prediction: PredictionContract | None) -> ContractFact | None:
    pairs: list[tuple[str | None, str]] = [(data.event_id_column, "event_id"), (data.order_column, "order")]
    if prediction:
        pairs += [(prediction.target_column, "target"), (prediction.prediction_time_column, "prediction_time"), (prediction.group_column, "group")]
        pairs += [(name, "feature") for name in _names(prediction.feature_columns)]
    roles = [RoleColumn(name=name, role=role) for name, role in pairs if name and safe_column(name)]  # type: ignore[arg-type]
    dates = {name: data.date_order[name] for name in _names(data.date_order)}
    return ContractFact(roles=roles, date_order=dates, task=prediction.task if prediction else None) if roles or dates else None


def _share(decision: Decision, receipt: Receipt | None) -> float | None:
    facts = decision.facts
    if decision.rule_id == "MISS-001":
        value = facts.get("missing_fraction")
    elif decision.rule_id == "STD-008":
        value = facts["ambiguous_rows"] / facts["rows"] if facts.get("rows") else None
    elif decision.rule_id == "DUP-002" and receipt and receipt.rows and receipt.rows.input:
        value = facts.get("held_back_rows", 0) / receipt.rows.input
    else:
        value = None
    return None if value is None else round(min(max(float(value), 0), 1), 2)


def _checks(run: RunFacts) -> list[CheckFact]:
    columns = {c.name for c in run.profile.columns}
    found: dict[tuple[str, str | None], CheckFact] = {}
    seen = [(d, r) for r in run.receipts for d in r.decisions] + [(d, None) for d in (run.model.features_excluded if run.model else [])]
    for decision, receipt in seen:
        about = decision.rule_id in _ABOUT_A_COLUMN
        if decision.rule_id not in CHECKS or (about and (decision.subject not in columns or not safe_column(decision.subject))):
            continue
        column = decision.subject if about else None
        predicted = run.model.target if run.model and decision.rule_id.startswith("LEAK-") else None
        found.setdefault((decision.rule_id, column), CheckFact(rule_id=decision.rule_id, column=column, share=_share(decision, receipt),  # type: ignore[arg-type]
                                                               target=predicted if predicted and safe_column(predicted) else None))
    order = list(CHECKS)
    return sorted(found.values(), key=lambda f: (order.index(f.rule_id), -(f.share or 0), f.column or ""))


def _change(view: ComparisonView | None) -> ChangeFact | None:
    if view is None or not view.available:
        return None
    rows = next((c for c in view.counts if c.key == "source_rows"), None)
    fact = ChangeFact(
        added=_names(view.columns_added), removed=_names(view.columns_removed), gaps=_names(g.column for g in view.gaps),
        retyped=[Retyped(name=c.column, before=c.before, after=c.after) for c in view.columns_retyped if safe_column(c.column)][:MAX_COLUMNS],  # type: ignore[arg-type]
        renamed=[Renamed(before=r.before, after=r.after) for r in view.possible_renames if safe_column(r.before) and safe_column(r.after)][:MAX_COLUMNS],
        row_change=round((rows.after - rows.before) / rows.before, 2) if rows and rows.before else None,
        settings_changed=bool(view.settings_changed),
    )
    return fact


def select(run: RunFacts) -> list[Any]:
    """The facts worth keeping, in a fixed order. The same run always gives the same list."""
    profile, facts = run.profile, []
    contract = _contract(run.data_contract, run.prediction_contract)
    if contract:
        facts.append(contract)
    if run.model:
        ours = run.model.metric in ("PR-AUC", "MAE")
        facts.append(OutcomeFact(
            outcome=run.model.outcome, metric=run.model.metric if ours else None,  # type: ignore[arg-type]
            target=run.model.target if run.model.target and safe_column(run.model.target) else None,
            score=_round(next(iter(run.model.holdout_metrics.values()), None)) if ours else None,
            baseline=_round(next(iter(run.model.baseline_holdout_metrics.values()), None)) if ours else None))
    decided = sorted({(kind, decision) for kind, decision in run.reviews if kind in REGISTRY and decision in ("approved", "rejected")})
    facts += [ReviewFact(stage=kind, decision=decision, rules=sorted({  # type: ignore[arg-type]
        d.rule_id for r in run.receipts if r.node_kind == kind for d in r.decisions if d.outcome == "review"})[:10]) for kind, decision in decided[:4]]
    change = _change(run.comparison)
    if change:
        facts.append(change)
    rules = list(dict.fromkeys(d.rule_id for d in run.plan_decisions if d.rule_id.startswith("PLAN-") and "memory" not in d.facts))
    facts.append(PlanFact(stages=[k for k in run.stages if k in REGISTRY][:24], rules=rules[:40]))
    facts.append(SchemaFact(column_count=profile.column_count, columns=[
        TypedColumn(name=c.name, type=c.logical_type) for c in profile.columns if safe_column(c.name)][:MAX_COLUMNS]))
    return facts + _checks(run)[:MAX_FACTS - len(facts)]


def _round(value: float | None) -> float | None:
    return None if value is None else float(f"{value:.4g}")


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def key(fingerprint: str, fact: Any) -> str:
    """What the fact is about. A project keeps one memory per key."""
    if fact.kind == "note":
        return _digest("note", _plain(fact.text))
    about = {"check": lambda: [fact.rule_id, fact.column, fact.target], "review": lambda: fact.stage, "outcome": lambda: fact.target}.get(fact.kind, lambda: None)()
    return _digest(fingerprint, fact.kind, about)


def claim(fact: Any) -> str:
    """What the fact says, without measurements that move on every run. The same claim again strengthens the memory; another replaces it."""
    return _digest(fact.model_dump(mode="json", exclude={"share", "score", "baseline"}))


# --- words ------------------------------------------------------------------------------------

_ROLE_WORDS = {"event_id": "Event ID", "order": "Order", "target": "Outcome", "prediction_time": "Prediction time", "group": "Group"}
_OUTCOME_WORDS = {"qualified": "The model beat the baseline", "not_qualified": "The model did not beat the baseline", "ineligible": "A model could not be trained"}


def _quoted(names: Sequence[str]) -> str:
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return ", ".join(f"“{n}”" for n in names[:5]) + more


def summary(fact: Any) -> str:
    """One plain sentence or two, built only from fixed text, codes, counts and column names."""
    if isinstance(fact, SchemaFact):
        return f"A file with {fact.column_count} columns: {_quoted([c.name for c in fact.columns])}."
    if isinstance(fact, ContractFact):
        parts = [f"{_ROLE_WORDS[r.role]}: “{r.name}”" for r in fact.roles if r.role != "feature"]
        parts += [f"“{n}” is {o.replace('_', ' ')}" for n, o in list(fact.date_order.items())[:5]]
        features = [r.name for r in fact.roles if r.role == "feature"]
        return "Declared for this layout. " + ". ".join([*parts, *([f"Fields known in time: {_quoted(features)}"] if features else [])]) + "."
    if isinstance(fact, CheckFact):
        text = CHECKS[fact.rule_id].format(column=f"“{fact.column}”") + (f" The model was predicting “{fact.target}”." if fact.target else "")
        return text + (f" It affected {fact.share:.0%} of rows." if fact.share else "")
    if isinstance(fact, PlanFact):
        return "Stages used: " + ", ".join(REGISTRY[k].title for k in fact.stages) + "."
    if isinstance(fact, OutcomeFact):
        about = f" for “{fact.target}”" if fact.target else ""
        scores = f" ({fact.metric} {fact.score:g} against {fact.baseline:g})" if fact.score is not None and fact.baseline is not None else ""
        return f"{_OUTCOME_WORDS[fact.outcome]}{about}{scores}."
    if isinstance(fact, ReviewFact):
        return f"A reviewer {fact.decision} the stage “{REGISTRY[fact.stage].title}”."
    if isinstance(fact, NoteFact):
        return fact.text
    bits = [f"{word} {_quoted(names)}" for word, names in (
        ("new:", fact.added), ("gone:", fact.removed), ("read as another type:", [c.name for c in fact.retyped]), ("more or fewer gaps in", fact.gaps)) if names]
    if fact.row_change:
        bits.append(f"{abs(fact.row_change):.0%} {'more' if fact.row_change > 0 else 'fewer'} rows")
    if fact.settings_changed:
        bits.append("other settings")
    return "Compared with the earlier run: " + ("; ".join(bits) if bits else "nothing important changed") + "."


def _words(name: str) -> str:
    return " ".join(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").replace("-", " ").lower().split())


def layout(columns: Iterable[tuple[str, str]]) -> str:
    """The text that is embedded, for storing and for searching alike: column names and types in alphabetical order.
    It leaves out what was declared, because recall matters most when a new run declares nothing yet."""
    return ", ".join(sorted(f"{_words(name)} {kind}" for name, kind in columns if safe_column(name)))[:900]


def profile_layout(profile: ProfileView) -> str:
    return layout((c.name, c.logical_type) for c in profile.columns)


def embed_text(fact: Any, layout: str, correction: str | None = None) -> str:
    """What a memory is searched by. File layouts are compared with layouts; everything else is read as a sentence."""
    if correction:
        return correction
    if fact.kind == "note":
        return f"{fact.text} {fact.why}"
    return (layout if fact.kind == "schema" else "") or summary(fact)[:2000]


# --- keeping and recalling ----------------------------------------------------------------------

@dataclass(frozen=True)
class Stored:
    id: str
    project_id: str
    last_seen: datetime
    runs: int
    fingerprint: str = ""
    fact: Any = None
    written: bool = False  # by a person, or by Luna for one


def to_evict(rows: Iterable[Stored], project_cap: int = PROJECT_CAP, tenant_cap: int = TENANT_CAP) -> list[str]:
    """Oldest first, where each run that confirmed a memory (after the first, up to 12) counts as 30 more days.
    What a person wrote or corrected goes last."""
    kept = sorted(rows, key=lambda m: (m.written, m.last_seen + KEEP_PER_CONFIRMATION * min(m.runs - 1, MAX_CONFIRMATIONS), m.id), reverse=True)
    used: dict[str, int] = {}
    gone, total = [], 0
    for memory in kept:
        if used.get(memory.project_id, 0) >= project_cap or total >= tenant_cap:
            gone.append(memory.id)
            continue
        used[memory.project_id] = used.get(memory.project_id, 0) + 1
        total += 1
    return gone


def _urgency(fact: Any) -> tuple[int, str]:
    """Checks in the order of CHECKS, so a field that gave away the outcome comes before a gap."""
    return (list(CHECKS).index(fact.rule_id), fact.column or "") if isinstance(fact, CheckFact) else (0, "")


def rank(rows: Iterable[Stored], scores: Mapping[str, float], fingerprint: str, project_id: str,
         threshold: float = RECALL_THRESHOLD, limit: int = RECALL_LIMIT) -> list[Stored]:
    """The few memories to show Luna: this project first, then the same layout, then the most similar ones."""
    near = [m for m in rows if m.fingerprint == fingerprint or scores.get(m.id, 0) >= threshold]
    near.sort(key=lambda m: (m.project_id != project_id, m.fingerprint != fingerprint, -round(scores.get(m.id, 0), 4),
                             KINDS.index(m.fact.kind), _urgency(m.fact), -m.last_seen.timestamp(), m.id))
    chosen: list[Stored] = []
    per: dict[str, int] = {}
    for memory in near:
        kind = memory.fact.kind
        if per.get(kind, 0) < _PER_KIND.get(kind, 1) and len(chosen) < limit:
            chosen.append(memory)
            per[kind] = per.get(kind, 0) + 1
    return chosen


def named_columns(fact: Any) -> set[str]:
    """Every column name a fact holds, so none of them can leave with a hosted request."""
    if isinstance(fact, SchemaFact):
        return {c.name for c in fact.columns}
    if isinstance(fact, ContractFact):
        return {r.name for r in fact.roles} | set(fact.date_order)
    if isinstance(fact, CheckFact):
        return {name for name in (fact.column, fact.target) if name}
    if isinstance(fact, OutcomeFact):
        return {fact.target} if fact.target else set()
    if isinstance(fact, ChangeFact):
        return {*fact.added, *fact.removed, *fact.gaps, *(c.name for c in fact.retyped), *(n for r in fact.renamed for n in (r.before, r.after))}
    return set()


def hint(ref: str, memory: Stored, aliases: Mapping[str, str], *, same_columns: bool, target: str | None = None) -> MemoryHint | None:
    """The planner's view of a memory: this file's aliases, roles, codes and counts. A column this file lacks is dropped,
    and a memory with nothing left is not shown. What an earlier model showed counts only for a run that predicts the
    same `target`. `aliases` maps a column name to its alias."""
    fact = memory.fact
    spelled: dict[str, list[str]] = {}
    for column, value in aliases.items():
        spelled.setdefault(_words(column), []).append(value)

    def alias(name: str | None) -> str | None:
        if not name or name in aliases:
            return aliases.get(name or "")
        same = spelled.get(_words(name), [])
        return same[0] if len(same) == 1 else None  # two columns read the same way, so neither is assumed

    about_a_model = isinstance(fact, OutcomeFact) or (isinstance(fact, CheckFact) and fact.rule_id.startswith("LEAK-"))
    if about_a_model and (target is None or alias(fact.target) != aliases.get(target)):
        return None
    base = {"id": ref, "kind": fact.kind, "same_columns": same_columns, "runs": memory.runs}
    if isinstance(fact, ContractFact):
        pairs = [(alias(r.name), r.role) for r in fact.roles] + [(alias(n), o) for n, o in fact.date_order.items()]
        roles = [FieldHint(alias=a, kind=role) for a, role in pairs if a]  # type: ignore[arg-type]
        return MemoryHint(**base, fields=roles, task=fact.task) if roles else None
    if isinstance(fact, CheckFact):
        found = alias(fact.column)
        if fact.column and not found:
            return None
        return MemoryHint(**base, rule_id=fact.rule_id, fields=[FieldHint(alias=found, kind="subject")] if found else [])
    if isinstance(fact, OutcomeFact):
        return MemoryHint(**base, outcome=fact.outcome)
    if isinstance(fact, ReviewFact):
        return MemoryHint(**base, stages=[fact.stage])
    if isinstance(fact, PlanFact):
        return MemoryHint(**base, stages=fact.stages)
    return MemoryHint(**base)
