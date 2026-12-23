"""Answer one structured question about a table.

The columns a question uses are written to a private file under the names c0, c1, ... and DuckDB
reads that file only. Names never reach a statement and every value is a bound parameter.
"""

from __future__ import annotations

import datetime as dt
import difflib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from luna_domain import fields
from luna_domain.contracts import Sensitivity
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.questions import Answer, AnswerColumn, Filter, Group, Measure, Question
from luna_domain.receipts import ArtifactKind, JobResult, OutputFile
from luna_domain.views import Axis, ChartRow, ChartSpec

from . import inspect, small_groups
from .common import DTYPES, GROUPING, NUMERIC, TEMPORAL, Table, job, plural

ORDERED = (*NUMERIC, *TEMPORAL)
AGGREGATE = {
    "count_distinct": "count(DISTINCT {c})", "count_missing": "count(*) - count({c})", "sum": "sum({c})", "average": "avg({c})",
    "median": "median({c})", "p90": "quantile_cont({c}, 0.9)", "min": "min({c})", "max": "max({c})",
}
WORDS = {"count_distinct": "Different values of {}", "count_missing": "Rows without {}", "sum": "Total {}", "average": "Average {}", "median": "Middle value of {}",
         "p90": "{}: 9 in 10 are at or below", "min": "Smallest {}", "max": "Largest {}"}
SYMBOLS = {"is": "=", "greater_than": ">", "at_least": ">=", "less_than": "<", "at_most": "<="}
SPOKEN = {"is": "is", "is_not": "is not", "is_one_of": "is one of", "greater_than": "is more than", "at_least": "is at least", "less_than": "is less than",
          "at_most": "is at most", "between": "is between", "is_missing": "is missing", "is_present": "is present"}


def invalid(message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message)


def _fewest(whole: str, part: str, again: str) -> str:
    """How many rows a share rests on: the part or the rest, whichever is smaller. Nobody is in an empty part, so it does not count."""
    return f"least({whole}, coalesce(nullif({part}, 0), {whole}), coalesce(nullif({whole} - ({again}), 0), {whole}))"


