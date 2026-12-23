"""The rules that keep a small group of records from showing. Answers in the chat, findings and dashboards all use them.

Hiding a small group is not enough: whoever knows the total can subtract what is shown. So what is
hidden must itself be large enough, and a filter must neither keep nor leave out only a few records.
Nothing here knows how a question is written or how an answer is drawn.
"""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl


def named(sizes: list[int], smallest: int, most: int) -> list[int]:
    """Which groups may be shown by name, as positions in `sizes`, which is in order of importance.
    The others belong together, and are none at all or at least `smallest` records."""
    large = [i for i, n in enumerate(sizes) if n >= smallest]
    shown = large[: most + 1 if len(large) == len(sizes) == most + 1 else most]  # no “all others” for a single group
    rest = sum(sizes) - sum(sizes[i] for i in shown)
    while 0 < rest < smallest and shown:
        least = min(shown, key=lambda i: sizes[i])
        shown.remove(least)
        rest += sizes[least]
    return shown


def few(count: int, smallest: int) -> bool:
    return 0 < count < smallest


def widen(dates: pl.Series, start: date | None, end: date | None, smallest: int, interval: str | None = None) -> tuple[date | None, date | None]:
    """Move limits outward to fixed edges that do not depend on the question: days when every day has
    enough records, otherwise months (or weeks when there are few months), joined until they hold enough.
    With an interval, for figures over time, whole periods are taken, so a limit never changes the value of a period."""
    days = dates.drop_nulls().alias("d").value_counts().sort("d")
    if days.is_empty():
        return start, end
    step = "1d"
    if days["count"].min() < smallest:  # type: ignore[operator]
        step = "1w" if (days["d"][-1] - days["d"][0]).days < 120 else "1mo"
    parts = days.group_by(pl.col("d").dt.truncate(step), maintain_order=True).agg(pl.col("count").sum())
    blocks: list[tuple[date, date]] = []
    first, running = None, 0
    for day, n in parts.iter_rows():
        first, running = first or day, running + n
        if running >= smallest:
            blocks.append((first, last_day(day, step)))
            first, running = None, 0
    if first and blocks:  # the remainder is too small to stand alone
        blocks[-1] = (blocks[-1][0], last_day(parts["d"][-1], step))
    if start:
        start = next((a for a, b in blocks if a <= start <= b), start)
        start = pl.Series([start]).dt.truncate(interval)[0] if interval else start
    if end:
        end = next((b for a, b in blocks if a <= end <= b), end)
        end = last_day(pl.Series([end]).dt.truncate(interval)[0], interval) if interval else end
    return start, end


def last_day(day: date, step: str) -> date:
    """The last day of the period that starts on `day`."""
    return pl.Series([day]).dt.offset_by(step)[0] - timedelta(days=1)
