"""Which models could this data support? Fixed rules over the real columns; nothing is guessed by a language model.

Runs right after a file is accepted: reads it, profiles it and lists candidate goals with the reasons,
the risks and a complete setup that training can use as it is. Titles are built from the column names.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Callable
from datetime import date
from typing import Any

import polars as pl

from luna_domain import fields
from luna_domain.algorithms import algorithms_for
from luna_domain.contracts import Period, PredictionContract, TaskType, label_key
from luna_domain.graph import InspectParams, ProfileParams
from luna_domain.jobs import JobContext
from luna_domain.receipts import Decision
from luna_domain.views import ColumnProfile, ModelIdea, ModelIdeas, ProfileView

from . import inspect, profile
from .common import _AFTERWARDS, _GENERIC, GROUPING, NUMERIC, TEMPORAL, Table, job, time_column, tokens

MAX_PER_GOAL = 3
MAX_ANSWERS, MIN_NUMBERS, MAX_CHOICES = 20, 20, 50
MIN_PERIODS, FILLED = 24, 0.7
RARE = 0.1
_RESULT = {"churn", "cancel", "default", "defaulted", "fraud", "late", "won", "lost", "win", "converted", "conversion", "approved", "renewed", "renewal", "left",
           "failed", "failure", "repair", "success", "outcome", "result", "status", "attrition", "response", "responded", "readmitted", "passed", "accepted", "rejected", "complaint"} | _AFTERWARDS
_CHOICE = {"category", "type", "reason", "priority", "segment", "grade", "class", "kind", "level", "stage", "tier"}
_QUANTITY = {"amount", "price", "cost", "total", "revenue", "sales", "value", "spend", "salary", "duration", "profit", "quantity", "qty", "units", "demand", "volume", "minutes", "hours", "days", "score"}
_ADDS_UP = {"amount", "cost", "total", "revenue", "sales", "spend", "profit", "quantity", "qty", "units", "demand", "volume", "count", "value", "visits", "orders"}
AHEAD: dict[Period, int] = {"month": 3, "week": 4, "day": 14}


def _phrase(column: str) -> str:
    return " ".join(tokens(column)) or column


def _plural(noun: str) -> str:
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return noun[:-1] + "ies"
    return noun + ("es" if noun.endswith(("s", "x", "ch", "sh")) else "s")


class _Finder:
    def __init__(self, ctx: JobContext, table: Table, view: ProfileView):
        self.ctx, self.table, self.view, self.policy = ctx, table, view, ctx.policy
        self.rows = view.row_count
        self.columns = {c.name: c for c in view.columns}
        self.clock = time_column(table)
        self.noun = self._noun()
        self.left_out = {name: why for name, c in self.columns.items() if (why := self._unusable(c))}
        self.ideas: list[ModelIdea] = []

    # --- reading the columns ------------------------------------------------------------

    def _noun(self) -> str:
        """What one row is, from a column that identifies each one, such as invoice_id. Otherwise just "record"."""
        for c in self.view.columns:
            words = tokens(c.name)
            unique = c.logical_type == "identifier" and c.distinct_count >= 0.9 * self.rows
            named = len(words) > 1 and words[-1] in ("id", "number", "no", "code", "key", "ref")
            if unique and named and words[0] not in ("event", "row", "record", "transaction", "line", "source"):
                return " ".join(words[:-1])
        return "record"

    def _unusable(self, c: ColumnProfile) -> tuple[str, str] | None:
        if c.sensitivity != "none":
            return "IDEA-001", "It looks personal or sensitive."
        if c.logical_type == "identifier":
            return "IDEA-001", "It identifies records and says nothing about new ones."
        if c.logical_type not in (*NUMERIC, *GROUPING, *TEMPORAL):
            return "IDEA-001", "It holds free text."
        gaps = c.null_count + c.invalid_count + c.ambiguous_date_count
        if gaps > self.policy.max_missing_fraction * self.rows:
            return "IDEA-002", f"{gaps / max(self.rows, 1):.0%} of its values are missing or unreadable."
        if c.distinct_count < 2:
            return "IDEA-002", "It always has the same value."
        if c.logical_type in GROUPING and c.distinct_count > MAX_CHOICES:
            return "IDEA-002", f"It has {c.distinct_count:,} different values, too many to learn from."
        return None

    def _group(self) -> str | None:
        """Several rows about the same customer, machine or shop must stay together when testing."""
        many = [c for c in self.view.columns if "group" in c.candidate_roles and c.name not in self.ctx.data_contract.units]
        return max(many, key=lambda c: (self.rows / max(c.distinct_count, 1) >= 1.5, c.distinct_count)).name if many else None

    def inputs_for(self, target: str | None) -> tuple[list[str], list[Decision]]:
        """Columns that may be used to predict `target`, and why the others may not."""
        used, out = [], []
        about = set(tokens(target or "")) - _GENERIC
        for name in self.columns:
            if name == target:
                continue
            words = set(tokens(name))
            if name in self.left_out:
                rule, why = self.left_out[name]
            elif target and words & _AFTERWARDS:
                rule, why = "IDEA-003", "The name suggests it is filled in after the outcome is known."
            elif target and words & about:
                rule, why = "IDEA-003", "The name is close to the goal, so it may give the answer away."
            else:
                used.append(name)
                continue
            out.append(Decision(rule_id=rule, subject=name, outcome="left out", reason=why))
        return used, out

    # --- building an idea ---------------------------------------------------------------

    def add(self, task: TaskType, title: str, target: str | None, rows: int, ready: str, why: list[str], concerns: list[str], contract: dict[str, Any],
            used: list[str], left_out: list[Decision], answers: list[str] | None = None) -> None:
        key = json.dumps([task, target, contract.get("period"), contract.get("aggregate")])
        try:
            full = PredictionContract(task=task, title=title, prediction_unit=f"one {self.noun}"[:120], target_column=target, **contract)
        except ValueError:  # a name too long for the setup, for example
            return
        algorithms = [a for a in algorithms_for(task) if self._sensible(a, task, rows, len(used))]
        self.ideas.append(ModelIdea(
            id=hashlib.sha256(key.encode()).hexdigest()[:12], task=task, title=title, target=target, answers=answers or [], why=why, concerns=concerns,
            readiness=ready, rows=rows, fields_used=used, fields_left_out=left_out, algorithms=algorithms, contract=full))

    @staticmethod
    def _sensible(algorithm: str, task: TaskType, rows: int, fields_used: int) -> bool:
        if algorithm == "neural":
            return rows >= (150 if task is TaskType.FORECAST else 1000)
        if algorithm == "boosting":
            return rows >= (60 if task is TaskType.FORECAST else 500)
        return algorithm != "neighbors" or (rows <= 50_000 and fields_used <= 30)

    def _outcome(self, task: TaskType, target: str, title: str, rows: int, smallest: int | None, why: list[str], extra: dict[str, Any],
                 concerns: list[str], answers: list[str] | None = None) -> None:
        used, left = self.inputs_for(target)
        clock = self.clock if self.clock != target and self.clock in used else None
        group = self._group()
        needed, minority = self.policy.min_labeled_rows, self.policy.min_minority_rows
        ready = "caution" if concerns else "ready"
        if not used:
            concerns, ready = [*concerns, "No other column can be used to work it out."], "not_ready"
        if rows < needed:
            concerns, ready = [*concerns, f"Only {rows:,} records have a known answer. At least {needed} are needed."], "not_ready"
        elif smallest is not None and smallest < minority:
            concerns, ready = [*concerns, f"The rarest answer appears only {smallest:,} times. At least {minority} are needed."], "not_ready"
        elif rows < 2 * needed:
            concerns, ready = [*concerns, "There are few records, so the result will be uncertain."], "caution"
        if not clock:
            concerns = [*concerns, "There is no usable date, so the test cannot show how well future records are predicted."]
        suspects = [d.subject for d in left if d.rule_id == "IDEA-003"]
        if suspects:
            why = [*why, "Left out because they may be known only afterwards: " + ", ".join(suspects[:5]) + ("…" if len(suspects) > 5 else "") + "."]
        why = [*why, f"{len(used)} other {'columns' if len(used) != 1 else 'column'} can be used to work it out."]
        contract = extra | {"prediction_time_column": clock, "group_column": group, "feature_columns": used}
        if used:
            self.add(task, title, target, rows, ready, why, concerns, contract, used, left, answers)

    # --- goals ----------------------------------------------------------------------------

    def _ranked(self, names: list[str], words: set[str]) -> list[str]:
        order = list(self.columns)
        return sorted(names, key=lambda n: (not words & set(tokens(n)), self.columns[n].logical_type != "boolean", order.index(n)))[:MAX_PER_GOAL]

    def _counts(self, name: str) -> list[tuple[str, int]]:
        """Each answer as it is most often written, most common first."""
        spelled: dict[str, dict[str, int]] = {}
        for text, count in self.table.counts(name).iter_rows():
            value, status = fields.parse_category(text)
            if status == fields.OK and value is not None:
                same = spelled.setdefault(label_key(value), {})
                same[value] = same.get(value, 0) + count
        return sorted(((min(s, key=lambda t: (-s[t], t)), sum(s.values())) for s in spelled.values()), key=lambda x: (-x[1], x[0]))

    def yes_or_no(self) -> None:
        names = [n for n, c in self.columns.items() if n not in self.left_out and c.logical_type in (*GROUPING, "integer") and c.distinct_count == 2]
        for name in self._ranked(names, _RESULT):
            counts = self._counts(name)
            if len(counts) != 2:
                continue
            truth = [text for text, _ in counts if text.casefold() in fields.TRUE_TOKENS]
            rarer = counts[1][0]
            positive = truth[0] if len(truth) == 1 else rarer
            total, smallest = counts[0][1] + counts[1][1], counts[1][1]
            words, share = _phrase(name), dict(counts)[positive] / total
            verb = words.endswith("ed") and " " not in words and len(truth) == 1
            title = f"Predict which {_plural(self.noun)} get {words}" if verb else (
                f"Predict {words} for each {self.noun}: yes or no" if len(truth) == 1 else f"Predict whether {words} is “{counts[0][0]}” or “{counts[1][0]}”")
            concerns = [f"“{rarer}” is rare: {smallest / total:.1%} of records. Expect more false alarms or misses."] if smallest / total < RARE else []
            self._outcome(TaskType.BINARY, name, title[:200], total, smallest, [f"{total:,} records have a known answer; “{positive}” is {share:.0%} of them."],
                          {"positive_label": positive}, concerns, answers=[positive, next(t for t, _ in counts if t != positive)])

    def one_of_several(self) -> None:
        names = [n for n, c in self.columns.items() if n not in self.left_out and c.logical_type == "category" and 3 <= c.distinct_count <= MAX_ANSWERS]
        for name in self._ranked(names, _RESULT | _CHOICE):
            counts = self._counts(name)
            kept = [(t, n) for t, n in counts if n >= self.policy.min_minority_rows]
            total = sum(n for _, n in kept)
            if len(kept) < 2 and sum(n for _, n in counts) >= self.policy.min_labeled_rows:
                continue
            rare = len(counts) - len(kept)
            concerns = [f"{rare} rare {'answers have' if rare != 1 else 'answer has'} too few records to learn, so the model never gives {'them' if rare != 1 else 'it'}."] if rare else []
            if kept and kept[0][1] > 0.8 * total:
                concerns.append(f"“{kept[0][0]}” is {kept[0][1] / total:.0%} of the records, so the others are hard to learn.")
            self._outcome(TaskType.MULTICLASS, name, f"Predict the {_phrase(name)} of each {self.noun}"[:200], total, min((n for _, n in kept), default=0),
                          [f"{len(kept)} answers have enough examples; the most common, “{counts[0][0]}”, is {counts[0][1] / max(sum(n for _, n in counts), 1):.0%} of the records."], {}, concerns)

    def a_number(self) -> None:
        names = [n for n, c in self.columns.items() if n not in self.left_out and c.logical_type in NUMERIC and c.distinct_count >= MIN_NUMBERS]
        for name in self._ranked(names, _QUANTITY):
            c = self.columns[name]
            total = int((self.table.status(name) == fields.OK).sum())
            unit = f" {self.ctx.data_contract.units[name]}" if name in self.ctx.data_contract.units else ""
            self._outcome(TaskType.REGRESSION, name, f"Predict the {_phrase(name)} of each {self.noun}"[:200], total, None,
                          [f"{total:,} records have a value, from {c.minimum}{unit} to {c.maximum}{unit}, typically {c.median:,.4g}{unit}." if c.median is not None else f"{total:,} records have a value."], {}, [])

    def over_time(self) -> None:
        if self.clock is None:
            return
        days = self.table.typed(self.clock).cast(pl.Date)
        known = days.drop_nulls()
        span = _period(known, self.policy.min_group_size)
        if span is None:
            return
        period, count, filled, thin = span
        quantities = [n for n, c in self.columns.items() if n not in self.left_out and c.logical_type in NUMERIC and c.distinct_count >= MIN_NUMBERS and set(tokens(n)) & _QUANTITY]
        goals: list[tuple[str | None, str, str]] = [
            (n, "sum" if set(tokens(n)) & _ADDS_UP else "average", f"Forecast {'total' if set(tokens(n)) & _ADDS_UP else 'average'} {_phrase(n).removeprefix('total ')} per {period}") for n in self._ranked(quantities, _ADDS_UP)[: MAX_PER_GOAL - 1]]
        if known.dt.truncate(_EVERY[period]).value_counts()["count"].n_unique() > 1:  # a fixed number of rows per period says nothing
            goals.append((None, "count", f"Forecast the number of {_plural(self.noun)} per {period}"))
        ahead = min(AHEAD[period], max(count // 8, 1))
        concerns = []
        season = {"day": 7, "week": 52, "month": 12}[period]
        if count < 2 * season:
            concerns.append(f"{count} {period}s are too few to learn a yearly pattern.")
        if filled < 1:
            concerns.append(f"{1 - filled:.0%} of the {period}s have no records and count as zero.")
        if thin:
            concerns.append(f"Some {period}s rest on very few records, so past values are shown only to people with row-level access.")
        for target, aggregate, title in goals:
            columns = [self.clock, *([target] if target else [])]
            self.add(TaskType.FORECAST, title[:200], target, count, "ready" if not concerns or (thin and len(concerns) == 1) else "caution",
                     [f"{known.len():,} dated records cover {count} {period}s, from {known.min()} to {known.max()}.", f"It would look {ahead} {period}{'s' if ahead > 1 else ''} ahead."],
                     concerns, {"prediction_time_column": self.clock, "period": period, "periods_ahead": ahead, "aggregate": aggregate}, columns, [])

    def alike_and_unusual(self) -> None:
        used, left = self.inputs_for(None)
        used = [n for n in used if self.columns[n].logical_type in (*NUMERIC, *GROUPING) and (self.columns[n].logical_type in NUMERIC or self.columns[n].distinct_count <= MAX_ANSWERS)]
        numbers = [n for n in used if self.columns[n].logical_type in NUMERIC]
        if len(used) < 2 or not numbers:
            return
        enough = self.rows >= 200
        concerns = [] if enough else [f"There are only {self.rows:,} records. At least 200 are needed."]
        shown = ", ".join(used[:4]) + ("…" if len(used) > 4 else "")
        ready = "ready" if enough else "not_ready"
        nouns = _plural(self.noun)
        checked = "There may be no real groups. If so, you will be told and nothing is offered."
        self.add(TaskType.GROUPS, f"Group similar {nouns}", None, self.rows, ready, [f"{len(used)} columns describe each {self.noun}: {shown}."], [*concerns, checked], {"feature_columns": used}, used, left)
        self.add(TaskType.UNUSUAL, f"Find unusual {nouns}", None, self.rows, ready, [f"{len(used)} columns can be compared across {self.rows:,} records: {shown}."],
                 [*concerns, "Unusual does not mean wrong. A person should look at what it finds."], {"feature_columns": used}, used, left)

    def run(self) -> ModelIdeas:
        steps: list[Callable[[], None]] = [self.yes_or_no, self.one_of_several, self.a_number, self.over_time, self.alike_and_unusual]
        for step in steps:
            step()
        order = {"ready": 0, "caution": 1, "not_ready": 2}
        self.ideas.sort(key=lambda i: order[i.readiness])  # stable: goals keep their order within each level
        usable = [i for i in self.ideas if i.readiness != "not_ready"]
        why = None
        if not self.ideas:
            why = "No column can serve as a goal: they identify records, hold free text, look personal, are mostly empty or never change."
        elif not usable:
            why = "The data points in the right direction, but there is not enough of it yet. See what each idea still needs."
        return ModelIdeas(row_count=self.rows, ideas=self.ideas, nothing_fits=why)


_EVERY = {"day": "1d", "week": "1w", "month": "1mo"}


def _period(days: pl.Series, smallest: int) -> tuple[Period, int, float, bool] | None:
    """The longest period that still gives enough history: (period, how many, share with records, whether some are thin)."""
    if days.is_empty():
        return None
    first, last = days.min(), days.max()
    assert isinstance(first, date)
    assert isinstance(last, date)
    lengths: list[tuple[Period, int]] = [("month", (last.year - first.year) * 12 + last.month - first.month + 1), ("week", (last - first).days // 7 + 1), ("day", (last - first).days + 1)]
    for period, count in lengths:
        if count < MIN_PERIODS:
            continue
        sizes = days.dt.truncate(_EVERY[period]).value_counts()["count"]
        filled = min(sizes.len() / count, 1.0)
        return (period, count, filled, bool(sizes.min() < smallest)) if filled >= FILLED else None  # shorter periods would be emptier still
    return None


@job
def run(ctx: JobContext) -> ModelIdeas:
    ctx.progress(0.05, "reading_file")
    folders = {name: ctx.out_dir / name for name in ("inspect", "profile")}
    for folder in folders.values():
        folder.mkdir(parents=True)
    inspect.run(dataclasses.replace(ctx, params=InspectParams().model_dump(mode="json"), out_dir=folders["inspect"], progress=_quiet))
    ctx.progress(0.5, "measuring_columns")
    later = dataclasses.replace(ctx, inputs={"table": [folders["inspect"] / "table.parquet"]}, params=ProfileParams().model_dump(mode="json"), out_dir=folders["profile"], progress=_quiet)
    profile.run(later)
    view = ProfileView.model_validate_json((folders["profile"] / "profile.json").read_text(encoding="utf-8"))
    ctx.progress(0.9, "finding_goals")
    return _Finder(ctx, Table(later), view).run()


def _quiet(_fraction: float, _code: str) -> None:
    return None