class Compiler:
    """Checks a question against the table, then builds one statement and its parameters."""

    def __init__(self, table: Table, question: Question, *, raw_access: bool):
        self.table, self.question, self.raw_access = table, question, raw_access
        self.used: dict[str, str] = {}
        self.parameters: list[Any] = []
        self.units = table.ctx.data_contract.units

    # ------------------------------------------------------------ columns

    def private(self, column: str) -> bool:
        return self.table.type(column) in ("identifier", "text") or self.table.is_private(column)

    def kind(self, column: str) -> str:
        if column not in self.table.columns:
            raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"There is no column called “{column}” in this data.")
        return self.table.type(column)

    def use(self, column: str, *, counting: bool = False) -> str:
        self.kind(column)
        if self.private(column) and not self.raw_access and not counting:
            raise LunaError(ErrorCode.FORBIDDEN, f"“{column}” holds personal, identifying or free-text values. You need row-level data access to ask about them.")
        return self.used.setdefault(column, f"c{len(self.used)}")

    def bind(self, value: Any) -> str:
        self.parameters.append(value)
        return "?"

    def value(self, column: str, given: Any) -> Any:
        kind = self.table.type(column)
        if kind in NUMERIC:
            number, status = fields.parse_number(str(given)) if not isinstance(given, bool) else (None, fields.INVALID)
            if status != fields.OK or number is None or not math.isfinite(number):
                raise invalid(f"“{column}” holds numbers, so compare it with a number.")
            return float(number)
        if kind in TEMPORAL:
            try:
                return dt.date.fromisoformat(str(given)[:10])
            except ValueError:
                raise invalid(f"“{column}” holds dates. Write the date as YYYY-MM-DD.") from None
        text = str(given).strip()
        if kind == "boolean":
            known = {str(v).casefold(): v for v in self.table.typed(column).drop_nulls().unique().to_list()}
            tokens = fields.TRUE_TOKENS if text.casefold() in fields.TRUE_TOKENS else fields.FALSE_TOKENS if text.casefold() in fields.FALSE_TOKENS else {text.casefold()}
            text = next((v for k, v in known.items() if k in tokens), text)
        return text.casefold()

    def expression(self, column: str) -> str:
        """The column in the form its values are compared in."""
        name, kind = self.use(column), self.kind(column)
        return name if kind in NUMERIC else f"CAST({name} AS DATE)" if kind in TEMPORAL else f"lower({name})"

    # ------------------------------------------------------------ parts of the statement

    def where(self, item: Filter) -> str:
        if item.compare in ("is_missing", "is_present"):
            return f"{self.use(item.column, counting=True)} IS {'' if item.compare == 'is_missing' else 'NOT '}NULL"
        kind = self.kind(item.column)
        if item.compare not in ("is", "is_not", "is_one_of") and kind not in ORDERED:
            raise invalid(f"“{item.column}” holds categories, so it can only be compared with “is”, “is not” or “is one of”.")
        left = self.expression(item.column)
        marks = [self.bind(self.value(item.column, v)) for v in item.values]
        if item.compare == "between":
            return f"{left} BETWEEN {marks[0]} AND {marks[1]}"
        if item.compare == "is_one_of":
            return f"{left} IN ({', '.join(marks)})"
        if item.compare == "is_not":
            return f"{left} IS DISTINCT FROM {marks[0]}"
        return f"{left} {SYMBOLS[item.compare]} {marks[0]}"

    def group(self, item: Group) -> tuple[str, AnswerColumn]:
        name, kind = self.use(item.column), self.kind(item.column)
        private, unit = self.private(item.column), self.units.get(item.column)
        if kind in TEMPORAL:
            if item.width or not item.period:
                raise invalid(f"“{item.column}” holds dates, so choose a period: day, week, month, quarter or year.")
            return f"CAST(date_trunc('{item.period}', {name}) AS DATE)", AnswerColumn(
                label=f"{item.period.capitalize()} of {item.column}", source=item.column, kind="period", type="date", private=private)
        if item.period:
            raise invalid(f"“{item.column}” does not hold dates, so it has no periods.")
        if kind in NUMERIC and item.width:
            width = float(item.width)
            return f"floor({name} / {width!r}) * {width!r}", AnswerColumn(
                label=f"{item.column}, in steps of {width:g}", source=item.column, kind="range", type="number", unit=unit, private=private)
        if item.width:
            raise invalid(f"“{item.column}” does not hold numbers, so it cannot be cut into steps.")
        return name, AnswerColumn(label=item.column, source=item.column, kind="group", type="number" if kind in NUMERIC else "text", unit=unit, private=private)

    def measure(self, item: Measure) -> tuple[str, str, AnswerColumn]:
        """(expression, how many rows it rests on, how it is shown)"""
        if item.column is None:
            return "count(*)", "count(*)", AnswerColumn(label="Rows", kind="measure", type="number")
        kind, counting = self.kind(item.column), item.operation in ("count_distinct", "count_missing")
        name = self.use(item.column, counting=counting)
        shown = AnswerColumn(label="", source=item.column, kind="measure", type="number", unit=None if counting else self.units.get(item.column), private=self.private(item.column))
        if item.operation == "rate":
            left, value = self.expression(item.column), self.value(item.column, item.value)
            hits = [f"count(*) FILTER ({left} = {self.bind(value)})" for _ in range(3)]  # bound once for each place it is written
            label = f"Share where {item.column} is {item.value}"
            return f"100.0 * {hits[0]} / nullif(count({name}), 0)", _fewest(f"count({name})", hits[1], hits[2]), shown.model_copy(update={"label": label, "unit": "%", "percent": True})
        label = WORDS[item.operation].format(item.column)
        if counting:
            figure = AGGREGATE[item.operation].format(c=name)
            return figure, _fewest("count(*)", figure, figure) if item.operation == "count_missing" else "count(*)", shown.model_copy(update={"label": label})
        if item.operation in ("min", "max"):
            if kind not in ORDERED:
                raise invalid(f"“{item.column}” has no smallest or largest value.")
            if not self.raw_access:
                raise LunaError(ErrorCode.FORBIDDEN, "The smallest or largest value belongs to one row. You need row-level data access to see it.")
            return AGGREGATE[item.operation].format(c=name), f"count({name})", shown.model_copy(update={"label": label, "type": "date" if kind in TEMPORAL else "number"})
        if kind not in NUMERIC:
            raise invalid(f"“{item.column}” does not hold numbers, so it has no {item.operation}.")
        return AGGREGATE[item.operation].format(c=name), f"count({name})", shown.model_copy(update={"label": label})

    def described(self) -> str:
        def join(parts: list[str]) -> str:
            return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]

        q = self.question
        text = join([self.measure_words(m) for m in q.measures])
        if q.group_by:
            text += " by " + join([g.column + (f" ({g.period})" if g.period else f" (steps of {g.width:g})" if g.width else "") for g in q.group_by])
        if q.filters:
            text += ", where " + join([f"{f.column} {SPOKEN[f.compare]} {' and '.join(map(str, f.values)) if f.compare == 'between' else ', '.join(map(str, f.values))}".strip() for f in q.filters])
        return text[:1].upper() + text[1:]

    @staticmethod
    def measure_words(item: Measure) -> str:
        if item.column is None:
            return "number of rows"
        return f"share where {item.column} is {item.value}" if item.operation == "rate" else WORDS[item.operation].format(item.column)


