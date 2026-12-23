"""Answers one question about a cleaned table with one chart and plain sentences.

Findings, the explorer and dashboards all come through `Board.answer`, so what may be shown and how
it is worded are decided once. Private columns, the outcome and small groups never leave here.
Groups below the smallest size are folded into “All others”, or hidden when they are periods. Which
records a question is about is decided in `query`, and what may be shown in `small_groups`.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import polars as pl

from luna_domain.asked import digest
from luna_domain.contracts import WITH_OUTCOME, ColumnMeaning
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.questions import Group, Measure, Question
from luna_domain.views import Axis, ChartRow, ChartSpec, Meaning

from . import small_groups
from .common import (
    GROUPING,
    NUMERIC,
    TEMPORAL,
    Table,
    period_label,
    period_unit,
    plural,
    post_outcome,
    time_column,
    tokens,
)
from .drawing import Drawing
from .query import INTERVAL, SPOKEN, choose

NAMED_GROUPS = 11
LINES = 4
MIN_VALUES = 30  # below this a pattern may be chance
MIN_EFFECT = 0.01  # share of rank variation a grouping must explain
FEW_VALUES = 6  # a number with no more different values than this is compared value by value
MOST_BARS = 60
MOST_POINTS = 200
WORDS = {"count": "Records", "sum": "Total", "average": "Average", "median": "Typical"}

_ADDS_UP = {"amount", "amt", "total", "revenue", "sales", "turnover", "cost", "costs", "spend", "spent", "expense", "expenses", "income", "profit",
            "quantity", "qty", "units", "sold", "hours", "minutes", "paid", "fee", "fees", "tax", "vat", "freight", "shipping", "refund",
            "refunds", "orders", "visits", "clicks", "views", "calls", "count", "volume", "produced", "downtime"}
_LEVEL = {"price", "rate", "ratio", "percent", "percentage", "pct", "share", "score", "rating", "age", "temperature", "temp", "average", "avg", "mean",
          "median", "days", "duration", "margin", "weight", "height", "length", "width", "depth", "balance", "index", "per", "level", "speed",
          "prior", "previous", "cumulative", "running", "remaining", "current", "outstanding", "pressure", "humidity", "distance", "size", "salary", "stock", "discount", "latitude", "longitude", "lat", "lon", "lng"}
_CALENDAR = {"year", "month", "quarter", "week", "weekday", "day", "hour"}
_UNIT = {"usd": "USD", "eur": "EUR", "gbp": "GBP", "inr": "INR", "jpy": "JPY", "cad": "CAD", "aud": "AUD", "chf": "CHF", "pct": "%", "percent": "%",
         "percentage": "%", "kg": "kg", "km": "km", "kwh": "kWh", "days": "days", "hours": "hours", "minutes": "minutes"}
_TECHNICAL = {"ingested", "loaded", "inserted", "imported", "extracted", "synced", "created", "updated", "modified", "received", "recorded"}
_CAPITALS = {"id", "po", "vat", "sku", "url", "api", "ip", "hr", "kpi", "gst"}
_SHORT = {"qty": "quantity", "amt": "amount", "pct": "percentage", "avg": "average", "num": "number", "cust": "customer"}


# ---------------------------------------------------------------- words


def show(value: float) -> str:
    """A number as people say it: 1.24 million, 5,861, 23.4. Exact figures are in the table."""
    size = abs(value)
    sign = "−" if value < 0 else ""
    if size >= 1e15:
        return f"{sign}{size / 1e12:,.0f} trillion" if size < 1e21 else f"{value:.2e}".replace("-", "−")
    for unit, word in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if size >= unit * 0.9995:
            return f"{sign}{_digits(size / unit)} {word}"
    return sign + _digits(size)


def _digits(size: float) -> str:
    if size >= 1000 or float(size).is_integer():
        return f"{size:,.0f}"
    if size >= 100:
        return f"{size:.1f}".removesuffix(".0")
    if size < 1e-6:
        return f"{size:.1e}"
    text = f"{size:.{max(0, 2 - math.floor(math.log10(size)))}f}"
    return text.rstrip("0").rstrip(".")


def share(part: float, whole: float) -> str:
    value = 100 * part / whole
    if 0 < value < 1:
        return "less than 1%"
    return "more than 99%" if 99 < value < 100 else f"{value:.0f}%"


def label_of(name: str) -> str:
    """“invoice_amount_usd” -> “Invoice amount”. Only spelling: no meaning is added."""
    words = tokens(name)
    if len(words) > 1 and words[-1] in _UNIT:  # the unit is shown beside the numbers
        words = words[:-1]
    text = " ".join(w.upper() if w in _CAPITALS else _SHORT.get(w, w) for w in words) or name
    return text[:1].upper() + text[1:]


def lower(label: str) -> str:
    """For use inside a sentence. Abbreviations such as VAT keep their capitals."""
    first = label.split(" ", 1)[0]
    return label if len(first) > 1 and first.isupper() else label[:1].lower() + label[1:]


def meaning_of(name: str, kind: str, said: ColumnMeaning | None, unit: str | None, hidden: str | None, floats: pl.Series | None = None) -> Meaning:
    """What a person declared, or a guess from the name that says it is one."""
    words = set(tokens(name))
    label = (said.label if said else None) or label_of(name)
    guessed_unit = next((u for w, u in _UNIT.items() if w in words), None) if kind in NUMERIC else None
    base: dict[str, Any] = {"column": name, "label": label, "unit": unit or guessed_unit}
    if hidden:
        return Meaning(**base, use="hidden", guessed=False, why=hidden)
    if said and said.use and kind in (*NUMERIC, *GROUPING):
        use = said.use if kind in NUMERIC or said.use == "ignore" else "group"
        return Meaning(**base, use=use, guessed=False, why="Someone in your organization said so.")
    if kind in TEMPORAL:
        return Meaning(**base, use="date", guessed=False, why="Holds dates.")
    if kind in GROUPING:
        return Meaning(**base, use="group", guessed=False, why="Holds a limited set of values.")
    if kind not in NUMERIC:
        return Meaning(**base, use="ignore", guessed=False, why="Holds nothing that can be shown.")
    if kind == "integer" and words & _CALENDAR and floats is not None and floats.drop_nulls().n_unique() <= 60:
        return Meaning(**base, use="group", guessed=True, why="The name suggests a part of the calendar, not a quantity.")
    if words & _LEVEL or base["unit"] == "%":
        return Meaning(**base, use="average", guessed=True, why="The name suggests a level or a rate, so it is averaged and never added up.")
    if words & _ADDS_UP:
        return Meaning(**base, use="add_up", guessed=True, why="The name suggests a quantity that can be added up.")
    return Meaning(**base, use="average", guessed=True, why="The name does not say whether adding it up makes sense, so it is only averaged.")


def nice_step(span: float, bins: int) -> float:
    rough = span / bins
    power = 10.0 ** math.floor(math.log10(rough))
    return next((m * power for m in (1, 2, 2.5, 5, 10) if m * power >= rough * 0.999), 10 * power)


def _refuse(message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message)


# ---------------------------------------------------------------- the board


@dataclass
class Answer:
    chart: ChartSpec
    effect: float  # 0 to 1: how much there is to say
    support: float  # share of the records it rests on
    clear: bool = True  # False: the data shows no pattern here


@dataclass
class _Slice:
    """The records one question is about."""

    keep: pl.Series | None
    rows: int
    scope: str | None
    unit: tuple[str, str] | None = None  # (polars interval, word) for a chart over time


class Board:
    """The columns of one table that may be measured, with their meaning and values."""

    def __init__(self, ctx: JobContext, table: Table):
        self.ctx, self.table = ctx, table
        self.smallest = max(ctx.params.get("min_group_size", 0), ctx.policy.min_group_size)
        data, contract = ctx.data_contract, ctx.prediction_contract
        self.target = contract.target_column if contract and contract.task in WITH_OUTCOME else None
        self.later = [c for c in post_outcome(table) if c != self.target] if self.target else []
        self.meanings: dict[str, Meaning] = {}
        self._values: dict[str, pl.Series] = {}
        self.private: list[str] = []
        for column in table.columns:
            kind = table.type(column)
            hidden = kind in ("identifier", "text") or table.is_private(column)
            blocked = column == self.target or column in self.later
            if hidden and not blocked:
                self.private.append(column)
            integers = table.typed(column) if kind == "integer" and not hidden else None
            why = ("The outcome to predict. It is reported with the model." if column == self.target else
                   "Probably filled in after the outcome is known, so it is left out of the charts." if blocked else
                   "Private, an ID or free text, so its values are never shown." if hidden else None)
            self.meanings[column] = meaning_of(column, kind, data.meanings.get(column), data.units.get(column), why, integers)
        self.numbers = [c for c, m in self.meanings.items() if m.use in ("add_up", "average") and table.type(c) in NUMERIC]
        self.groups = [c for c, m in self.meanings.items() if m.use == "group"]
        self.times = [c for c, m in self.meanings.items() if m.use == "date" and table.typed(c).null_count() < table.height]
        self.time = self._main_date()

    def _main_date(self) -> str | None:
        """When things happened, rather than when a system stored them."""
        contract = self.ctx.prediction_contract
        if contract and contract.prediction_time_column in self.times:
            return contract.prediction_time_column
        later = post_outcome(self.table)
        business = [c for c in self.times if c not in later and not _TECHNICAL & set(tokens(c))
                    and self.table.typed(c).null_count() <= self.table.height / 2]
        dated = min(business, key=lambda c: (round(self.table.typed(c).null_count() / self.table.height, 1), self.table.columns.index(c)), default=None) or time_column(self.table)
        return dated if dated in self.times else None

    # ------------------------------------------------------------ columns

    def label(self, column: str) -> str:
        return self.meanings[column].label

    def unit(self, column: str | None) -> str | None:
        return self.meanings[column].unit if column else None

    def amount(self, column: str | None, value: float) -> str:
        unit = self.unit(column)
        return show(value) if not unit else f"{show(value)}%" if unit == "%" else f"{show(value)} {unit}"

    def number(self, column: str) -> pl.Series:
        if column not in self._values:
            values = self.table.typed(column).cast(pl.Float64)
            self._values[column] = pl.select(pl.when(values.is_finite()).then(values)).to_series().alias(column)
        return self._values[column]

    def category(self, column: str) -> pl.Series:
        key = f"\x00{column}"
        if key not in self._values:
            self._values[key] = self.table.typed(column).cast(pl.String).alias(column)
        return self._values[key]

    def dates(self, column: str | None = None) -> pl.Series:
        name = column or self.time
        assert name
        key = f"\x00time\x00{name}"
        if key not in self._values:
            self._values[key] = self.table.typed(name).cast(pl.Date)
        return self._values[key]

    def check(self, question: Drawing) -> None:
        """Refuse a column that is missing or may not be shown, with a reason a person can act on."""
        for column in question.columns():
            if column not in self.meanings:
                raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"The column “{column}” is not in this data.")
            if column == self.target:
                raise _refuse(f"“{self.label(column)}” is the outcome being predicted. It is reported with the model, so the final test stays fair.")
            if column in self.later:
                raise _refuse(f"“{self.label(column)}” is probably filled in after the outcome is known, so it is not charted here.")
            if self.meanings[column].use == "hidden":
                raise _refuse(f"“{self.label(column)}” holds private values, IDs or free text, so it cannot be charted.")
        if question.measure and question.measure not in self.numbers:
            raise _refuse(f"“{self.label(question.measure)}” is not used as a number. Change what it means if it should be.")
        if question.how == "sum" and question.measure and self.meanings[question.measure].use != "add_up":
            raise _refuse(f"Adding up “{self.label(question.measure)}” may not make sense. Say that it can be added up first, or use the average.")
        if question.split and question.split not in (*self.groups, *self.numbers):
            raise _refuse(f"“{self.label(question.split)}” cannot be used to split the records.")
        if question.over_time and question.split and question.split not in self.groups:
            raise _refuse("Lines over time need categories to compare, not a number.")
        if question.time and question.time not in self.times:
            raise _refuse(f"“{self.label(question.time)}” holds no usable dates.")
        if question.over_time and not (question.time or self.time):
            raise _refuse("This data has no usable date column.")

    # ------------------------------------------------------------ questions

    def few(self, column: str) -> bool:
        return self.number(column).drop_nulls().n_unique() <= FEW_VALUES

    def read(self, question: Question) -> Drawing:
        """What to draw for a question. One that no chart here can answer is refused, never answered in part."""
        for column in [m.column for m in question.measures] + [g.column for g in question.group_by] + [f.column for f in question.filters]:
            if column is not None and column not in self.meanings:
                raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"The column “{column}” is not in this data.")
        measure = question.measures[0]
        if len(question.measures) > 1 or measure.operation not in ("count", "sum", "average", "median"):
            raise _refuse("A chart shows one figure: a count, a total, an average or a typical value.")
        if question.order == "smallest":
            raise _refuse("A chart starts with the largest groups. Ask for the largest first.")
        if not question.group_by:
            raise _refuse("Choose groups to compare, or a period.")
        drawn: dict[str, Any] = {"how": measure.operation, "measure": measure.column, "most": question.limit, "filters": question.filters}
        for group in question.group_by:
            if group.period:
                if "time" in drawn or group.column not in self.times:
                    raise _refuse(f"“{self.label(group.column)}” cannot be used for the periods of this chart.")
                drawn |= {"over_time": True, "period": group.period, "time": group.column}
            elif group.width:
                if measure.column or len(question.group_by) > 1:
                    raise _refuse("Ranges of a number can only be counted, and on their own.")
                drawn |= {"how": "spread", "measure": group.column, "width": group.width}
            elif "split" in drawn:
                raise _refuse("Choose one column of groups, with or without periods.")
            elif group.column in self.numbers and not self.few(group.column):
                raise _refuse(f"“{self.label(group.column)}” has too many different values to compare one by one. Choose a width for its ranges.")
            else:
                drawn["split"] = group.column
        if drawn["measure"] and drawn["measure"] == drawn.get("split"):
            raise _refuse("A number cannot be split by itself.")
        return Drawing(**drawn)

    def write(self, drawn: Drawing) -> Question | None:
        """The question that `read` turns into this drawing. None when the language has no words for it:
        ranges with the same number of records each."""
        time = drawn.time or self.time
        groups = [Group(column=time, period=drawn.period)] if drawn.over_time and time and drawn.period != "auto" else []
        if drawn.how == "spread" and drawn.measure:
            groups = [Group(column=drawn.measure, width=drawn.width)]
        elif drawn.split:
            if drawn.split in self.numbers and not self.few(drawn.split):
                return None
            groups.append(Group(column=drawn.split))
        measure = Measure(operation="count") if drawn.how in ("count", "spread") else Measure(operation=drawn.how, column=drawn.measure)  # type: ignore[arg-type]
        return Question(measures=[measure], group_by=groups, filters=drawn.filters, limit=drawn.most)

    # ------------------------------------------------------------ which records

    def _slice(self, question: Drawing) -> _Slice:
        """The records asked for, chosen as for any other question, under the same rules for small groups."""
        everything = pl.repeat(True, self.table.height, eager=True, dtype=pl.Boolean)
        if not question.filters:
            return _Slice(None, self.table.height, None, self._unit(question, everything) if question.over_time else None)
        time, unit = question.time or self.time, None
        if question.over_time:  # the length of a period depends on the dates asked for
            unit = self._unit(question, choose(self.table, question.filters, self.ctx.out_dir, smallest=self.smallest, tell_missing=False).keep)
        chosen = choose(self.table, question.filters, self.ctx.out_dir, smallest=self.smallest, tell_missing=False, periods={time: unit[0]} if unit and time else None)
        rows = int(chosen.keep.sum())
        if rows < self.smallest:
            raise _refuse(f"Fewer than {self.smallest} records match, which is too few to show.")
        words = []
        for f in chosen.filters:
            values = [f"{d.day} {d:%b %Y}" for d in map(date.fromisoformat, map(str, f.values))] if f.column in self.times and f.values else [_said(v) for v in f.values]
            more = f" or {len(values) - 4} more" if len(values) > 4 else ""
            words.append(f"{lower(self.label(f.column))} {SPOKEN[f.compare]} {(' and ' if f.compare == 'between' else ' or ').join(values[:4])}{more}".strip())
        return _Slice(chosen.keep, rows, f"Only records where {' and '.join(words)}.", unit)

    def _unit(self, question: Drawing, keep: pl.Series) -> tuple[str, str] | None:
        if question.period != "auto":
            return INTERVAL[question.period], question.period
        dates = self.dates(question.time).filter(keep).drop_nulls()
        return None if dates.is_empty() else period_unit(dates.min(), dates.max())  # type: ignore[arg-type]

    @staticmethod
    def _of(part: _Slice, values: pl.Series) -> pl.Series:
        return values if part.keep is None else values.filter(part.keep)

    # ------------------------------------------------------------ answers

    def answer(self, question: Drawing) -> Answer | None:
        """None when too few records are usable."""
        self.check(question)
        part = self._slice(question)
        if part.unit:
            question = question.model_copy(update={"period": part.unit[1]})  # what was chosen is what is asked again
        if question.how == "spread":
            return self._spread(question, part)
        if question.over_time:
            return self._lines(question, part) if question.split else self._over_time(question, part)
        return self._by_group(question, part) if question.split in self.groups else self._by_range(question, part)

    def _chart(self, topic: str, asked: Drawing, part: _Slice, *, columns: list[str], n: int, caveats: list[str], method: list[str], **spec: Any) -> ChartSpec:
        thin = n < 3 * MIN_VALUES
        if thin:
            caveats = [f"This rests on only {plural(n, 'record')}, so treat it as a hint.", *caveats]
        ask = self.write(asked)
        key = f"{topic}:{digest(ask) if ask else asked.model_dump_json()}"
        return ChartSpec(
            id=f"{topic}-{hashlib.sha256(key.encode()).hexdigest()[:10]}", topic=topic, ask=ask.model_dump(mode="json") if ask else None, source_columns=columns, score=0, denominator=n,  # type: ignore[arg-type]
            scope=part.scope, evidence="thin" if thin else "good", caveat=" ".join(caveats) or None, method=" ".join(method) or None, **spec)

    def _axis(self, column: str, kind: str = "quantitative", label: str | None = None) -> Axis:
        return Axis(field=column, label=label or self.label(column), unit=self.unit(column) if kind == "quantitative" else None, type=kind)  # type: ignore[arg-type]

    def _measure_axis(self, question: Drawing) -> Axis:
        if question.measure is None:
            return Axis(field="records", label="Records", type="quantitative")
        return self._axis(question.measure, label=f"{WORDS[question.how]} {lower(self.label(question.measure))}")

    @staticmethod
    def _combine(how: str) -> pl.Expr:
        return {"count": pl.len().cast(pl.Float64), "sum": pl.col("v").sum(), "average": pl.col("v").mean(), "median": pl.col("v").median()}[how]

    def _frame(self, question: Drawing, part: _Slice, **columns: pl.Series) -> pl.DataFrame:
        """The records in question, without those that lack a value this chart needs."""
        columns["v"] = self.number(question.measure) if question.measure else pl.repeat(1.0, self.table.height, eager=True, dtype=pl.Float64)
        return pl.DataFrame({k: self._of(part, s) for k, s in columns.items()}).drop_nulls()

    def _based_on(self, question: Drawing, *others: str) -> str:
        needed = [lower(self.label(c)) for c in ([question.measure] if question.measure else []) + list(others)]
        return f"records with a usable {' and '.join(needed)}" if needed else "records"

    def _method(self, question: Drawing) -> str:
        return {"count": "Count of records.", "sum": "Sum of the values.", "average": "Arithmetic mean.", "median": "Median, the middle value when sorted."}[question.how]

    # --- over time

    @staticmethod
    def _periods(frame: pl.DataFrame, part: _Slice, most: int) -> tuple[pl.DataFrame, str, str, str | None]:
        """Records with their period, the last `most` periods only, and a caveat when that leaves some out."""
        interval, word = part.unit or ("1mo", "month")
        frame = frame.with_columns(p=pl.col("d").dt.truncate(interval))
        if most >= MOST_POINTS:
            return frame, interval, word, None
        first = pl.Series([frame["p"].max()]).dt.offset_by(f"-{most - 1}{interval[1:]}")[0]
        recent = frame.filter(pl.col("p") >= first)
        return recent, interval, word, None if recent.height == frame.height else f"Only the last {plural(most, word)} {'is' if most == 1 else 'are'} drawn."

    def _calendar(self, frame: pl.DataFrame, interval: str, word: str) -> tuple[pl.DataFrame, set[date]]:
        """Every period from first to last, and which of the two at the ends the data covers only in part."""
        calendar = pl.date_range(frame["p"].min(), frame["p"].max(), interval, eager=True).alias("p")
        if len(calendar) > MOST_POINTS:
            raise _refuse(f"This would draw {len(calendar):,} points. Choose a longer period, such as months, or fewer dates.")
        slack = {"day": 0, "week": 1, "month": 3, "quarter": 7, "year": 14}[word]
        ends = calendar.dt.offset_by(interval)
        first, last = frame["d"].min(), frame["d"].max()
        partial = set()
        if len(calendar) > 1:
            if (first - calendar[0]).days > slack:
                partial.add(calendar[0])
            if (ends[-1] - timedelta(days=1) - last).days > slack:
                partial.add(calendar[-1])
        return calendar.to_frame(), partial

    def _over_time(self, question: Drawing, part: _Slice) -> Answer | None:
        time = question.time or self.time
        assert time
        frame = self._frame(question, part, d=self.dates(time))
        if frame.height < self.smallest:
            return None
        dated = frame.height
        frame, interval, word, cut = self._periods(frame, part, question.most)
        calendar, partial = self._calendar(frame, interval, word)
        points = calendar.join(frame.group_by("p").agg(y=self._combine(question.how), n=pl.len()), on="p", how="left").sort("p").with_columns(pl.col("n").fill_null(0))
        additive = question.how in ("count", "sum")
        if additive:
            points = points.with_columns(y=pl.when(pl.col("n") == 0).then(0.0).otherwise(pl.col("y")))
        hidden = points.filter(pl.col("n").is_between(1, self.smallest - 1)).height
        seen = points.filter(pl.col("n") >= self.smallest)
        if seen.height < 2 or not _finite(seen["y"]):
            return None
        rows = []
        for p, y, n in points.select("p", "y", "n").iter_rows():
            small = 0 < n < self.smallest
            rows.append(ChartRow(x=p.isoformat(), y=None if small or y is None else rounded(y), n=0 if small else n, note="partial" if p in partial else None))
        shown = int(seen["n"].sum())
        whole = seen.filter(~pl.col("p").is_in(list(partial))) if partial else seen
        caveats, name = [cut] if cut else [], self._subject(question)
        if partial:
            caveats.append(f"The hollow {'point covers' if len(partial) == 1 else 'points cover'} only part of a {word}.")
        if hidden:
            caveats.append(f"{plural(hidden, word)} with fewer than {self.smallest} records {'is' if hidden == 1 else 'are'} hidden.")
        undated = part.rows - dated
        if undated:
            caveats.append(f"{plural(undated, 'record')} without a usable date{' or value' if question.measure else ''} left out.")
        story = self._time_story(question, whole if whole.height >= 2 else seen, frame, word, additive)
        topic = "volume" if question.how == "count" else "total" if question.how == "sum" else "trend"
        return Answer(self._chart(
            topic, question, part, columns=[*([question.measure] if question.measure else []), time], n=shown, caveats=caveats,
            method=[f"{self._method(question)} Grouped by {word} of “{time}”.", story["method"]], kind="line", title=story["title"], detail=story["detail"],
            question=f"How does {lower(name)} change over time?" if question.measure else f"How many records are there each {word}?",
            x=Axis(field=time, label=word.capitalize(), type="temporal"), y=self._measure_axis(question), rows=rows,
            denominator_label=self._based_on(question, time), suppressed_groups=hidden,
            time_range=f"{period_label(points['p'][0], word)} to {period_label(points['p'][-1], word)}",
        ), story["effect"], dated / max(1, part.rows), story["clear"])

    def _subject(self, question: Drawing) -> str:
        if question.measure is None:
            return "The number of records"
        return f"{WORDS[question.how]} {lower(self.label(question.measure))}"

    def _time_story(self, question: Drawing, whole: pl.DataFrame, frame: pl.DataFrame, word: str, additive: bool) -> dict[str, Any]:
        """Compares the first and last thirds of the complete periods. A change must be large next to the usual ups and downs."""
        values, name = whole["y"], self._subject(question)
        peak, low = whole.row(int(values.arg_max())), whole.row(int(values.arg_min()))  # type: ignore[arg-type]
        third = max(1, whole.height // 3)
        early, late, usual = float(values.head(third).mean()), float(values.tail(third).mean()), float(values.median())  # type: ignore[arg-type]
        order = pl.Series(range(whole.height), dtype=pl.Float64)
        direction = 0.0 if values.n_unique() == 1 else float(pl.DataFrame({"a": order, "b": values}).select(pl.corr("a", "b", method="spearman")).item() or 0)
        if additive:
            scale = abs(usual) or float(values.abs().max() or 1)  # type: ignore[arg-type]
            shift, enough = abs(late - early) / scale, 0.15
            if question.how == "count":
                enough = max(enough, 3 / math.sqrt(max(1.0, usual * third)))
        else:
            quarter, three = (float(frame["v"].quantile(q)) for q in (0.25, 0.75))  # type: ignore[arg-type]
            scale = (three - quarter) or float(frame["v"].std() or 1)  # type: ignore[arg-type]
            by_row = frame.select(pl.corr(pl.col("p").to_physical(), "v", method="spearman")).item() or 0.0
            shift, enough = abs(late - early) / scale, 0.1 if abs(by_row) > 3 / math.sqrt(frame.height) else math.inf
        moved = whole.height >= 6 and abs(direction) >= 0.7 and shift >= enough
        unit = (lambda v: show(round(v) if abs(v) >= 10 else v)) if question.measure is None else (lambda v: self.amount(question.measure, v))
        each = f" a {word}" if additive else ""
        method = f"Trend check: Spearman rank correlation with time {direction:.2f} over {plural(whole.height, 'complete ' + word)}."
        if moved:
            # a percentage of a value near zero, or across zero, would mislead
            change = f" ({abs(late - early) / early:.0%} {'more' if late > early else 'less'})" if early > 0 and late > 0 and abs(late - early) / early < 10 else ""
            return {"title": f"{name} {'rose' if late > early else 'fell'} from about {show(early)} to about {unit(late)}{each}{change}", "clear": True,
                    "detail": f"This compares the average of the first and the last {plural(third, word)}. The highest was {unit(peak[1])} in {period_label(peak[0], word)}.",
                    "effect": min(1.0, 0.6 + 0.4 * shift), "method": method}
        spread = (peak[1] - low[1]) / abs(usual) if usual else 1.0
        margin = max(0.25, 3 / math.sqrt(max(1.0, usual))) if question.how == "count" else 0.25
        if not additive or spread <= 2 * margin:
            return {"title": f"{name} stayed close to {unit(usual)}{each}" if spread <= 2 * margin else f"{name} shows no steady rise or fall, at around {unit(usual)}",
                    "clear": additive, "detail": f"It ranged from {unit(low[1])} in {period_label(low[0], word)} to {unit(peak[1])} in {period_label(peak[0], word)}.",
                    "effect": 0.3 if additive else 0.05, "method": method}
        return {"title": f"{name} was highest in {period_label(peak[0], word)}, at {unit(peak[1])}", "clear": True,
                "detail": f"The lowest was {unit(low[1])} in {period_label(low[0], word)}. A usual {word} has about {unit(usual)}.",
                "effect": min(0.9, 0.45 + 0.15 * spread), "method": method}

    def _lines(self, question: Drawing, part: _Slice) -> Answer | None:
        time = question.time or self.time
        assert time and question.split
        frame = self._frame(question, part, d=self.dates(time), g=self.category(question.split))
        if frame.height < self.smallest:
            return None
        frame, interval, word, cut = self._periods(frame, part, question.most)
        calendar, partial = self._calendar(frame, interval, word)
        sizes = frame.group_by("g").agg(n=pl.len(), s=pl.col("v").sum().abs()).sort(["s" if question.how == "sum" else "n", "g"], descending=[True, False])
        named = sorted(sizes.filter(pl.col("n") >= self.smallest).head(LINES)["g"].to_list())
        if len(named) < 2:
            return None
        left = sizes.height - len(named)
        grid = calendar.join(pl.DataFrame({"g": named}), how="cross")
        points = grid.join(frame.group_by("p", "g").agg(y=self._combine(question.how), n=pl.len()), on=["p", "g"], how="left").sort("g", "p").with_columns(pl.col("n").fill_null(0))
        additive = question.how in ("count", "sum")
        rows, hidden = [], 0
        for p, g, y, n in points.iter_rows():
            small = 0 < n < self.smallest
            hidden += small
            value = None if small else 0.0 if n == 0 and additive else y
            rows.append(ChartRow(x=p.isoformat(), series=g[:80], y=None if value is None else rounded(value), n=0 if small else n, note="partial" if p in partial else None))
        shown = points.filter((pl.col("n") >= self.smallest) & ~pl.col("p").is_in(list(partial) or [date.min]))
        if shown.is_empty() or not _finite(shown["y"]) or len(rows) > 500:
            if len(rows) > 500:
                raise _refuse("This would draw too many points. Choose a longer period, such as months.")
            return None
        best = shown.sort(["p", "y", "g"], descending=[False, True, False]).group_by("p", maintain_order=True).first()
        leader, wins = max(Counter(best["g"].to_list()).items(), key=lambda item: (item[1], item[0]))
        ahead, name = wins / best.height, self._subject(question)
        title = (f"{leader[:40]} has the highest {lower(name).removeprefix('the ')} in {wins} of {plural(best.height, word)}" if ahead > 0.5
                 else f"No single group has the highest {lower(name).removeprefix('the ')} most of the time")
        caveats = [f"{plural(left, 'smaller group')} not drawn."] if left else []
        if cut:
            caveats.append(cut)
        if partial:
            caveats.append(f"The first or last {word} may be incomplete.")
        if hidden:
            caveats.append(f"{plural(hidden, 'point')} with fewer than {self.smallest} records hidden.")
        return Answer(self._chart(
            "ranking" if question.how == "sum" else "difference", question, part, columns=[*([question.measure] if question.measure else []), question.split, time],
            n=int(points.filter(pl.col("n") >= self.smallest)["n"].sum()), caveats=caveats, method=[f"{self._method(question)} Grouped by {word} and “{question.split}”."],
            kind="line", title=title, detail=None, question=f"How do groups of {lower(self.label(question.split))} compare over time?",
            x=Axis(field=time, label=word.capitalize(), type="temporal"), y=self._measure_axis(question), series_label=self.label(question.split), rows=rows,
            denominator_label=self._based_on(question, time, question.split), suppressed_groups=hidden,
            time_range=f"{period_label(calendar['p'][0], word)} to {period_label(calendar['p'][-1], word)}",
        ), 0.2 + 0.4 * ahead, frame.height / max(1, part.rows))

    # --- groups

    def _fold(self, frame: pl.DataFrame, how: str, most: int) -> tuple[pl.DataFrame, int]:
        """Group names as shown: the leading ones, and the rest together. The rest is never itself a small group."""
        sizes = frame.group_by("g").agg(n=pl.len(), s=pl.col("v").sum().abs()).sort(["s" if how == "sum" else "n", "g"], descending=[True, False])
        named = sizes[small_groups.named(sizes["n"].to_list(), self.smallest, min(NAMED_GROUPS, most))]
        folded = sizes.height - named.height
        if not folded:
            return frame.with_columns(rest=pl.lit(False)), 0
        inside = pl.col("g").is_in(named["g"].to_list())
        return frame.with_columns(rest=~inside, g=pl.when(inside).then(pl.col("g")).otherwise(pl.lit(f"All others ({folded:,})"))), folded

    def _by_group(self, question: Drawing, part: _Slice) -> Answer | None:
        assert question.split
        frame = self._frame(question, part, g=self.category(question.split))
        if frame.height < self.smallest:
            return None
        original = frame.with_columns(r=pl.col("v").rank())
        frame, folded = self._fold(frame, question.how, question.most)
        groups = frame.group_by("g", "rest").agg(y=self._combine(question.how), n=pl.len()).select("g", "y", "n", "rest").sort(["rest", "y", "g"], descending=[False, True, False])
        named = groups.filter(~pl.col("rest"))
        if named.is_empty() or groups.height < 2 or not _finite(groups["y"]):
            return None
        by, name, total = lower(self.label(question.split)), self._subject(question), float(groups["y"].sum())
        top, bottom = named.row(0), named.row(-1)
        caveats = [f"“All others” puts {plural(folded, 'group')} together."] if folded else []
        method, clear, detail = [f"{self._method(question)} Grouped by “{question.split}”."], True, None
        if question.how == "count":
            topic, title = "composition", f"{self._called(question.split, top[0])} is the most common {by}, at {share(top[2], frame.height)} of records"
            effect = 0.2 + 0.4 * abs(top[2] / frame.height - 1 / groups.height)
        elif question.how == "sum":
            topic, effect = "ranking", 0.5
            title = f"{self._called(question.split, top[0])} has the highest total {lower(self.label(question.measure or ''))}: {self.amount(question.measure, top[1])}"
            if float(groups["y"].min()) >= 0 and total > 0:  # type: ignore[arg-type]  # shares of a total mean nothing once values can be negative
                title += f", {share(top[1], total)} of the total"
                effect = min(0.95, 0.45 + 0.6 * abs(top[1] / total - 1 / groups.height))
                detail = self._concentration(question, named, total, by, folded)
            if detail is None and named.height > 1:
                detail = f"The lowest shown is {self._called(question.split, bottom[0])}, with {self.amount(question.measure, bottom[1])}."
        else:
            topic, (clear, explained) = "difference", _explained(original)
            method.append(f"“{question.split}” accounts for {explained:.0%} of the variation in ranks (one-way, on ranks).")
            effect = 0.3 + math.sqrt(explained) if clear else 0.05
            label = lower(self.label(question.measure or ""))
            if clear and named.height > 1 and top[1] != bottom[1]:
                title = f"{WORDS[question.how]} {label} is highest for {self._who(question.split, named, top[1])} ({self.amount(question.measure, top[1])}) and lowest for {self._who(question.split, named, bottom[1])} ({self.amount(question.measure, bottom[1])})"
                detail = f"{self.label(question.split)} explains {'a large' if explained >= 0.25 else 'some' if explained >= 0.06 else 'a small'} part of the differences between records. Other causes may be behind it."
            else:
                clear, title = False, f"{WORDS[question.how]} {label} is about the same for every {by}"
        rows = [ChartRow(x=g[:80], y=rounded(y), n=n, note="rest" if rest else None) for g, y, n, rest in groups.iter_rows()]
        return Answer(self._chart(
            topic, question, part, columns=[*([question.measure] if question.measure else []), question.split], n=frame.height, caveats=caveats, method=method, kind="bar",
            title=title, detail=detail, question=f"How does {lower(name)} differ by {by}?" if question.measure else f"How are records split by {by}?",
            x=self._axis(question.split, "nominal"), y=self._measure_axis(question), rows=rows, denominator_label=self._based_on(question, question.split), suppressed_groups=0,
        ), min(1.0, effect), frame.height / max(1, part.rows), clear)

    def _called(self, column: str, value: str) -> str:
        """A group's name in a sentence. “no” or “3” says nothing without its column."""
        plain = self.table.type(column) == "category" and len(value) > 2 and not value.isdigit()
        return value[:60] if plain else f"{self.label(column)} “{value[:60]}”"

    def _who(self, column: str, named: pl.DataFrame, value: float) -> str:
        names = named.filter(pl.col("y") == value)["g"].to_list()
        return self._called(column, str(names[0])) if len(names) == 1 else f"{len(names)} groups"

    def _concentration(self, question: Drawing, named: pl.DataFrame, total: float, by: str, folded: int) -> str | None:
        """“3 of 40 customers make up 71%”: only worth saying when few hold much."""
        everyone, running = named.height + folded, 0.0
        for index, value in enumerate(named["y"].to_list(), 1):
            running += value
            if running / total >= 0.6:
                if index > 1 and index <= everyone / 3:
                    return f"The top {index} of {everyone:,} groups make up {share(running, total)} of the total."
                return None
        return None

    def _by_range(self, question: Drawing, part: _Slice) -> Answer | None:
        """Groups of similar size along another number: do the two move together?"""
        assert question.split
        frame = self._frame(question, part, a=self.number(question.split))
        if frame.height < max(MIN_VALUES, 2 * self.smallest):
            return None
        levels = frame["a"].n_unique()
        if levels <= FEW_VALUES:
            frame = frame.with_columns(b=pl.col("a"))
        else:
            edges = sorted({float(frame["a"].quantile(q, interpolation="higher")) for q in (0.2, 0.4, 0.6, 0.8)})  # type: ignore[arg-type]
            index = pl.sum_horizontal([(pl.col("a") >= e).cast(pl.Int32) for e in edges])
            frame = frame.with_columns(b=index)
        groups = frame.group_by("b").agg(y=self._combine(question.how), n=pl.len(), low=pl.col("a").min(), high=pl.col("a").max()).sort("b")
        if groups.height < 2 or groups["n"].min() < self.smallest or not _finite(groups["y"]):  # type: ignore[operator]
            return None
        a, name = lower(self.label(question.split)), self._subject(question)
        rho = 0.0 if question.measure is None else float(frame.select(pl.corr("a", "v", method="spearman")).item() or 0)
        rho = 0.0 if math.isnan(rho) else rho
        clear = abs(rho) >= 0.2 and abs(rho) > 3 / math.sqrt(frame.height)
        values = groups["y"].to_list()
        if question.measure is None:
            peak = groups.row(int(groups["y"].arg_max()))  # type: ignore[arg-type]
            title, clear = f"Most records have {a} of {self._range(question.split, peak[3], peak[4])}", True
        elif clear and question.how != "sum":
            title = f"When {a} is higher, {lower(self.label(question.measure))} tends to be higher too" if rho > 0 else f"When {a} is higher, {lower(self.label(question.measure))} tends to be lower"
        else:
            title = f"{name} by {a}: from {show(min(values))} to {self.amount(question.measure, max(values))}" if question.how == "sum" else f"{self.label(question.measure)} and {a} are not clearly related"
        strength = "strongly" if abs(rho) >= 0.6 else "moderately" if abs(rho) >= 0.35 else "weakly"
        detail = (f"The two are {strength} linked. {name} goes from {self.amount(question.measure, values[0])} for the lowest {a} to {self.amount(question.measure, values[-1])} for the highest. "
                  "This does not show that one causes the other.") if clear and question.measure and question.how != "sum" else None
        return Answer(self._chart(
            "relationship", question, part, columns=[*([question.measure] if question.measure else []), question.split], n=frame.height, caveats=[],
            method=[self._method(question), *([f"Spearman rank correlation {rho:.2f}."] if question.measure else []), "Ranges hold about the same number of records each." if levels > FEW_VALUES else ""],
            kind="bar", title=title, detail=detail, question=f"How does {lower(name)} change with {a}?",
            x=Axis(field=question.split, label=self.label(question.split), unit=self.unit(question.split), type="ordinal"), y=self._measure_axis(question),
            rows=[ChartRow(x=self._range(None, low, high), y=rounded(y), n=n) for _, y, n, low, high in groups.iter_rows()],
            denominator_label=self._based_on(question, question.split), suppressed_groups=0,
        ), min(1.0, 0.3 + 0.7 * abs(rho)) if clear else 0.05, frame.height / max(1, part.rows), clear)

    def _range(self, column: str | None, low: float, high: float) -> str:
        return (self.amount(column, low) if column else show(low)) if show(low) == show(high) else f"{show(low)} to {self.amount(column, high) if column else show(high)}"

    # --- spread

    def _spread(self, question: Drawing, part: _Slice) -> Answer | None:
        column = question.measure
        assert column
        values = self._of(part, self.number(column)).drop_nulls()
        if len(values) < max(MIN_VALUES, 2 * self.smallest) or values.n_unique() < 3:
            return None
        low, high = float(values.min()), float(values.max())  # type: ignore[arg-type]
        p1, q1, middle, q3, p99 = (float(values.quantile(q, interpolation="linear")) for q in (0.01, 0.25, 0.5, 0.75, 0.99))  # type: ignore[arg-type]
        # a long tail would squash every bar into the first few bins
        trimmed = (high - low) > 1.5 * (p99 - p1) > 0
        start, end = (p1, p99) if trimmed else (low, high)
        if not math.isfinite(end - start) or end <= start:
            return None
        step = max(question.width, nice_step(end - start, MOST_BARS)) if question.width else nice_step(end - start, 16)
        if self.table.type(column) == "integer":
            step = max(1.0, step)
        question = question.model_copy(update={"width": step})
        first, last = math.floor(start / step), math.floor(end / step) + 1
        inside = values.filter((values >= first * step) & (values < last * step))
        bins = ((inside / step).floor().cast(pl.Int64) - first).clip(0, last - first - 1)
        counts = Counter(bins.to_list())
        rows, hidden = [], 0
        for index in range(last - first):
            n = counts.get(index, 0)
            small = 0 < n < self.smallest
            hidden += small
            if not small:
                rows.append(ChartRow(x=rounded((first + index) * step), x2=rounded((first + index + 1) * step), y=n, n=n))
        if sum(r.n > 0 for r in rows) < 2:
            return None
        caveats = []
        if outside := len(values) - len(inside):
            # a handful of records beyond the axis is itself a small group, so only its existence is told
            caveats.append(f"{plural(outside, 'very low or very high value')} beyond the axis not drawn." if outside >= self.smallest else "A few very low or very high values are not drawn.")
        if hidden:
            caveats.append(f"Bars with fewer than {self.smallest} records are hidden.")
        name = self.label(column)
        far, line = self._far(values, q1, q3)
        topic = "unusual" if far >= self.smallest else "spread"
        half = f"half of the records are between {show(q1)} and {self.amount(column, q3)}"
        if topic == "unusual":
            title = f"{share(far, len(values))[0].upper()}{share(far, len(values))[1:]} of the {lower(name)} values are far outside the usual range"
            detail = f"{far:,} of {plural(len(values), 'value')} are {line}, while {half}. They may be real or a mistake, and are worth a look."
            effect = min(0.75, 0.35 + 4 * far / len(values))
        else:
            title = f"{name} is {self.amount(column, middle)} for most records" if q3 <= q1 else f"{name} is between {show(q1)} and {self.amount(column, q3)} for half of the records"
            detail = f"The middle value is {self.amount(column, middle)}."
            skew = abs((q3 + q1 - 2 * middle) / (q3 - q1)) if q3 > q1 else 0.0
            effect = 0.25 + 0.25 * skew
        return Answer(self._chart(
            topic, question, part, columns=[column], n=len(values), caveats=caveats,
            method=["Histogram. The middle half lies between the first and third quartiles.",
                    "Unusual means more than three times the interquartile range beyond them." if topic == "unusual" else ""],
            kind="histogram", title=title, detail=detail, question=f"What are usual values of {lower(name)}?", x=self._axis(column), y=Axis(field="records", label="Records", type="quantitative"),
            rows=rows, denominator_label=self._based_on(question), suppressed_groups=hidden,
        ), effect, len(values) / max(1, part.rows))

    def _far(self, values: pl.Series, q1: float, q3: float) -> tuple[int, str]:
        if q3 <= q1:
            return 0, ""
        below, above = q1 - 3 * (q3 - q1), q3 + 3 * (q3 - q1)
        under, over = int((values < below).sum()), int((values > above).sum())
        if 0 < min(under, over) < self.smallest:  # one side is a small group, so both are counted together without saying where
            return under + over, "far from the rest"
        return under + over, (f"above {show(above)}" if not under else f"below {show(below)}" if not over else f"below {show(below)} or above {show(above)}")


def _said(value: str | float | bool) -> str:
    return str(int(value) if isinstance(value, float) and value.is_integer() else value)[:40]


def rounded(value: float) -> float:
    """Drops floating-point noise and keeps at least twelve digits."""
    return float(f"{value:.12g}")


def _finite(values: pl.Series) -> bool:
    return bool(values.is_finite().fill_null(False).all())


def _explained(frame: pl.DataFrame) -> tuple[bool, float]:
    """Whether groups differ by more than chance, and the share of rank variation they explain."""
    if frame.height < MIN_VALUES:
        return False, 0.0
    centre = float(frame["r"].mean())  # type: ignore[arg-type]
    total = float(((frame["r"] - centre) ** 2).sum())
    groups = frame.group_by("g").agg(pl.col("r").mean(), n=pl.len())
    between = float((groups["n"] * (groups["r"] - centre) ** 2).sum())
    explained = between / total if total else 0.0
    return explained >= max(MIN_EFFECT, 3 * (groups.height - 1) / (frame.height - 1)), explained
