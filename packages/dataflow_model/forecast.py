"""Turn dated records into one value per period, and look ahead. Needs numpy only.

Every learned forecaster answers one question: given the last few periods, what is the next value?
Longer forecasts repeat that step, feeding each answer back in.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np

from .features import parse_column

SEASON = {"day": 7, "week": 52, "month": 12}
WINDOW = {"day": 14, "week": 13, "month": 12}
CHANNELS = 3
Step = Callable[[np.ndarray], np.ndarray]


MAX_PERIODS = 20_000


class Series(NamedTuple):
    starts: np.ndarray  # datetime64[D], the first day of each period, without holes
    values: np.ndarray
    records: np.ndarray  # how many records are behind each value
    dropped: int  # records without a readable date or value
    far: int  # records dated far away from all others, most likely typing mistakes
    partial: int  # periods at either end that the records cover only in part, left out


def _floor(days: np.ndarray, period: str) -> np.ndarray:
    if period == "month":
        return days.astype("datetime64[M]").astype("datetime64[D]")
    if period == "week":  # weeks start on Monday; day 0 was a Thursday
        return days - ((days.astype(np.int64) + 3) % 7).astype("timedelta64[D]")
    return days


def following(start: np.datetime64, period: str, count: int) -> np.ndarray:
    """The first days of the next `count` periods after the one that starts at `start`."""
    steps = np.arange(1, count + 1)
    if period == "month":
        return (start.astype("datetime64[M]") + steps).astype("datetime64[D]")
    return start.astype("datetime64[D]") + steps * (7 if period == "week" else 1)


def _plausible(days: np.ndarray) -> np.ndarray:
    """One date typed as 1924 must not add a century of empty periods."""
    number = days.astype(np.int64)
    low, high = np.percentile(number, [1, 99])
    room = max((high - low) / 2, 31)
    return (number >= low - room) & (number <= high + room)


def _partial_ends(days: np.ndarray, starts: np.ndarray, place: np.ndarray, period: str) -> tuple[int, int]:
    """How many periods to leave out at the start and end. A month that has just begun would look like a sudden drop.

    Judged against how the other periods are filled, so records always dated the 1st, or never on a weekend, are fine.
    """
    if period == "day" or len(starts) < 6:
        return 0, 0
    inside = (days - starts[place]).astype(np.int64)
    first, last = np.full(len(starts), 99), np.full(len(starts), -1)
    np.minimum.at(first, place, inside)
    np.maximum.at(last, place, inside)
    middle = np.flatnonzero(last >= 0)[1:-1]
    if not len(middle):
        return 0, 0
    return int(first[0] > np.percentile(first[middle], 95)), int(last[-1] < np.percentile(last[middle], 5))


def read_series(dates: Sequence[str | None], numbers: Sequence[str | None] | None, period: str, aggregate: str,
                date_order: str | None = None) -> Series:
    """One value per period from raw text. Periods without records count as zero, or repeat the last average."""
    days = parse_column(dates, "date", date_order).values
    amounts = np.ones(len(days)) if numbers is None else parse_column(numbers, "number").values
    keep = ~np.isnat(days) & ~np.isnan(amounts)
    dropped, days, amounts = int(len(days) - keep.sum()), days[keep], amounts[keep]
    if not len(days):
        return Series(np.array([], dtype="datetime64[D]"), np.array([]), np.array([], dtype=int), dropped, 0, 0)
    near = _plausible(days)
    far, days, amounts = int(len(days) - near.sum()), days[near], amounts[near]
    each = _floor(days, period)
    first, last = each.min(), each.max()
    count = int((last - first).astype(np.int64)) // {"day": 1, "week": 7, "month": 28}[period] + 1
    if count > MAX_PERIODS:
        raise ValueError(f"The dates cover more than {MAX_PERIODS:,} {period}s. Choose a longer period.")
    starts = np.concatenate([[first], following(first, period, count)])
    starts = starts[starts <= last]
    place = np.searchsorted(starts, each)
    records = np.bincount(place, minlength=len(starts))
    values = np.bincount(place, amounts, minlength=len(starts))
    if aggregate == "average":
        values = np.divide(values, records, out=np.full(len(starts), np.nan), where=records > 0)
        for i in range(1, len(values)):
            if np.isnan(values[i]):
                values[i] = values[i - 1]
    skip, trim = _partial_ends(days, starts, place, period)
    part = slice(skip, len(starts) - trim)
    return Series(starts[part], values[part], records[part], dropped, far, skip + trim)


def phase(starts: np.ndarray, period: str) -> np.ndarray:
    """Place in the season as a share from 0 to 1."""
    days = starts.astype("datetime64[D]")
    if period == "day":
        return ((days.astype(np.int64) + 3) % 7) / 7
    if period == "month":
        return (days.astype("datetime64[M]").astype(np.int64) % 12) / 12
    return ((days - days.astype("datetime64[Y]").astype("datetime64[D]")).astype(np.int64) // 7) / 53


def _waves(share: np.ndarray) -> np.ndarray:
    return np.stack([np.sin(2 * np.pi * share), np.cos(2 * np.pi * share)], axis=1)


def window_inputs(values: np.ndarray, share: np.ndarray, at: np.ndarray, spec: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Inputs for predicting the values at positions `at`, and the level each prediction is relative to."""
    steps, season, scale = spec["window"], spec["season"], spec["scale"]
    past = np.stack([values[i - steps : i] for i in at])
    level = past.mean(axis=1)
    waves = _waves(share)
    sequence = np.concatenate([((past - level[:, None]) / scale)[:, :, None], np.stack([waves[i - steps : i] for i in at])], axis=2)
    back = np.array([values[i - season] if season > 1 and i >= season else np.nan for i in at])
    same_season = np.where(np.isnan(back), 0.0, (back - level) / scale)
    return np.concatenate([sequence.reshape(len(at), -1), same_season[:, None], waves[at]], axis=1).astype(np.float32), level