INTERVAL = {"day": "1d", "week": "1w", "month": "1mo", "quarter": "1q", "year": "1y"}
LIMITS = ("is", "between", "at_least", "greater_than", "at_most", "less_than")


@dataclass
class Chosen:
    """The rows a question is about."""

    keep: pl.Series
    filters: list[Filter]  # with dates moved to edges that are safe to compare
    notes: list[str]


def matching(table: Table, filters: list[Filter], work: Path, *, raw_access: bool, memory_mb: int = 384) -> list[pl.Series]:
    """For each filter, which rows pass it. These are the conditions `answer` puts in its statement."""
    if not filters:
        return []
    compiler = Compiler(table, Question(measures=[Measure(operation="count")]), raw_access=raw_access)
    picked = ", ".join(f"coalesce({compiler.where(f)}, false) AS k{i}" for i, f in enumerate(filters))
    conn = connect(work, memory_mb)
    try:
        found = conn.execute(f"SELECT {picked} FROM {_source(compiler, work, numbered=True)} ORDER BY file_row_number", compiler.parameters).fetchnumpy()  # noqa: S608
    except duckdb.Error:
        raise LunaError(ErrorCode.INTERNAL, "This question could not be worked out.") from None
    finally:
        conn.close()
    return [pl.Series(found[f"k{i}"], dtype=pl.Boolean) for i in range(len(filters))]


