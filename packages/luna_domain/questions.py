"""A question about data, as a form. Nothing here is SQL, and nothing a model writes becomes SQL.

The person sees the result with its real categories. A model sees it through `for_model`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .contracts import Strict
from .views import ChartSpec

Column = str
Scalar = str | float | bool
Operation = Literal["count", "count_distinct", "count_missing", "sum", "average", "median", "p90", "min", "max", "rate"]
Compare = Literal["is", "is_not", "is_one_of", "greater_than", "at_least", "less_than", "at_most", "between", "is_missing", "is_present"]
Bucket = Literal["day", "week", "month", "quarter", "year"]
MAX_ROWS = 200


class Measure(Strict):
    """What to work out for each group."""

    operation: Operation = Field(description="rate = share of rows where the column equals `value`, in percent")
    column: Column | None = Field(None, max_length=300, description="Not needed for count")
    value: Scalar | None = Field(None, description="Only for rate")

    @model_validator(mode="after")
    def _complete(self) -> Measure:
        if (self.column is None) != (self.operation == "count"):
            raise ValueError("count takes no column; every other operation needs one")
        if (self.value is None) == (self.operation == "rate"):
            raise ValueError("rate needs a value, and no other operation takes one")
        return self


class Group(Strict):
    """Split rows by a column. A date column needs a period; a number may be cut into steps of a width."""

    column: Column = Field(max_length=300)
    period: Bucket | None = Field(None, description="For date columns")
    width: float | None = Field(None, gt=0, description="For number columns, e.g. 1000 gives 0-1000, 1000-2000")


class Filter(Strict):
    column: Column = Field(max_length=300)
    compare: Compare
    values: list[Scalar] = Field(default_factory=list, max_length=50, description="Dates as YYYY-MM-DD. Two values for between, none for is_missing and is_present")

    @model_validator(mode="after")
    def _complete(self) -> Filter:
        most = {"is_missing": 0, "is_present": 0, "between": 2, "is_one_of": 50}.get(self.compare, 1)
        least = {"is_one_of": 1}.get(self.compare, most)
        if not least <= len(self.values) <= most:
            raise ValueError(f"{self.compare} needs {least if least == most else f'{least} to {most}'} value(s)")
        return self


class Question(Strict):
    measures: list[Measure] = Field(min_length=1, max_length=4)
    group_by: list[Group] = Field(default_factory=list, max_length=2)
    filters: list[Filter] = Field(default_factory=list, max_length=8)
    order: Literal["largest", "smallest", "group"] = Field("largest", description="By the first measure, or in group order. Periods are always in time order")
    limit: int = Field(20, ge=1, le=MAX_ROWS)

    @model_validator(mode="after")
    def _distinct(self) -> Question:
        if len({g.column for g in self.group_by}) != len(self.group_by):
            raise ValueError("group by each column once")
        return self


class AnswerColumn(Strict):
    label: str
    source: Column | None = None
    kind: Literal["group", "period", "range", "measure"]
    type: Literal["text", "number", "date"]
    unit: str | None = None
    percent: bool = False
    private: bool = Field(False, description="Personal, sensitive, identifier or free text")


class Answer(Strict):
    """Aggregates only. Groups below the smallest allowed size are already gone."""

    columns: list[AnswerColumn]
    rows: list[list[str | float | int | None]] = Field(max_length=MAX_ROWS)
    counts: list[int] = Field(description="Rows of data behind each line")
    matched: int = Field(description="Rows of data that passed the filters")
    total: int = Field(description="Rows of data in the table")
    smallest_group: int
    hidden_groups: int = 0
    more_groups: int = 0
    scope: str
    described: str = Field(description="The question in words, written by our code")
    notes: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list, description="Categories close to one that matched nothing")
    chart: ChartSpec | None = None