def smooth(values: np.ndarray, season: int, params: Mapping[str, float], ahead: int) -> tuple[np.ndarray, np.ndarray]:
    """Holt-Winters with an additive season and a damped trend: (one-step fits, values ahead)."""
    a, b, g, damp = params["level"], params["trend"], params["season"], params["damping"]
    whole = season > 1 and len(values) >= 2 * season
    level = float(values[:season].mean()) if whole else float(values[0])
    trend = float(values[season : 2 * season].mean() - level) / season if whole else 0.0
    cycle = list(values[:season] - level) if whole else [0.0]
    size, fits = len(cycle), np.empty(len(values))
    for i, value in enumerate(values):
        fits[i] = level + damp * trend + cycle[i % size]
        before = level
        level = a * (value - cycle[i % size]) + (1 - a) * (level + damp * trend)
        trend = b * (level - before) + (1 - b) * damp * trend
        if whole:
            cycle[i % size] = g * (value - level) + (1 - g) * cycle[i % size]
    out, reach = np.empty(ahead), 0.0
    for h in range(ahead):
        reach += damp ** (h + 1)
        out[h] = level + reach * trend + cycle[(len(values) + h) % size]
    return fits, out


def look_ahead(spec: Mapping[str, Any], values: np.ndarray, starts: np.ndarray, ahead: int, step: Step | None) -> np.ndarray:
    """The next `ahead` values after the given history."""
    method, season = spec["method"], spec["season"]
    if method == "repeat":
        out = np.array([values[len(values) - season + h % season] for h in range(ahead)], dtype=np.float64)
    elif method == "smoothing":
        out = smooth(values, season, spec["smoothing"], ahead)[1]
    else:
        assert step is not None
        known = np.concatenate([values, np.zeros(ahead)])
        share = phase(np.concatenate([starts, following(starts[-1], spec["period"], ahead)]), spec["period"])
        for i in range(len(values), len(known)):
            inputs, level = window_inputs(known, share, np.array([i]), spec)
            known[i] = float(np.asarray(step(inputs)).reshape(-1)[0]) * spec["scale"] + level[0]
            if spec["never_negative"]:
                known[i] = max(known[i], 0.0)
        out = known[len(values) :]
    return np.maximum(out, 0) if spec["never_negative"] else out


def least_history(spec: Mapping[str, Any]) -> int:
    return max(spec["window"], spec["season"], 2) if spec["method"] != "repeat" else spec["season"]


def forecast_rows(spec: Mapping[str, Any], values: np.ndarray, starts: np.ndarray, ahead: int, step: Step | None) -> list[dict[str, Any]]:
    out = look_ahead(spec, values, starts, ahead, step)
    low, high = spec["range"]
    floor = 0.0 if spec["never_negative"] else -np.inf
    return [
        {"period_start": str(day), "forecast": float(v), "low": float(max(v + low, floor)), "high": float(max(v + high, floor))}
        for day, v in zip(following(starts[-1], spec["period"], ahead), out, strict=True)
    ]


def from_records(spec: Mapping[str, Any], columns: Mapping[str, Sequence[str | None]]) -> Series:
    """Read new records the same way as in training."""
    numbers = None if spec["target"] is None else columns[spec["target"]]
    series = read_series(columns[spec["date_column"]], numbers, spec["period"], spec["aggregate"], spec.get("date_order"))
    needed = least_history(spec)
    if len(series.values) < needed:
        raise ValueError(f"The model needs at least {needed} {spec['period']}s of history; these records cover {len(series.values)}.")
    return series


def ahead_of(spec: Mapping[str, Any], columns: Mapping[str, Sequence[str | None]] | None, periods: int | None, step: Step | None) -> list[dict[str, Any]]:
    """Forecast after these records, or after the history the model was trained on when there are none."""
    if columns is None:
        values, starts = np.array(spec["history"]["values"]), np.array(spec["history"]["starts"], dtype="datetime64[D]")
    else:
        series = from_records(spec, columns)
        values, starts = series.values, series.starts
    ahead = periods or spec["periods_ahead"]
    if not 0 < ahead <= 366:
        raise ValueError("Choose between 1 and 366 periods ahead.")
    return forecast_rows(spec, values, starts, ahead, step)