def choose(table: Table, filters: list[Filter], work: Path, *, smallest: int, periods: dict[str, str] | None = None, tell_missing: bool = True, memory_mb: int = 384) -> Chosen:
    """The rows that pass, under the rules for small groups: no filter may keep or leave out only a few
    records, and dates move outward to safe edges. `periods` holds the interval of dates shown over time.
    `tell_missing`: a value that is not there matches nothing, rather than being refused like a rare one."""
    compiler = Compiler(table, Question(measures=[Measure(operation="count")]), raw_access=False)
    limits: dict[str, list[dt.date | None]] = {}
    rest: list[Filter] = []
    for item in filters:
        compiler.use(item.column, counting=item.compare in ("is_missing", "is_present"))
        if compiler.kind(item.column) not in TEMPORAL or item.compare not in LIMITS:
            rest.append(item)
            continue
        days = [compiler.value(item.column, v) for v in item.values]
        span = limits.setdefault(item.column, [None, None])
        if item.compare not in ("at_most", "less_than"):
            first = days[0] + dt.timedelta(days=1) if item.compare == "greater_than" else days[0]
            span[0] = max(span[0] or first, first)
        if item.compare not in ("at_least", "greater_than"):
            last = days[-1] - dt.timedelta(days=1) if item.compare == "less_than" else days[-1]
            span[1] = min(span[1] or last, last)

    # each value of a filter is looked at on its own, because a rare one could hide among common ones
    single = [[Filter(column=f.column, compare="is", values=[v]) for v in f.values] if f.compare in ("is", "is_not", "is_one_of") else [f] for f in rest]
    passed = iter(matching(table, [s for group in single for s in group], work, raw_access=False, memory_mb=memory_mb))
    parts = [[next(passed) for _ in group] for group in single]
    everything = pl.repeat(True, table.height, eager=True, dtype=pl.Boolean)
    masks = []
    for item, found in zip(rest, parts, strict=True):
        mask = found[0]
        for other in found[1:]:
            mask = mask | other
        masks.append(~mask if item.compare == "is_not" else mask)
    keep = everything
    for mask in masks:
        keep = keep & mask

    inside, settled, notes = everything, list(rest), []
    for column, (start, end) in limits.items():
        dates = table.typed(column).cast(pl.Date)
        if not (start and end and start > end):
            safe = small_groups.widen(dates.filter(keep), start, end, smallest, (periods or {}).get(column))
            if safe != (start, end):
                notes.append(f"Dates were widened to {' to '.join(f'{d.day} {d:%b %Y}' for d in safe if d)}, so that a few records cannot be singled out.")
            start, end = safe
        within = dates.is_between(start or dt.date.min, end or dt.date.max).fill_null(False)
        inside = inside & within
        words = [d.isoformat() for d in (start, end) if d]
        settled.append(Filter(column=column, compare="between" if len(words) == 2 else "at_least" if start else "at_most", values=list(words)))

    for index, (item, found) in enumerate(zip(rest, parts, strict=True)):
        others = inside
        for mask in masks[:index] + masks[index + 1:]:
            others = others & mask
        if item.compare in ("is", "is_not", "is_one_of"):
            for value, mask in zip(item.values, found, strict=True):
                count = int((others & mask).sum())
                if small_groups.few(count, smallest) or (count == 0 and not tell_missing):
                    raise LunaError(ErrorCode.INSUFFICIENT_EVIDENCE, f"“{str(value)[:60]}” has fewer than {smallest} records here, so it cannot be used as a filter.")
        if small_groups.few(int((others & ~masks[index]).sum()), smallest):
            raise LunaError(ErrorCode.INSUFFICIENT_EVIDENCE, f"The filter on “{item.column}” leaves out fewer than {smallest} records, and the difference would show them. Leave it away.")
    return Chosen(keep & inside, settled, notes)


def _source(compiler: Compiler, work: Path, *, numbered: bool = False) -> str:
    """Write the columns a question uses under neutral names, and say how a statement reads them."""
    table, path = compiler.table, work / "question.parquet"
    columns = [table.typed(c).cast(DTYPES.get(table.type(c), pl.String()), strict=False).alias(alias) for c, alias in compiler.used.items()]
    pl.DataFrame(columns or [table.rows().alias("c0")]).write_parquet(path)
    return f"read_parquet('{path.resolve().as_posix().replace(chr(39), chr(39) * 2)}'{', file_row_number = true' if numbered else ''})"


def connect(directory: Path, memory_mb: int) -> duckdb.DuckDBPyConnection:
    """A database that can open files in one directory and nothing else, with its settings locked."""
    conn = duckdb.connect(":memory:")
    folder = directory.resolve().as_posix().rstrip("/") + "/"
    conn.execute(f"SET memory_limit = '{int(memory_mb)}MB'")
    conn.execute("SET threads = 2")
    conn.execute("SET temp_directory = ''")
    conn.execute("SET autoinstall_known_extensions = false")
    conn.execute("SET autoload_known_extensions = false")
    conn.execute(f"SET allowed_directories = ['{folder.replace(chr(39), chr(39) * 2)}']")
    conn.execute("SET enable_external_access = false")
    conn.execute("SET lock_configuration = true")
    return conn


def _plain(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, float):
        return round(value, 6) if math.isfinite(value) else None
    return int(value) if isinstance(value, bool) else value


