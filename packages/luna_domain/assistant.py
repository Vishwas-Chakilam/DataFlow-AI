"""What Luna's conversation is made of: model connection, stand-ins, focus, cards and events."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from .contracts import Budget, DataContract, PredictionContract, Strict
from .graph import Graph

MAX_QUESTION_CHARS = 8_000
REFERENCE = re.compile(r"(data|run|workflow):([0-9a-f]{8})")
STAND_IN = re.compile(r"\bvalue_(\d{1,6})\b")


class Provider(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GEMINI = "gemini"
    AZURE = "azure"
    COMPATIBLE = "compatible"


# Fixed by the provider. Azure and compatible servers have an address of their own.
ADDRESSES = {
    Provider.ANTHROPIC: "https://api.anthropic.com",
    Provider.OPENAI: "https://api.openai.com/v1",
    Provider.GEMINI: "https://generativelanguage.googleapis.com",
}


class Focus(Strict):
    """What the person is looking at while they ask."""

    run_id: UUID | None = None
    dataset_version_id: UUID | None = None


class Source(Strict):
    """Something an answer rests on. Recorded when a tool ran, never taken from the model's words."""

    kind: Literal["dataset", "run", "question", "workflow"]
    id: UUID
    label: str
    detail: str | None = None
    run_id: UUID | None = None


class CardLine(Strict):
    label: str
    value: str


class Card(Strict):
    """What a person reads before they confirm. Written by our code from the exact arguments."""

    title: str
    lines: list[CardLine] = Field(default_factory=list, max_length=40)
    warnings: list[str] = Field(default_factory=list, max_length=10)
    confirm: str = Field(description="The words on the button")


class RunSetup(Strict):
    """Everything a new run needs, in the form the run page sends."""

    dataset_version_id: UUID
    data_contract: DataContract = Field(default_factory=DataContract)
    prediction_contract: PredictionContract | None = None
    plan_revision_id: UUID | None = None
    budget: Budget = Field(default_factory=Budget)
    baseline_run_id: UUID | None = None
    skills: list[UUID] | None = Field(None, max_length=10)
    request_key: UUID | None = None


class RunCommand(Strict):
    run_id: UUID
    action: Literal["pause", "resume", "cancel"]  # deciding a review is a person's own judgment and never proposed
    expected_revision: int


class WorkflowDraft(Strict):
    name: str = Field(min_length=1, max_length=120)
    graph: Graph


class Step(Strict):
    """One thing Luna did, in plain words."""

    id: int
    text: str
    state: Literal["active", "done", "failed"] = "active"
    detail: str | None = None


def reference(kind: Literal["data", "run", "workflow"], id_: UUID | str) -> str:
    """A short name a model can repeat without mistakes. It is looked up again within the person's project."""
    return f"{kind}:{str(id_)[:8]}"


def digest(kind: str, arguments: dict[str, Any], user_id: str, conversation_id: str) -> str:
    body = json.dumps([kind, arguments, str(user_id), str(conversation_id)], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def tokens_in(text: str) -> int:
    """A cautious estimate for providers that report no usage."""
    return len(text.encode()) // 3 + 1


# --- categories in a note ----------------------------------------------------------------------

# Labels that are also everyday words about data. Finding one in a note gives nothing away.
_EVERYDAY = frozenset({
    "yes", "no", "true", "false", "none", "null", "zero", "blank", "empty", "missing", "unknown", "other", "all", "any", "new", "old", "low", "medium", "high",
    "open", "closed", "active", "inactive", "paid", "unpaid", "day", "week", "month", "quarter", "year", "daily", "weekly", "monthly", "yearly", "total", "count"})


def _spoken(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text)))


def quoted(text: str, values: Iterable[str]) -> str | None:
    """The first of these values that the text holds as whole words. Codes of two characters, such as a country, count
    only when written the same way, and single characters not at all: “a” is in every sentence."""
    exact = f" {_spoken(text)} "
    folded = exact.casefold()
    for value in values:
        plain = _spoken(value)
        if plain.casefold() in _EVERYDAY or len(plain) < 2:
            continue
        if f" {plain} " in exact if len(plain) == 2 else f" {plain.casefold()} " in folded:
            return value
    return None


# --- figures in an answer ----------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.,:/-])[-−]?\d{1,3}(?:[,\u202f]\d{3})+(?:\.\d+)?|(?<![\w.,:/-])[-−]?\d+(?:\.\d+)?")
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}
_AFTER = re.compile(r"\s?(k|thousand|m|million|bn|billion)\b", re.IGNORECASE)


def _numbers(text: str) -> list[tuple[str, float, float]]:
    """(as written, value, how far a rounded figure may be from the real one)"""
    found = []
    for match in _NUMBER.finditer(text):
        written = match.group().replace(",", "").replace("\u202f", "").replace("−", "-")
        unit = _AFTER.match(text, match.end())
        scale = _SCALE[unit.group(1).lower()] if unit else 1.0
        decimals = len(written.partition(".")[2])
        found.append((match.group() + (unit.group() if unit else ""), float(written) * scale, 0.5000001 * 10**-decimals * scale))
    return found


def unverified_figures(answer: str, evidence: list[str]) -> list[str]:
    """Figures in an answer that no tool result, and nothing the person wrote, contains even after rounding.

    Whole numbers up to 12 are left alone: they are mostly list numbers and ordinary counting words.
    """
    known = [value for text in evidence for _, value, _ in _numbers(text)]
    known += [value * 100 for value in known if abs(value) <= 1]  # 0.42 may be written as 42%
    plain = STAND_IN.sub(" ", REFERENCE.sub(" ", answer))
    doubtful = []
    for written, value, slack in _numbers(plain):
        if value == int(value) and abs(value) <= 12:
            continue
        if not any(abs(abs(value) - abs(k)) <= slack for k in known) and written not in doubtful:
            doubtful.append(written)
    return doubtful[:20]
