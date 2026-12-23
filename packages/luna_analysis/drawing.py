"""What one chart shows. The board works with this; everywhere else a question is a `luna_domain.questions.Question`.

`Board.read` turns a question into a drawing and `Board.write` turns it back, so only questions are stored or sent.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from luna_domain.contracts import Strict
from luna_domain.questions import MAX_ROWS, Filter

How = Literal["count", "sum", "average", "median", "spread"]
Period = Literal["auto", "day", "week", "month", "quarter", "year"]


class Drawing(Strict):
    how: How = "count"
    measure: str | None = Field(None, description="The number to measure. None only when counting records")
    over_time: bool = False
    period: Period = "auto"
    time: str | None = Field(None, description="Date column for the periods. None: the main one")
    split: str | None = Field(None, description="Groups to compare. Together with over_time, one line per group")
    filters: list[Filter] = Field(default_factory=list)
    width: float | None = Field(None, gt=0, description="Of the bars of a spread. None: chosen from the values")
    most: int = Field(MAX_ROWS, ge=1, description="Groups to name, or the last periods to draw")

    @model_validator(mode="after")
    def _check(self) -> Drawing:
        if (self.measure is None) != (self.how == "count"):
            raise ValueError("choose a number to measure, or count records")
        if self.how == "spread" and (self.over_time or self.split):
            raise ValueError("the spread of one number is shown on its own")
        if self.how != "spread" and not (self.over_time or self.split):
            raise ValueError("choose what to compare, or a period")
        if self.measure and self.measure == self.split:
            raise ValueError("a number cannot be split by itself")
        return self

    def columns(self) -> list[str]:
        return [c for c in (self.measure, self.split, self.time, *(f.column for f in self.filters)) if c]
