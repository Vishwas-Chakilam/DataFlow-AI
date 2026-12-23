"""What an outcome value means. One rule for profile counts, planning and training."""

from __future__ import annotations

from collections.abc import Iterable

from . import fields
from .contracts import PredictionContract, label_key

POSITIVE, NEGATIVE, UNRESOLVED, MISSING = "positive", "negative", "unresolved", "missing"
UNDECLARED = "undeclared"


def classify_labels(values: Iterable[str | None], contract: PredictionContract) -> dict[str | None, str]:
    """Map each distinct raw value of a binary target to its meaning.

    With one other value and nothing declared, that value is the negative. With several, the contract must
    say which mean "no": until it does they are UNDECLARED and training is not eligible, because values
    such as "pending" are not evidence that the outcome did not happen. A declared value keeps its meaning
    even when it reads like a gap, such as "none".
    """
    positive = label_key(contract.positive_label or "")
    negative = {label_key(v) for v in contract.negative_labels}
    keys: dict[str | None, str | None] = {}
    for value in set(values):
        key = label_key(value or "")
        keys[value] = key if key in negative or not fields.null_status(value) else None
    others = {k for k in keys.values() if k is not None and k != positive}
    if not negative and len(others) == 1:
        negative = others

    def meaning(key: str | None) -> str:
        if key is None:
            return MISSING
        if key == positive:
            return POSITIVE
        if key in negative:
            return NEGATIVE
        return UNRESOLVED if negative else UNDECLARED

    return {value: meaning(key) for value, key in keys.items()}
