"""Raw-text field parsing shared by cleaning, training and the exported bundle.

Standard library only. This file is copied verbatim into every model bundle, so the
customer's scorer interprets a raw value exactly as training did. Any behaviour change
must bump FIELD_RULES_VERSION.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime

FIELD_RULES_VERSION = "fields/1"

OK = "ok"
ABSENT = "absent"
UNKNOWN = "unknown"
INAPPLICABLE = "inapplicable"
INVALID = "invalid"
AMBIGUOUS = "ambiguous"
STATUSES = (OK, ABSENT, UNKNOWN, INAPPLICABLE, INVALID, AMBIGUOUS)

UNKNOWN_TOKENS = frozenset({"unknown", "unk", "?", "tbd", "null", "none", "nan", "-", "--"})
INAPPLICABLE_TOKENS = frozenset({"n/a", "na", "not applicable"})
TRUE_TOKENS = frozenset({"1", "true", "yes", "y", "t"})
FALSE_TOKENS = frozenset({"0", "false", "no", "n", "f"})

_CURRENCY = re.compile(r"^(?:[A-Z]{3}\s+|[$€£₹¥]\s*)|(?:\s+[A-Z]{3}|\s*[$€£₹¥])$")
_PLAIN = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d{1,3})?$")
_GROUPED = re.compile(r"^[+-]?\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?$")
_EURO = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")
_SLASH = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_DMY_TEXT = re.compile(r"^(\d{1,2})[ -]([A-Za-z]{3,9})[ -](\d{4})$")
_MDY_TEXT = re.compile(r"^([A-Za-z]{3,9}) (\d{1,2}),? (\d{4})$")
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    )
}
_MONTH_NAMES = {
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "sept", *_MONTHS,
}


def null_status(text: str | None) -> str | None:
    """Return a missing status for null-like text, or None when a value is present."""
    if text is None:
        return ABSENT
    stripped = text.strip()
    if not stripped:
        return ABSENT
    lowered = stripped.lower()
    if lowered in INAPPLICABLE_TOKENS:
        return INAPPLICABLE
    if lowered in UNKNOWN_TOKENS:
        return UNKNOWN
    return None


def parse_number(text: str | None) -> tuple[float | None, str]:
    missing = null_status(text)
    if missing:
        return None, missing
    value = text.strip()  # type: ignore[union-attr]
    negative = value.startswith("(") and value.endswith(")")
    if negative:
        value = value[1:-1].strip()
    value = _CURRENCY.sub("", value).strip()
    if _PLAIN.match(value):
        number = float(value)
    elif _GROUPED.match(value):
        number = float(value.replace(",", ""))
    elif _EURO.match(value):
        number = float(value.replace(".", "").replace(",", "."))
    else:
        return None, INVALID
    if not math.isfinite(number):
        return None, INVALID
    return (-number if negative else number), OK


def _month(name: str) -> int | None:
    lowered = name.lower()
    return _MONTHS.get(lowered[:3]) if lowered in _MONTH_NAMES else None


def _build(year: int, month: int | None, day: int) -> tuple[date | None, str]:
    if month is None:
        return None, INVALID
    try:
        return date(year, month, day), OK
    except ValueError:
        return None, INVALID


def parse_date(text: str | None, order: str | None = None) -> tuple[date | None, str]:
    """Parse a calendar date. `order` is None, "day_first" or "month_first".

    A numeric date whose day and month are both plausible is AMBIGUOUS unless the
    data contract declares an order. It is never guessed.
    """
    missing = null_status(text)
    if missing:
        return None, missing
    value = text.strip()  # type: ignore[union-attr]
    if m := _ISO.match(value):
        return _build(int(m[1]), int(m[2]), int(m[3]))
    if m := _DMY_TEXT.match(value):
        return _build(int(m[3]), _month(m[2]), int(m[1]))
    if m := _MDY_TEXT.match(value):
        return _build(int(m[3]), _month(m[1]), int(m[2]))
    if m := _SLASH.match(value):
        a, b, year = int(m[1]), int(m[2]), int(m[3])
        if a > 12 and b > 12:
            return None, INVALID
        if a > 12 or a == b:
            return _build(year, b, a)
        if b > 12:
            return _build(year, a, b)
        if order == "day_first":
            return _build(year, b, a)
        if order == "month_first":
            return _build(year, a, b)
        return None, AMBIGUOUS
    return None, INVALID


def parse_datetime(text: str | None) -> tuple[datetime | None, str]:
    """Parse an ISO-8601 timestamp to naive UTC."""
    missing = null_status(text)
    if missing:
        return None, missing
    value = text.strip()  # type: ignore[union-attr]
    if not _ISO.match(value):
        return None, INVALID
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    except (ValueError, OverflowError):  # overflow: a date at the edge of the calendar plus an offset
        return None, INVALID
    return parsed, OK


def parse_boolean(text: str | None) -> tuple[bool | None, str]:
    missing = null_status(text)
    if missing:
        return None, missing
    lowered = text.strip().lower()  # type: ignore[union-attr]
    if lowered in TRUE_TOKENS:
        return True, OK
    if lowered in FALSE_TOKENS:
        return False, OK
    return None, INVALID


def parse_category(text: str | None) -> tuple[str | None, str]:
    missing = null_status(text)
    if missing:
        return None, missing
    return " ".join(text.split()), OK  # type: ignore[union-attr]
