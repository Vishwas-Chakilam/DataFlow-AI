"""Combining files: the recipe a person chooses, and what a preview or a build measured.

The same recipe object is previewed, built and later rebuilt on newer versions of its files.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .contracts import ColumnName, Strict

MAX_TABLES = 5
MAX_KEYS = 5
MAX_SUGGESTION_FILES = 8
MAX_NAME_CHARS = 200

Keep = Literal["all", "matching"]
Compare = Literal["exact", "case", "number"]


class JoinKey(Strict):
    left: ColumnName = Field(min_length=1, max_length=MAX_NAME_CHARS, description="Column in the earlier file")
    right: ColumnName = Field(min_length=1, max_length=MAX_NAME_CHARS, description="Column in the file being added")


class JoinStep(Strict):
    """Add one file to the ones before it."""

    dataset_version_id: UUID
    to: int = Field(0, ge=0, lt=MAX_TABLES, description="Position of the earlier file it is matched with; 0 is the first file")
    keys: list[JoinKey] = Field(min_length=1, max_length=MAX_KEYS, description="Every pair must match")
    keep: Keep = Field("all", description="all: keep every row collected so far (left outer join). matching: keep only rows with a match (inner join).")
    compare: Compare = Field("exact", description=(
        "How values are compared. Spaces around a value never count. case: also ignore upper and lower case and repeated spaces."
        " number: also treat 007, 7 and 7.0 as the same."))


class JoinRecipe(Strict):
    base: UUID = Field(description="The first file. Its rows are what the result is about.")
    steps: list[JoinStep] = Field(min_length=1, max_length=MAX_TABLES - 1)

    @model_validator(mode="after")
    def _check(self) -> JoinRecipe:
        if len(set(self.versions)) != len(self.versions):
            raise ValueError("each file can be used once")
        for position, step in enumerate(self.steps):
            if step.to > position:
                raise ValueError("a file can only be matched with one that comes before it")
            if len({k.left for k in step.keys}) != len(step.keys) or len({k.right for k in step.keys}) != len(step.keys):
                raise ValueError("a column can be used once per file")
        return self

    @property
    def versions(self) -> list[UUID]:
        return [self.base, *(s.dataset_version_id for s in self.steps)]

    def with_versions(self, newer: dict[UUID, UUID]) -> JoinRecipe:
        """The same recipe on other versions of its files."""
        return JoinRecipe(base=newer.get(self.base, self.base), steps=[
            s.model_copy(update={"dataset_version_id": newer.get(s.dataset_version_id, s.dataset_version_id)}) for s in self.steps])


# ---------------------------------------------------------------- what was measured


class JoinSource(Strict):
    dataset_version_id: UUID
    label: str
    rows_in_file: int
    set_aside: int = Field(description="Malformed rows that could not be used")
    rows: int
    columns: int


class JoinStepResult(Strict):
    position: int = Field(description="Which file this step added")
    to: int
    keys: list[JoinKey]
    keep: Keep
    compare: Compare
    rows_before: int
    matched: int
    unmatched: int = Field(description="Rows so far with no match in the added file, including those with no value to match on")
    blank: int = Field(description="The part of unmatched that has no value to match on")
    added_rows: int = Field(description="Rows in the added file")
    added_matched: int
    added_unmatched: int
    added_blank: int
    extra_rows: int = Field(description="Rows that exist only because one row matched several")
    dropped: int = Field(description="Rows left out because only matching rows are kept")
    rows_after: int
    most_matches: int
    repeats: Literal["none", "added", "both"] = Field(description="added: the added file repeats a value. both: both sides repeat the same value.")
    space_matches: int = Field(description="Matched rows that match only because spaces around the value are ignored")
    more_with_case: int = Field(0, description="Further rows that would match if case were ignored")
    more_with_number: int = Field(0, description="Further rows that would match if 007 and 7 were the same")

    @model_validator(mode="after")
    def _conserve(self) -> JoinStepResult:
        if (self.matched + self.unmatched != self.rows_before or self.added_matched + self.added_unmatched != self.added_rows
                or self.blank > self.unmatched or self.added_blank > self.added_unmatched
                or self.rows_after != self.rows_before - self.dropped + self.extra_rows
                or self.dropped != (0 if self.keep == "all" else self.unmatched)):
            raise ValueError("row counts do not add up")
        return self


class JoinColumn(Strict):
    name: str
    source: int
    source_name: str


class JoinPreview(Strict):
    sources: list[JoinSource]
    steps: list[JoinStepResult]
    columns: list[JoinColumn]
    left_out: list[JoinColumn] = Field(description="Matching columns of added files, which would only repeat values already there")
    rows: int
    expanded_bytes: int
    warnings: list[str] = Field(default_factory=list)
    refusal: str | None = Field(None, description="Why this cannot be created")

    @property
    def repeats_rows(self) -> bool:
        return any(s.extra_rows for s in self.steps)


class JoinSuggestion(Strict):
    left: UUID
    right: UUID
    keys: list[JoinKey]
    compare: Compare
    matched_share: float = Field(ge=0, le=1, description="Share of the first file's rows that have a value, whose value is found in the second")
    repeats: bool = Field(description="Some rows would be repeated")
    reasons: list[str]


class JoinSuggestions(Strict):
    suggestions: list[JoinSuggestion]
    unconnected: list[UUID] = Field(default_factory=list, description="Files that were checked and fit no other file")
    skipped: dict[UUID, str] = Field(default_factory=dict, description="Files that were not checked -> why")
    combined: JoinRecipe | None = Field(None, description="One recipe for three or more files that connect")


# ---------------------------------------------------------------- names


_GENERIC = {"id", "ids", "key", "code", "name", "no", "number", "num", "type", "date", "time", "value", "status", "uuid", "guid", "ref", "title",
            "description", "category", "label", "count", "total", "amount", "index", "row"}


def words(name: str) -> tuple[str, ...]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return tuple(_singular(t) for t in re.split(r"[^0-9a-z]+", spaced.lower()) if t)


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def label_words(label: str) -> set[str]:
    """Words of a file name, without its ending."""
    return set(words(re.sub(r"(\.[A-Za-z0-9]{2,8}){1,2}$", "", label)))


def likeness(left: str, right: str, left_label: str = "", right_label: str = "") -> float:
    """1 for the same name, 0.9 when the file name completes it (id in sellers, seller_id), 0.6 when they share a telling word.

    Two columns that are both just called "id" say nothing about belonging together, so they score 0.
    """
    a, b = words(left), words(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0 if set(a) - _GENERIC else 0.0
    shorter, longer, label = (a, b, left_label) if len(a) < len(b) else (b, a, right_label)
    extra = set(longer) - set(shorter)
    if set(shorter) <= set(longer) and extra and extra <= label_words(label):
        return 0.9
    return 0.6 if (set(a) & set(b)) - _GENERIC and (set(a) <= set(b) or set(b) <= set(a)) else 0.0


def clash_name(name: str, label: str, taken: Collection[str]) -> str:
    """A free name for a column whose own name is already used, saying which file it came from."""
    stem = re.sub(r"(\.[A-Za-z0-9]{2,8}){1,2}$", "", label)
    suffix = re.sub(r"[^\w]+", "_", stem.lower()).strip("_")
    suffix = re.sub(r"_+", "_", suffix)[:40].strip("_") or "file"
    candidate, number = f"{name[:MAX_NAME_CHARS - 60]}_from_{suffix}", 2
    unique = candidate
    while unique in taken:
        unique, number = f"{candidate}_{number}", number + 1
    return unique


def output_columns(columns: list[list[str]], labels: list[str], recipe: JoinRecipe) -> tuple[list[JoinColumn], list[JoinColumn]]:
    """(columns of the result, matching columns left out). The first file keeps all its names."""
    kept: list[JoinColumn] = []
    left_out: list[JoinColumn] = []
    used: set[str] = set()
    everything = {name for names in columns for name in names}  # a new name must not take one that comes later
    for source, names in enumerate(columns):
        matching = {k.right for k in recipe.steps[source - 1].keys} if source else set()
        for name in names:
            if name in matching:
                left_out.append(JoinColumn(name=name, source=source, source_name=name))
                continue
            final = name if name not in used else clash_name(name, labels[source], used | everything)
            used.add(final)
            kept.append(JoinColumn(name=final, source=source, source_name=name))
    return kept, left_out


def chain(suggestions: list[JoinSuggestion]) -> JoinRecipe | None:
    """One recipe that follows the suggestions outward from the file most others describe. None for fewer than three files."""
    if len(suggestions) < 2:
        return None
    best: list[JoinStep] = []
    base = suggestions[0].left
    for start in dict.fromkeys(s.left for s in suggestions):
        included, steps = [start], []
        grown = True
        while grown and len(included) < MAX_TABLES:
            grown = False
            for s in suggestions:
                if s.left in included and s.right not in included and not s.repeats:
                    steps.append(JoinStep(dataset_version_id=s.right, to=included.index(s.left), keys=s.keys, compare=s.compare))
                    included.append(s.right)
                    grown = True
                    break
        if len(steps) > len(best):
            base, best = start, steps
    return JoinRecipe(base=base, steps=best) if len(best) >= 2 else None


def share(part: int, whole: int) -> str:
    """A share as a whole percentage that never rounds up to all or down to none."""
    if not whole:
        return "0%"
    percent = 100 * part / whole
    if 99 < percent < 100:
        return "over 99%"
    return "under 1%" if 0 < percent < 1 else f"{percent:.0f}%"
