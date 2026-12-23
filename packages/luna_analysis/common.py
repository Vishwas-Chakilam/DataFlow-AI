"""Shared table access, type inference and artifact writing for the analysis jobs.

A table is a Parquet file with the source columns, `_luna_row` (1-based source row number)
and, after standardization, `<column>__raw` (source text) and `<column>__status`. Jobs read it
through `Table`, which works before or after standardization and loads one column at a time.
"""

from __future__ import annotations

import functools
import json
import re
import tempfile
import traceback
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import polars as pl
from pydantic import BaseModel

from luna_domain import fields
from luna_domain.contracts import Limits, Sensitivity, TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.labels import NEGATIVE, POSITIVE, UNDECLARED, classify_labels
from luna_domain.planning import LogicalType
from luna_domain.receipts import ArtifactKind, OutputFile, RowCounts

RESERVED_PREFIX = "_luna_"
ROW = "_luna_row"
RAW = "__raw"
STATUS = "__status"
_META = "luna_table"
CHUNK_CELLS = 1_000_000
ROW_GROUP = 50_000

NUMERIC = ("number", "integer")
TEMPORAL = ("date", "datetime")
GROUPING = ("category", "boolean")
DTYPES: dict[str, pl.DataType] = {
    "number": pl.Float64(), "integer": pl.Int64(), "date": pl.Date(), "datetime": pl.Datetime("us"),
}
NULL_STATUSES = (fields.ABSENT, fields.UNKNOWN, fields.INAPPLICABLE)


# ---------------------------------------------------------------- jobs and artifacts


def job(function: Callable[[JobContext], Any]) -> Callable[[JobContext], Any]:
    """Let LunaError through; replace anything else, whose text could hold cell values."""

    @functools.wraps(function)
    def wrapper(ctx: JobContext) -> Any:
        try:
            return function(ctx)
        except LunaError:
            raise
        except MemoryError:
            raise LunaError(ErrorCode.RESOURCE_EXHAUSTED, "This stage ran out of memory.") from None
        except (Exception, pl.exceptions.PanicException) as exc:
            frames = [f for f in traceback.extract_tb(exc.__traceback__) if "luna_analysis" in f.filename]
            where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "unknown"
            details = {"type": type(exc).__name__, "where": where}
        raise LunaError(ErrorCode.INTERNAL, "This stage failed unexpectedly.", details=details)

    return wrapper


def write_json(ctx: JobContext, name: str, view: BaseModel, kind: ArtifactKind, *, port: str | None = None,
               sensitivity: Sensitivity = Sensitivity.AGGREGATE) -> OutputFile:
    (ctx.out_dir / name).write_text(view.model_dump_json(indent=1), encoding="utf-8")
    return OutputFile(name=name, kind=kind, media_type="application/json", sensitivity=sensitivity, port=port)


def table_output(name: str = "table.parquet", kind: ArtifactKind = ArtifactKind.TABLE, port: str | None = "table") -> OutputFile:
    return OutputFile(name=name, kind=kind, media_type="application/vnd.apache.parquet",
                      sensitivity=Sensitivity.RESTRICTED, port=port)


def conserved(**counts: int) -> RowCounts:
    try:
        return RowCounts(**counts)
    except ValueError:
        raise LunaError(ErrorCode.ROW_CONSERVATION_FAILED, "Some rows were not accounted for, so this stage was stopped.") from None


def neutralize(cell: str) -> str:
    """Stop a spreadsheet from running a cell as a formula when a CSV is opened."""
    return "'" + cell if cell.lstrip(" ")[:1] in ("=", "+", "-", "@", "\t", "\r") else cell


class PartWriter:
    """Write a table in bounded chunks, then join the parts into one Parquet file."""

    def __init__(self, ctx: JobContext):
        self._dir = tempfile.TemporaryDirectory(dir=ctx.out_dir, prefix="parts-", ignore_cleanup_errors=True)
        self._parts: list[Path] = []

    def __enter__(self) -> PartWriter:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._dir.cleanup()

    def write(self, frame: pl.DataFrame) -> None:
        path = Path(self._dir.name) / f"{len(self._parts):06d}.parquet"
        frame.write_parquet(path, compression="lz4")
        self._parts.append(path)

    def finish(self, path: Path, columns: list[str], metadata: dict[str, str] | None = None) -> None:
        """Columns missing from a part (sparse JSON fields) become empty text."""
        frame = pl.concat([pl.scan_parquet(p) for p in self._parts], how="diagonal").select(columns)
        if metadata is None:
            frame = frame.with_columns(pl.col(pl.String).fill_null(""))
        frame.sink_parquet(path, row_group_size=ROW_GROUP, metadata=metadata)


