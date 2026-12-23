"""When a trigger fires: a clock time in a named time zone, kept as one cron expression.

The orchestrator's schedules do the firing. The calculation here checks what a person enters and
shows the next times; tests hold it to what the orchestrator does when clocks change. One difference
is known: a clock time that comes twice, when clocks go back, is shown twice but in some zones starts once.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from .contracts import Strict

FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day of the month", 1, 31), ("month", 1, 12), ("day of the week", 0, 6))
MOST_PER_HOUR = 4


def parse_cron(text: str) -> list[set[int]]:
    """Five fields of numbers, lists, ranges and steps. Raises ValueError with a sentence for the person."""
    parts = text.split()
    if len(parts) != 5:
        raise ValueError("Give five parts: minute, hour, day of the month, month and day of the week.")
    out = []
    for part, (name, low, high) in zip(parts, FIELDS, strict=True):
        values: set[int] = set()
        for item in part.split(","):
            match = re.fullmatch(r"(?:\*|(\d{1,2})(?:-(\d{1,2}))?)(?:/(\d{1,2}))?", item)
            if not match:
                raise ValueError(f"The {name} part can only hold numbers, *, commas, - and /.")
            first, last, step = (int(g) if g else None for g in match.groups())
            start = low if first is None else first
            end = high if first is None or (last is None and step) else first if last is None else last
            if not low <= start <= end <= high or step == 0:
                raise ValueError(f"The {name} part must stay between {low} and {high}.")
            values |= set(range(start, end + 1, step or 1))
        out.append(values)
    if parts[2] != "*" and parts[4] != "*":
        raise ValueError("Choose days of the month or days of the week, not both.")
    if len(out[0]) > MOST_PER_HOUR:
        raise ValueError(f"A schedule can start at most {MOST_PER_HOUR} times an hour.")
    return out


class Schedule(Strict):
    every: Literal["hour", "day", "week", "cron"]
    minute: int = Field(0, ge=0, le=59)
    hour: int = Field(0, ge=0, le=23, description="Used for day and week")
    weekday: int = Field(1, ge=0, le=6, description="Used for week; 0 is Sunday")
    cron: str | None = Field(None, max_length=100, description="Used for cron: minute, hour, day of month, month, day of week")
    time_zone: str = Field("UTC", min_length=1, max_length=60, examples=["Europe/Paris"])

    @model_validator(mode="after")
    def _check(self) -> Schedule:
        try:
            ZoneInfo(self.time_zone)
        except (OSError, ValueError, KeyError):
            raise ValueError("Choose a time zone from the list.") from None
        if (self.every == "cron") != (self.cron is not None):
            raise ValueError("Give a cron expression, or choose an hour, a day or a week.")
        try:
            first = next(self.after(datetime(2024, 1, 1, tzinfo=UTC)), None)
        except OverflowError:
            first = None
        if first is None:
            raise ValueError("This schedule would never start.")
        return self

    @property
    def expression(self) -> str:
        return self.cron if self.cron is not None else {
            "hour": f"{self.minute} * * * *", "day": f"{self.minute} {self.hour} * * *", "week": f"{self.minute} {self.hour} * * {self.weekday}",
        }[self.every]

    def after(self, moment: datetime) -> Iterator[datetime]:
        """The times that follow, in UTC. A clock time that a day skips is left out."""
        minutes, hours, days, months, weekdays = parse_cron(self.expression)
        zone = ZoneInfo(self.time_zone)
        day = moment.astimezone(zone).date()
        for _ in range(366 * 5):
            if day.month in months and day.day in days and day.isoweekday() % 7 in weekdays:
                found = set()
                for hour in hours:
                    for minute in minutes:
                        for fold in (0, 1):  # when clocks go back, the same time comes twice
                            local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone, fold=fold)
                            instant = local.astimezone(UTC)
                            if instant > moment and instant.astimezone(zone).replace(tzinfo=None) == local.replace(tzinfo=None):
                                found.add(instant)
                yield from sorted(found)
            day += timedelta(days=1)