def answer(table: Table, question: Question, work: Path, *, raw_access: bool, smallest: int, scope: str, memory_mb: int = 384) -> Answer:
    safe: list[str] = []
    if question.filters and not raw_access:  # someone who may read every row has nothing to work out
        intervals = {g.column: INTERVAL[g.period] for g in question.group_by if g.period}
        chosen = choose(table, question.filters, work, smallest=smallest, periods=intervals, memory_mb=memory_mb)
        question, safe = question.model_copy(update={"filters": chosen.filters}), chosen.notes
    compiler = Compiler(table, question, raw_access=raw_access)
    # Parameters are bound in the order they appear: measures, then filters.
    measures = [compiler.measure(m) for m in question.measures]
    groups = [compiler.group(g) for g in question.group_by]
    measure_values, compiler.parameters = compiler.parameters, []
    conditions = [compiler.where(f) for f in question.filters]
    filter_values = compiler.parameters

    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    source = _source(compiler, work)
    keys = ", ".join(f"{sql} AS g{i}" for i, (sql, _) in enumerate(groups))
    picked = ", ".join(f"{sql} AS m{i}, {rests} AS n{i}" for i, (sql, rests, _) in enumerate(measures))
    names = ", ".join(f"g{i}" for i in range(len(groups)))
    statement = f"SELECT {keys + ', ' if keys else ''}{picked}, count(*) AS n FROM {source}{where}"  # noqa: S608  built only from fixed text and c0, c1, ...
    if groups:
        statement += f" GROUP BY {names}"
    conn = connect(work, memory_mb)
    try:
        matched = conn.execute(f"SELECT count(*) FROM {source}{where}", filter_values).fetchone()[0]  # noqa: S608
        if matched == 0:
            found = []
        elif matched < smallest:
            raise LunaError(ErrorCode.INSUFFICIENT_EVIDENCE, f"Fewer than {smallest} rows match, so no figures are shown. This protects the people and records behind them.")
        else:
            found = conn.execute(statement, [*measure_values, *filter_values]).fetchall()
    except duckdb.Error:
        raise LunaError(ErrorCode.INTERNAL, "This question could not be worked out.") from None
    finally:
        conn.close()

    k, notes = len(groups), safe
    timed = any(c.kind in ("period", "range") for _, c in groups)
    whole = [row for row in found if not any(v is None for v in row[:k])]
    if timed or raw_access:
        shown_groups = {id(row) for row in whole if row[-1] >= smallest}
    else:  # a lone hidden group could be worked out from the total
        shown_groups = {id(whole[i]) for i in small_groups.named([row[-1] for row in whole], smallest, len(whole))}
    lines: list[tuple[list[Any], int]] = []
    hidden = ungrouped = 0
    for row in found:
        if any(v is None for v in row[:k]):
            ungrouped += row[-1]
            continue
        if id(row) not in shown_groups:
            hidden += 1
            continue
        values = [row[k + 2 * i] if row[k + 2 * i + 1] >= smallest else None for i in range(len(measures))]
        lines.append(([_plain(v) for v in (*row[:k], *values)], row[-1]))

    def by_group(line: tuple[list[Any], int]) -> tuple:
        return tuple((isinstance(v, str), v) for v in line[0][:k])

    lines.sort(key=by_group)
    if groups and not timed and question.order != "group":
        # Lines without a figure go last, whichever way the rest is sorted.
        sign = -1 if question.order == "largest" else 1
        lines.sort(key=lambda line: (line[0][k] is None, sign * line[0][k] if isinstance(line[0][k], int | float) else 0))
    more = max(0, len(lines) - question.limit)
    lines = (lines[-question.limit:] if timed else lines[: question.limit])
    if ungrouped:
        notes.append(f"{plural(ungrouped, 'row')} without a usable {' or '.join(g.column for g in question.group_by)} left out.")
    if hidden:
        notes.append(f"{plural(hidden, 'group')} hidden, to protect groups with fewer than {smallest} rows.")
    if any(v is None for values, _ in lines for v in values[k:]):
        notes.append(f"A figure that rests on fewer than {smallest} rows is left empty.")
    if more:
        notes.append(f"{plural(more, 'more group')} not shown.")
    contract = table.ctx.prediction_contract
    if contract and contract.target_column in compiler.used:
        notes.append("This uses every row, including those kept aside to test a model, so do not use it to choose a model's inputs.")
    shown = [*(c for _, c in groups), *(c for *_, c in measures)]
    result = Answer(columns=shown, rows=[v for v, _ in lines], counts=[n for _, n in lines], matched=matched, total=table.height, smallest_group=smallest,
                    hidden_groups=hidden, more_groups=more, scope=scope, described=compiler.described(), notes=notes)
    close = nearby(compiler, question, smallest) if matched == 0 else []
    return result.model_copy(update={"chart": chart(result, question), "suggestions": close})


