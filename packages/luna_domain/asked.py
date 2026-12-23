"""One name for one question, so the same question is worked out and kept once."""

from __future__ import annotations

import hashlib
import json

from .questions import Question


def digest(question: Question) -> str:
    """The order of filters, and of values inside one that allows several, does not change a question."""
    body = question.model_dump(mode="json")
    for item in body["filters"]:
        if item["compare"] == "is_one_of":
            item["values"] = sorted(set(item["values"]), key=lambda v: (type(v).__name__, v))
    body["filters"].sort(key=lambda f: json.dumps(f, sort_keys=True))
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