# ---------------------------------------------------------------- type inference


_FREE_TEXT = {"note", "notes", "remark", "remarks", "comment", "comments", "description", "memo", "message", "feedback", "details"}
_ID_END = {"id", "ids", "uuid", "guid"}
_CODE_END = {"code", "number", "no", "ref", "reference", "zip", "zipcode", "postcode", "postal", "sku", "key", "account", "serial"}
_PHONE = {"phone", "mobile", "telephone", "tel", "fax"}
_QUANTITY = {"count", "qty", "quantity", "num", "total", "days", "amount"}
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_VALUE = re.compile(r"^(?:\+\d[\d\s().-]{7,18}|\(\d{3}\)\s?\d{3}[ -]\d{4}|\d{3}-\d{3}-\d{4})$")
_WHOLE = r"^[+-]?(?:\d{1,15}|\d{1,3}(?:,\d{2,3}){0,3},\d{3})$"  # at most 15 digits, which a float holds exactly
_SAMPLE = 4000


def tokens(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [t for t in re.split(r"[^0-9a-z]+", spaced.lower()) if t]


@dataclass(frozen=True)
class TypeGuess:
    logical_type: LogicalType
    confidence: float
    note: str | None = None


def value_counts(raw: pl.Series) -> pl.DataFrame:
    """Distinct source texts and how often each occurs, in a stable order."""
    return raw.alias("value").to_frame().group_by("value").agg(pl.len().alias("count")).sort("value")


def infer_type(counts: pl.DataFrame, name: str, *, order: str | None = None, forced_id: bool = False) -> TypeGuess:
    """Guess what a column holds from its distinct texts. Never reads a value into the result."""
    missing = fields.UNKNOWN_TOKENS | fields.INAPPLICABLE_TOKENS | {""}
    present = counts.with_columns(text=pl.col("value").str.strip_chars()).filter(
        ~pl.col("text").str.to_lowercase().is_in(list(missing))
    )
    if present.is_empty():
        return TypeGuess("empty", 1.0)
    if forced_id:
        return TypeGuess("identifier", 1.0, "Declared as an identifier.")
    total = int(present["count"].sum())
    words = tokens(name)
    last = words[-1] if words else ""

    def share_matching(pattern: str) -> float:
        return int(present.filter(pl.col("text").str.contains(pattern))["count"].sum()) / total

    step = max(1, present.height // _SAMPLE)
    sample = present.gather_every(step)
    texts, weights = sample["text"].to_list(), sample["count"].to_list()
    sampled = sum(weights)

    def share(test: Callable[[str], bool]) -> float:
        return sum(w for t, w in zip(texts, weights, strict=True) if test(t)) / sampled

    digits = share_matching(r"^\d+$")
    if share(lambda t: bool(_EMAIL.match(t))) >= 0.5:
        return TypeGuess("identifier", 0.95)
    if _PHONE & set(words) and share(lambda t: sum(c.isdigit() for c in t) >= 6) >= 0.5:
        return TypeGuess("identifier", 0.95)
    if digits >= 0.9 and share_matching(r"^0\d+$") >= 0.01:
        return TypeGuess("identifier", 0.95, "Some values start with zero, so they are kept as text.")
    if digits >= 0.9 and share_matching(r"^\d{16,}$") >= 0.01:
        return TypeGuess("identifier", 0.95, "Values are too long to be stored exactly as numbers, so they are kept as text.")
    if last in _ID_END:
        return TypeGuess("identifier", 0.95)
    if last in _CODE_END and digits >= 0.9 and (len(words) > 1 or last in {"zip", "zipcode", "postcode", "sku"}):
        return TypeGuess("identifier", 0.8, "Numeric codes are kept as text.")

    if present.height <= 20:
        lowered = {t.lower() for t in present["text"].to_list()}
        both = lowered & fields.TRUE_TOKENS and lowered & fields.FALSE_TOKENS
        if both and lowered <= fields.TRUE_TOKENS | fields.FALSE_TOKENS and not (lowered == {"0", "1"} and _QUANTITY & set(words)):
            return TypeGuess("boolean", 1.0)

    dated = share(lambda t: fields.parse_date(t, order)[1] in (fields.OK, fields.AMBIGUOUS))
    if dated >= 0.8:
        timed = share(lambda t: len(t) > 10 and parse_datetime(t)[1] == fields.OK)
        return TypeGuess("datetime", round(timed, 3)) if timed >= 0.8 else TypeGuess("date", round(dated, 3))
    numeric = share(lambda t: fields.parse_number(t)[1] == fields.OK)
    if numeric >= 0.8:
        others = present.filter(~pl.col("text").str.contains(_WHOLE))["text"].to_list()
        whole = not any(fields.parse_number(t)[1] == fields.OK for t in others)
        return TypeGuess("integer" if whole else "number", round(numeric, 3))

    distinct = present["text"].n_unique()
    if set(words) & _FREE_TEXT:
        return TypeGuess("text", 0.9)
    coded = share(lambda t: not any(c.isspace() for c in t) and any(c.isdigit() for c in t))
    if coded >= 0.9 and distinct > 20 and (distinct / total >= 0.5 or last in _CODE_END):
        return TypeGuess("identifier", 0.85)
    length = sum(len(t) * w for t, w in zip(texts, weights, strict=True)) / sampled
    if length > 60 or (distinct > 50 and distinct / total > 0.5):
        return TypeGuess("text", 0.8)
    return TypeGuess("category", 0.9)


_SENSITIVE = {
    "ssn": "a government ID", "passport": "a government ID", "aadhaar": "a government ID", "nhs": "a government ID",
    "iban": "bank details", "bank": "bank details", "routing": "bank details", "cvv": "bank details",
    "diagnosis": "health data", "medical": "health data", "health": "health data", "disability": "health data",
    "religion": "a protected characteristic", "ethnicity": "a protected characteristic",
}
_SENSITIVE_PAIRS = {
    ("social", "security"): "a government ID", ("national", "id"): "a government ID", ("tax", "id"): "a government ID",
    ("driver", "license"): "a government ID", ("drivers", "license"): "a government ID", ("driving", "licence"): "a government ID",
    ("account", "number"): "bank details", ("account", "no"): "bank details", ("credit", "card"): "bank details",
    ("card", "number"): "bank details", ("sort", "code"): "bank details", ("blood", "type"): "health data",
}
_PERSONAL = _PHONE | {"email", "mail", "surname", "firstname", "lastname", "fullname", "username", "dob", "birthday", "birthdate", "address", "street"}
_PERSON_WORDS = {"first", "last", "full", "middle", "given", "family", "contact", "customer", "client", "patient", "employee",
                 "person", "user", "member", "owner", "manager", "inspector", "driver", "student", "agent"}


def sensitivity_of(counts: pl.DataFrame, name: str) -> tuple[str, str | None]:
    """(level, reason) from the header and from values that look like contact details."""
    words = tokens(name)
    for word in words:
        if word in _SENSITIVE:
            return "sensitive", f"The name suggests {_SENSITIVE[word]}."
    for pair in zip(words, words[1:], strict=False):
        if pair in _SENSITIVE_PAIRS:
            return "sensitive", f"The name suggests {_SENSITIVE_PAIRS[pair]}."
    if set(words) & _PERSONAL or "birth" in words:
        return "personal", "The name suggests contact or personal details."
    if words and words[-1] == "name" and (len(words) == 1 or words[-2] in _PERSON_WORDS):
        return "personal", "The name suggests a person's name."
    sample = [t.strip() for t in counts["value"].gather_every(max(1, counts.height // 500)).to_list()]
    sample = [t for t in sample if fields.null_status(t) is None]
    if sample:
        if sum(bool(_EMAIL.match(t)) for t in sample) / len(sample) >= 0.2:
            return "personal", "Values look like email addresses."
        if sum(bool(_PHONE_VALUE.match(t)) for t in sample) / len(sample) >= 0.5:
            return "personal", "Values look like phone numbers."
    return "none", None


# ---------------------------------------------------------------- parsing


def case_map(counts: pl.DataFrame) -> dict[str, str]:
    """Spelling variants that differ only by case -> the most common spelling (ties: last alphabetically)."""
    spellings: Counter[str] = Counter()
    for value, count in counts.iter_rows():
        parsed, _ = fields.parse_category(value)
        if parsed is not None:
            spellings[parsed] += count
    groups: dict[str, list[str]] = {}
    for spelling in spellings:
        groups.setdefault(spelling.casefold(), []).append(spelling)
    mapping = {}
    for variants in groups.values():
        if len(variants) > 1:
            best = max(variants, key=lambda s: (spellings[s], s))
            mapping.update({v: best for v in variants if v != best})
    return mapping


def parse_datetime(text: str) -> tuple[datetime | None, str]:
    try:
        return fields.parse_datetime(text)
    except OverflowError:  # a time zone shift past year 1 or 9999
        return None, fields.INVALID


def parser(logical_type: str, order: str | None, spelling: dict[str, str]) -> Callable[[str], tuple[Any, str]]:
    """The one text -> (typed value, status) function for a column. Meaning comes from luna_domain.fields."""
    if logical_type == "number":
        return fields.parse_number
    if logical_type == "integer":
        def integer(text: str) -> tuple[int | None, str]:
            number, status = fields.parse_number(text)
            return (None if number is None else int(number)), status
        return integer
    if logical_type == "date":
        return lambda text: fields.parse_date(text, order)
    if logical_type == "datetime":
        return parse_datetime
    if logical_type in GROUPING:
        def category(text: str) -> tuple[str | None, str]:
            value, status = fields.parse_category(text)
            return (spelling.get(value, value) if value is not None else None), status
        return category
    return lambda text: (text.strip() or None, fields.null_status(text) or fields.OK)


def base_columns(names: Iterable[str]) -> list[str]:
    """Source columns only: no `_luna_*`, `__raw` or `__status` helpers."""
    return [n for n in names if not n.startswith(RESERVED_PREFIX) and not n.endswith((RAW, STATUS))]


class Table:
    """Column-at-a-time view of a stage's input table."""

    def __init__(self, ctx: JobContext, path: Path | None = None):
        self.ctx = ctx
        self.path = path or ctx.input("table")
        self.schema = pl.read_parquet_schema(self.path)
        self.columns = base_columns(self.schema)
        self.height: int = self.scan().select(pl.len()).collect().item()
        small = self.height * len(self.schema) <= CHUNK_CELLS
        self._frame = pl.read_parquet(self.path) if small else None  # opening the file per column is slow when wide
        self._parsed: tuple[str, tuple[pl.Series, pl.Series]] | None = None
        meta = json.loads(pl.read_parquet_metadata(self.path).get(_META, "{}"))
        self._types: dict[str, TypeGuess] = {c: TypeGuess(t, 1.0) for c, t in meta.get("types", {}).items()}
        self.date_order: dict[str, str] = {**ctx.data_contract.date_order, **meta.get("date_order", {})}
        self._sensitivity: dict[str, tuple[str, str | None]] = {}
        self._spelling: dict[str, dict[str, str]] = {}

    def scan(self) -> pl.LazyFrame:
        return pl.scan_parquet(self.path)

    def require(self, *names: str | None) -> None:
        for name in names:
            if name is not None and name not in self.columns:
                raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"The column “{name}” is not in this dataset.")

    def _load(self, name: str) -> pl.Series:
        return self._frame[name] if self._frame is not None else self.scan().select(name).collect().to_series()

    def rows(self) -> pl.Series:
        return self._load(ROW)

    def raw(self, column: str) -> pl.Series:
        """Source text as uploaded; empty text where nothing was given."""
        name = column + RAW if column + RAW in self.schema else column
        return self._load(name).cast(pl.String).fill_null("").alias(column)

    def counts(self, column: str) -> pl.DataFrame:
        return value_counts(self.raw(column))

    def guess(self, column: str, counts: pl.DataFrame | None = None) -> TypeGuess:
        if column not in self._types:
            data, prediction = self.ctx.data_contract, self.ctx.prediction_contract
            forced = column in (data.event_id_column, prediction.group_column if prediction else None)
            self._types[column] = infer_type(
                self.counts(column) if counts is None else counts, column, order=self.date_order.get(column), forced_id=forced
            )
        return self._types[column]

    def type(self, column: str) -> LogicalType:
        return self.guess(column).logical_type

    def sensitivity(self, column: str, counts: pl.DataFrame | None = None) -> tuple[str, str | None]:
        if column not in self._sensitivity:
            self._sensitivity[column] = sensitivity_of(self.counts(column) if counts is None else counts, column)
        return self._sensitivity[column]

    def is_private(self, column: str) -> bool:
        return self.sensitivity(column)[0] != "none"

    def spelling(self, column: str) -> dict[str, str]:
        if column not in self._spelling:
            self._spelling[column] = case_map(self.counts(column)) if self.type(column) in GROUPING else {}
        return self._spelling[column]

    def parser(self, column: str) -> Callable[[str], tuple[Any, str]]:
        return parser(self.type(column), self.date_order.get(column), self.spelling(column))

    def status(self, column: str) -> pl.Series:
        if column + STATUS in self.schema:
            return self._load(column + STATUS).alias(column)
        return self.parsed(column)[1]

    def typed(self, column: str) -> pl.Series:
        dtype = DTYPES.get(self.type(column), pl.String())
        if column + STATUS in self.schema and self.schema[column] == dtype:
            values = self._load(column)
            # identifiers and text keep markers such as "n/a" as written; they are not observed values
            return values if dtype != pl.String else pl.select(
                pl.when(self.status(column) == fields.OK).then(values)
            ).to_series().alias(column)
        return self.parsed(column)[0]

    def parsed(self, column: str) -> tuple[pl.Series, pl.Series]:
        """(typed values, statuses) computed from source text. Typed is null unless the status is ok."""
        if self._parsed and self._parsed[0] == column:
            return self._parsed[1]
        raw = self.raw(column)
        unique, parse = raw.unique(), self.parser(column)
        results = [parse(value) for value in unique.to_list()]
        statuses = [status for _, status in results]
        dtype = DTYPES.get(self.type(column), pl.String())
        values = pl.Series([value if status == fields.OK else None for value, status in results], dtype=dtype)
        result = (
            raw.replace_strict(unique, values, return_dtype=dtype).alias(column),
            raw.replace_strict(unique, pl.Series(statuses, dtype=pl.String), return_dtype=pl.String).alias(column),
        )
        self._parsed = (column, result)
        return result

    def payload(self, column: str) -> pl.Series:
        """Text used to compare two records: the typed value, or status plus trimmed source text."""
        typed, status = self.typed(column), self.status(column)
        return pl.select(
            pl.when(status == fields.OK).then(typed.cast(pl.String))
            .when(status.is_in([fields.INVALID, fields.AMBIGUOUS])).then(
                pl.concat_str(status, pl.lit("\x1f"), self.raw(column).str.strip_chars()))
            .otherwise(pl.concat_str(pl.lit("\x1f"), status))
        ).to_series().alias(column)

    def chunks(self, columns: list[str] | None = None) -> Iterator[pl.DataFrame]:
        size = min(ROW_GROUP, max(1, CHUNK_CELLS // max(1, len(columns or self.schema))))
        for offset in range(0, max(1, self.height), size):
            frame = self.scan()
            yield (frame.select(columns) if columns else frame).slice(offset, size).collect()


def table_metadata(types: dict[str, str], date_order: dict[str, str]) -> dict[str, str]:
    return {_META: json.dumps({"types": types, "date_order": date_order})}


def copy_metadata(path: Path) -> dict[str, str]:
    meta = pl.read_parquet_metadata(path)
    return {_META: meta[_META]} if _META in meta else {}


# ---------------------------------------------------------------- roles, time and labels


_AFTERWARDS = {"closed", "close", "closing", "paid", "settled", "settlement", "resolved", "resolution", "completed", "completion",
               "cancelled", "canceled", "outcome", "final", "overdue", "churned", "delivered", "returned", "refunded", "actual"}
_GENERIC = {"payment", "customer", "client", "order", "invoice", "date", "time", "is", "has", "flag", "status", "amount", "count",
            "days", "day", "total", "value", "number", "type", "name", "code", "id", "of", "in", "the", "will", "target", "label", "rate"}


def post_outcome(table: Table) -> dict[str, str]:
    """Fields that were probably filled in after the outcome -> why. Declared inputs are never listed."""
    contract, data = table.ctx.prediction_contract, table.ctx.data_contract
    declared = {data.event_id_column, data.order_column}
    outcome_words: set[str] = set()
    if contract:
        declared |= {contract.target_column, contract.prediction_time_column, contract.group_column, *contract.feature_columns}
        outcome_words = set(tokens(contract.target_column or "")) - _GENERIC
    found = {}
    for column in table.columns:
        if column in declared:
            continue
        words = set(tokens(column))
        if words & _AFTERWARDS:
            found[column] = "The name suggests it is filled in after the outcome is known."
        elif words & outcome_words:
            found[column] = "The name is close to the outcome, and it is not declared as known at prediction time."
    return found


def time_column(table: Table) -> str | None:
    """Prediction time, then the declared order column, then the most complete date column."""
    contract = table.ctx.prediction_contract
    preferred = [contract.prediction_time_column if contract else None, table.ctx.data_contract.order_column]
    later = post_outcome(table)
    dated = [c for c in table.columns if table.type(c) in TEMPORAL and not table.is_private(c)]
    usable = {c: int((table.status(c) == fields.OK).sum()) for c in dated if c not in later}
    for column in preferred:
        if usable.get(column or ""):
            return column
    best = max(usable, key=lambda c: (usable[c], -table.columns.index(c)), default=None)
    return best if best and usable[best] >= max(1, table.height / 2) else None


def period_unit(start: date, end: date, most: int = 36) -> tuple[str, str]:
    """(polars interval, word) giving a readable number of periods."""
    days = (end - start).days
    for limit, interval, word in ((21, "1d", "day"), (120, "1w", "week"), (most * 31, "1mo", "month"), (most * 92, "1q", "quarter")):
        if days <= limit:
            return interval, word
    return "1y", "year"


def period_label(value: date, word: str) -> str:
    if word == "month":
        return value.strftime("%b %Y")
    if word == "quarter":
        return f"Q{(value.month - 1) // 3 + 1} {value.year}"
    return str(value.year) if word == "year" else f"{value.day} {value.strftime('%b %Y')}"


def undeclared_outcomes(table: Table) -> int:
    """Rows whose outcome value the contract has not explained."""
    contract = table.ctx.prediction_contract
    if contract is None or contract.task is not TaskType.BINARY:
        return 0
    counts = dict(value_counts(table.raw(contract.target_column)).iter_rows())
    meaning = classify_labels(counts, contract)
    return sum(n for value, n in counts.items() if meaning[value] == UNDECLARED)


def label_counts(table: Table, keep: pl.Series | None = None) -> tuple[int, int | None]:
    """(rows with a usable outcome, rows in the smaller class; None when the goal is not yes or no)."""
    contract = table.ctx.prediction_contract
    assert contract is not None
    if contract.target_column is None:  # grouping, unusual records or counting: every row is usable
        return (table.height if keep is None else int(keep.sum())), None
    raw = table.raw(contract.target_column)
    counts = dict(value_counts(raw if keep is None else raw.filter(keep)).iter_rows())
    if contract.task is TaskType.MULTICLASS:
        return sum(n for value, n in counts.items() if fields.parse_category(value)[1] == fields.OK), None
    if contract.task is not TaskType.BINARY:
        return sum(n for value, n in counts.items() if fields.parse_number(value)[1] == fields.OK), None
    meaning = classify_labels(counts, contract)
    positive, negative = (sum(n for value, n in counts.items() if meaning[value] == wanted) for wanted in (POSITIVE, NEGATIVE))
    return positive + negative, min(positive, negative)


def check_limits(limits: Limits, *, rows: int = 0, expanded: int = 0) -> None:
    if rows > limits.max_rows:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"This file has more than {limits.max_rows:,} rows.")
    if expanded > limits.max_expanded_bytes:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, "This file is too large once it is unpacked.")


def plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"