def nearby(compiler: Compiler, question: Question, smallest: int) -> list[str]:
    """Categories spelled like one that matched nothing. Rare ones are not suggested, because that would reveal them."""
    found: list[str] = []
    for item in question.filters:
        if item.compare not in ("is", "is_one_of") or compiler.kind(item.column) not in GROUPING or compiler.private(item.column):
            continue
        counts = compiler.table.typed(item.column).drop_nulls().alias("v").value_counts()
        common = {str(v).casefold(): str(v) for v, n in counts.iter_rows() if n >= smallest}
        for value in item.values:
            text = str(value).strip().casefold()
            if text not in common:
                near = difflib.get_close_matches(text, common, n=3, cutoff=0.6) or [k for k in common if text and (text in k or k in text)][:3]
                found += [common[k] for k in near if common[k] not in found]
    return found[:5]


def chart(result: Answer, question: Question) -> ChartSpec | None:
    """A drawing of the first measure, in the form the results page already draws."""
    groups = [c for c in result.columns if c.kind != "measure"]
    k = len(groups)
    if not 1 <= k <= 2 or len(result.rows) < 2 or result.columns[k].type != "number":
        return None
    first, measure, period = groups[0], result.columns[k], groups[0].kind == "period"
    if k == 2 and groups[1].kind == "period":
        return None
    rows = []
    for values, n in zip(result.rows, result.counts, strict=True):
        x, y = values[0], values[k]
        if x is None or y is None:
            continue
        end = float(x) + float(question.group_by[0].width or 0) if first.kind == "range" and k == 1 else None
        rows.append(ChartRow(x=x if first.kind != "group" else str(x)[:80], x2=end, y=y, n=n, series=str(values[1])[:80] if k == 2 else None))
    if len(rows) < 2:
        return None
    return ChartSpec(
        id="answer", kind="line" if period else "histogram" if first.kind == "range" and k == 1 else "bar", title=result.described[:300], question=result.described[:300],
        x=Axis(field=first.source or first.label, label=first.label, unit=first.unit, type="temporal" if period else "quantitative" if first.kind == "range" and k == 1 else "nominal"),
        y=Axis(field=measure.source or "rows", label=measure.label, unit=measure.unit, type="quantitative"), series_label=groups[1].label if k == 2 else None,
        rows=rows, denominator=result.matched, denominator_label="matching rows", suppressed_groups=result.hidden_groups, caveat=" ".join(result.notes) or None,
        score=0, source_columns=[c.source for c in result.columns if c.source],
    )


def describe(table: Table) -> dict[str, Any]:
    """The columns a person can ask about. Names and types only."""
    return {"rows": table.height, "columns": [
        {"name": c, "type": table.type(c), "private": table.type(c) in ("identifier", "text") or table.is_private(c)} for c in table.columns]}


@job
def run(ctx: JobContext) -> JobResult:
    """`table` is a run's cleaned table. `raw` is an uploaded file, read by the same reader every run starts with."""
    path = ctx.inputs.get("table", [None])[0]
    if path is None:
        inspect.run(JobContext(node_id="inspect", inputs=ctx.inputs, params={"delimiter": "auto", "max_reject_fraction": 0.5}, out_dir=ctx.out_dir,
                               data_contract=ctx.data_contract, prediction_contract=None, policy=ctx.policy, budget=ctx.budget, limits=ctx.limits,
                               file_format=ctx.file_format))
        path = ctx.out_dir / "table.parquet"
    table = Table(ctx, path)
    if ctx.params["question"] is None:
        text = json.dumps(describe(table))
    else:
        text = answer(table, Question.model_validate(ctx.params["question"]), ctx.out_dir, raw_access=ctx.params["raw_access"], smallest=ctx.policy.min_group_size,
                      scope=ctx.params["scope"], memory_mb=max(128, ctx.budget.max_memory_mb // 2)).model_dump_json()
    for leftover in ctx.out_dir.iterdir():
        leftover.unlink()
    (ctx.out_dir / "answer.json").write_text(text, encoding="utf-8")
    return JobResult(outputs=[OutputFile(name="answer.json", kind=ArtifactKind.INSIGHTS, media_type="application/json", sensitivity=Sensitivity.AGGREGATE)])
