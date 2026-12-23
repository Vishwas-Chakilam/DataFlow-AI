"""Suggest, preview and build a combination of several files.

Preview and build share `_combine`, which works on row numbers only: for every row of the result, which
row of each file it comes from. Match counts are known before any rows are joined, so a combination that
would be too large is refused without being made.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import polars as pl

from luna_domain import fields
from luna_domain.contracts import Budget, DataContract, FileFormat, Limits, Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import InspectParams
from luna_domain.jobs import JobContext
from luna_domain.joins import (
    Compare,
    JoinColumn,
    JoinKey,
    JoinPreview,
    JoinRecipe,
    JoinSource,
    JoinStep,
    JoinStepResult,
    JoinSuggestion,
    JoinSuggestions,
    chain,
    likeness,
    output_columns,
    share,
)

from . import inspect
from .common import CHUNK_CELLS, ROW_GROUP, base_columns, infer_type, job, plural, value_counts

SAMPLE_MATCHED, SAMPLE_UNMATCHED, SAMPLE_CELL = 5, 2, 120
GATHER_CELLS = 4_000_000
SKETCH = 1000
MAX_CANDIDATES = 60
_MISSING = sorted(fields.UNKNOWN_TOKENS | fields.INAPPLICABLE_TOKENS | {""})
_NUMBER = r"^[+-]?\d+(?:\.\d+)?$"


@dataclass(frozen=True)
class JoinTask:
    work: Path
    files: list[dict[str, Any]]  # id, name (in the work folder), label, file_format
    recipe: JoinRecipe | None
    limits: Limits
    sample: bool = False

    @property
    def out(self) -> Path:
        return self.work / "out"


# ---------------------------------------------------------------- reading


@dataclass
class _File:
    id: UUID
    label: str
    path: Path
    rows_in_file: int
    set_aside: int
    names: list[str] = field(default_factory=list)

    @property
    def rows(self) -> int:
        return self.rows_in_file - self.set_aside

    def load(self, names: list[str]) -> pl.DataFrame:
        return pl.scan_parquet(self.path).select(pl.col(names).fill_null("")).collect()

    def row_sizes(self, names: tuple[str, ...]) -> pl.Series:
        """Characters each row takes in the given columns, counted as the inspection of a file counts them."""
        if not names:
            return pl.zeros(self.rows, dtype=pl.Int64, eager=True)
        total = pl.sum_horizontal(pl.col(n).str.len_bytes().fill_null(0).cast(pl.Int64) for n in names)
        return pl.scan_parquet(self.path).select(total.alias("size")).collect().to_series()


def _read(task: JoinTask, position: int) -> _File:
    """Parse one file exactly as a run would, so both use the same rows and set the same ones aside."""
    item = task.files[position]
    folder = Path(tempfile.mkdtemp(dir=task.work, prefix=f"file{position}-"))
    ctx = JobContext(
        node_id="inspect", inputs={"raw": [task.work / item["name"]]}, params=InspectParams().model_dump(), out_dir=folder,
        data_contract=DataContract(), prediction_contract=None, policy=Policy(), budget=Budget(), limits=task.limits,
        file_format=FileFormat(item["file_format"]),
    )
    try:
        counts = inspect.run(ctx).rows
    except LunaError as exc:
        raise LunaError(exc.code, f"File {position + 1} could not be used. {exc.message}") from None
    path = folder / "table.parquet"
    return _File(UUID(str(item["id"])), item["label"], path, counts.input, counts.rejected, base_columns(pl.read_parquet_schema(path)))


# ---------------------------------------------------------------- matching


def _key(column: str, compare: Compare) -> pl.Expr:
    """The text two values are compared by, or null for a value that never matches. Never converts to a float."""
    text = pl.col(column).str.strip_chars()
    lowered = text.str.to_lowercase()
    if compare == "case":
        value = lowered.str.replace_all(r"\s+", " ")
    elif compare == "number":
        plain = text.str.replace(r"^\+", "")
        plain = pl.when(plain.str.contains(".", literal=True)).then(plain.str.replace(r"\.?0+$", "")).otherwise(plain)
        plain = plain.str.replace(r"^(-?)0+(\d)", "${1}${2}")
        value = pl.when(text.str.contains(_NUMBER)).then(pl.when(plain == "-0").then(pl.lit("0")).otherwise(plain)).otherwise(text)
    else:
        value = text
    return pl.when(~lowered.is_in(_MISSING)).then(value)


def _keyed(frame: pl.DataFrame, compare: Compare, row: str) -> pl.DataFrame:
    """Row number and key parts k0, k1… of the rows that have a value in every part."""
    names = frame.columns
    return frame.select(pl.int_range(0, pl.len(), dtype=pl.UInt32).alias(row), *(_key(n, compare).alias(f"k{i}") for i, n in enumerate(names))).drop_nulls()


@dataclass
class _Match:
    left_filled: int
    right_filled: int
    right_distinct: int
    left_matched: int
    right_matched: int
    pairs: int
    most: int
    both_repeat: bool


def _match(left: pl.DataFrame, right: pl.DataFrame) -> _Match:
    keys = [c for c in left.columns if c.startswith("k")]
    lefts = left.group_by(keys).agg(pl.len().cast(pl.Int64).alias("nl"))
    rights = right.group_by(keys).agg(pl.len().cast(pl.Int64).alias("nr"))
    found = lefts.join(rights, on=keys, how="inner").select(
        pl.col("nl").sum().alias("left"), pl.col("nr").sum().alias("right"), (pl.col("nl") * pl.col("nr")).sum().alias("pairs"),
        pl.col("nr").max().fill_null(0).alias("most"), ((pl.col("nl") > 1) & (pl.col("nr") > 1)).any().fill_null(False).alias("both"),
    ).row(0, named=True)
    return _Match(left.height, right.height, rights.height, found["left"], found["right"], found["pairs"], found["most"], found["both"])


def _outer_spaces(left: pl.DataFrame, right: pl.DataFrame) -> int:
    """Rows on the left whose text is found on the right letter for letter, spaces included."""
    def written(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.select(pl.when(_key(n, "exact").is_not_null()).then(pl.col(n)).alias(f"k{i}") for i, n in enumerate(frame.columns)).drop_nulls()

    a, b = written(left), written(right)
    return a.join(b.unique(), on=a.columns, how="semi").height


# ---------------------------------------------------------------- combining


@dataclass
class _Combined:
    files: list[_File]
    rows: pl.DataFrame  # t0, t1…: the row of each file, null where a file has no match
    columns: list[JoinColumn]
    preview: JoinPreview


def _combine(task: JoinTask, *, compare_others: bool) -> _Combined:
    recipe, limits = task.recipe, task.limits
    assert recipe is not None
    files = [_read(task, i) for i in range(len(task.files))]
    for position, step in enumerate(recipe.steps, start=1):
        for key in step.keys:
            for index, name in ((step.to, key.left), (position, key.right)):
                if name not in files[index].names:
                    raise LunaError(ErrorCode.COLUMN_NOT_FOUND, f"The column “{name}” is not in file {index + 1}.")
    columns, left_out = output_columns([f.names for f in files], [f.label for f in files], recipe)

    rows = pl.DataFrame({"t0": pl.int_range(0, files[0].rows, dtype=pl.UInt32, eager=True)})
    steps: list[JoinStepResult] = []
    warnings = [f"{plural(f.set_aside, 'malformed row')} of {f.label} could not be read and will not be used." for f in files if f.set_aside]
    refusal = None
    total = files[0].rows
    if len(columns) > limits.max_columns:
        refusal = f"The result would have {len(columns):,} columns. The limit is {limits.max_columns:,}."
    for position, step in enumerate(recipe.steps, start=1):
        result, pairs = _step(files, rows, position, step, limits, compare_others)
        steps.append(result)
        total = result.rows_after
        warnings += _warnings(result, files)
        if pairs is None:
            refusal = f"The result would have {total:,} rows after adding {files[position].label}. The limit is {limits.max_rows:,}. Choose columns that identify one row on at least one side."
            break
        if total == 0:
            refusal = "No row has a match, so nothing would be left. Choose other columns, or keep every row."
            break
        rows = pairs

    size = 0
    if rows.width == len(files):  # otherwise it stopped early: the size is unknown, and the refusal says why
        for index, file in enumerate(files):
            wanted = tuple(c.source_name for c in columns if c.source == index)
            size += int(file.row_sizes(wanted).gather(rows[f"t{index}"]).sum() or 0)
        size += rows.height * len(columns)
        if refusal is None and size > limits.max_expanded_bytes:
            refusal = f"The result would be about {size // 1024 ** 2:,} MB once unpacked. The limit is {limits.max_expanded_bytes // 1024 ** 2:,} MB."
    preview = JoinPreview(
        sources=[JoinSource(dataset_version_id=f.id, label=f.label, rows_in_file=f.rows_in_file, set_aside=f.set_aside, rows=f.rows, columns=len(f.names)) for f in files],
        steps=steps, columns=columns, left_out=left_out, rows=total, expanded_bytes=size, warnings=warnings, refusal=refusal,
    )
    return _Combined(files, rows, columns, preview)


def _step(files: list[_File], rows: pl.DataFrame, position: int, step: JoinStep, limits: Limits, compare_others: bool) -> tuple[JoinStepResult, pl.DataFrame | None]:
    """Count one step, then join the row numbers. The rows are None when there would be too many."""
    before = rows.height
    left = files[step.to].load([k.left for k in step.keys]).select(pl.all().gather(rows[f"t{step.to}"])).with_columns(pl.all().fill_null(""))
    right = files[position].load([k.right for k in step.keys])
    a, b = _keyed(left, step.compare, "left"), _keyed(right, step.compare, "right")
    found = _match(a, b)
    keep_all = step.keep == "all"
    unmatched = before - found.left_matched
    after = found.pairs + (unmatched if keep_all else 0)
    others = dict.fromkeys(("case", "number"), 0)
    if compare_others:
        for other in others:
            if other != step.compare:
                more = _match(_keyed(left, other, "left"), _keyed(right, other, "right")).left_matched  # type: ignore[arg-type]
                others[other] = max(0, more - found.left_matched)
    try:
        result = JoinStepResult(
            position=position, to=step.to, keys=step.keys, keep=step.keep, compare=step.compare, rows_before=before,
            matched=found.left_matched, unmatched=unmatched, blank=before - found.left_filled, added_rows=right.height,
            added_matched=found.right_matched, added_unmatched=right.height - found.right_matched, added_blank=right.height - found.right_filled,
            extra_rows=found.pairs - found.left_matched, dropped=0 if keep_all else unmatched, rows_after=after, most_matches=found.most,
            repeats="both" if found.both_repeat else "added" if found.most > 1 else "none",
            space_matches=found.left_matched - _outer_spaces(left, right) if step.compare == "exact" else 0,
            more_with_case=others["case"], more_with_number=others["number"],
        )
    except ValueError:
        raise _miscounted() from None
    if after > limits.max_rows:
        return result, None
    keys = [c for c in a.columns if c != "left"]
    pairs = a.join(b, on=keys, how="inner").select("left", "right")
    if keep_all:
        everyone = pl.DataFrame({"left": pl.int_range(0, before, dtype=pl.UInt32, eager=True)})
        pairs = everyone.join(pairs, on="left", how="left")
    pairs = pairs.sort("left", "right")  # the order of the first file, then of the added one
    if pairs.height != after:
        raise _miscounted()
    return result, rows.select(pl.all().gather(pairs["left"])).with_columns(pairs["right"].alias(f"t{position}"))


def _miscounted() -> LunaError:
    return LunaError(ErrorCode.ROW_CONSERVATION_FAILED, "Some rows were not accounted for, so the files were not combined.")


def _warnings(step: JoinStepResult, files: list[_File]) -> list[str]:
    added, earlier = files[step.position].label, files[step.to].label
    found = []
    if step.repeats == "both":
        found.append(f"The same value appears several times in both {earlier} and {added}, so every such row is paired with every other."
                     f" This adds {plural(step.extra_rows, 'row')}, and totals from either file would be counted more than once.")
    elif step.extra_rows:
        found.append(f"Some rows match several rows in {added} (up to {step.most_matches:,}), so they are repeated. This adds {plural(step.extra_rows, 'row')},"
                     f" and totals of columns from the earlier files would be counted more than once.")
    if step.matched == 0:
        found.append(f"No row has a match in {added}. These columns probably do not belong together.")
    if step.more_with_number:
        found.append(f"{plural(step.more_with_number, 'more row')} would match {added} if numbers were compared by value, so that 007 and 7 are the same.")
    if step.more_with_case:
        found.append(f"{plural(step.more_with_case, 'more row')} would match {added} if upper and lower case were ignored.")
    if step.space_matches:
        found.append(f"{plural(step.space_matches, 'row')} match {added} only because spaces around the value are ignored.")
    return found


def _sample(combined: _Combined) -> dict[str, Any]:
    """A few result rows, matched ones first. This is customer data: it is stored apart from the counts."""
    rows = combined.rows
    full = pl.all_horizontal(pl.all().is_not_null())
    chosen = pl.concat([rows.filter(full).head(SAMPLE_MATCHED), rows.filter(~full).head(SAMPLE_UNMATCHED)])
    cells = []
    for column in combined.columns:
        source = combined.files[column.source]
        picked = source.load([column.source_name]).to_series().gather(chosen[f"t{column.source}"]).fill_null("")
        cells.append([text if len(text) <= SAMPLE_CELL else text[:SAMPLE_CELL] + "…" for text in picked.to_list()])
    return {"columns": [c.name for c in combined.columns], "rows": [list(r) for r in zip(*cells, strict=True)]}


def _write(task: JoinTask, combined: _Combined) -> Path:
    """Gather a few columns at a time, then put the slices side by side, so neither step holds the whole table."""
    rows, columns = combined.rows, combined.columns
    target = task.out / "combined.parquet"
    with tempfile.TemporaryDirectory(dir=task.work, prefix="gather-", ignore_cleanup_errors=True) as folder:
        batch = max(1, GATHER_CELLS // max(1, rows.height, *(f.rows for f in combined.files)))
        parts: list[Path] = []
        for index, file in enumerate(combined.files):
            wanted = [c for c in columns if c.source == index]
            for start in range(0, len(wanted), batch):
                some = wanted[start:start + batch]
                frame = file.load([c.source_name for c in some]).rename({c.source_name: f"_{columns.index(c)}" for c in some})
                part = Path(folder) / f"columns-{len(parts):05d}.parquet"
                frame.select(pl.all().gather(rows[f"t{index}"]).fill_null("")).write_parquet(part, compression="lz4", row_group_size=ROW_GROUP)
                parts.append(part)
        height = min(ROW_GROUP, max(1, CHUNK_CELLS // len(columns)))
        slices = []
        for offset in range(0, rows.height, height):
            pieces = [pl.scan_parquet(p).slice(offset, height).collect() for p in parts]
            piece = Path(folder) / f"rows-{len(slices):05d}.parquet"
            pl.concat(pieces, how="horizontal").rename({f"_{i}": c.name for i, c in enumerate(columns)}).write_parquet(piece, compression="lz4")
            slices.append(piece)
        pl.concat([pl.scan_parquet(p) for p in slices]).sink_parquet(target, row_group_size=ROW_GROUP)
    written = pl.scan_parquet(target)
    if written.select(pl.len()).collect().item() != combined.preview.rows or written.collect_schema().names() != [c.name for c in columns]:
        raise _miscounted()
    return target


@job
def preview(task: JoinTask) -> dict[str, Any]:
    combined = _combine(task, compare_others=True)
    if task.sample and combined.preview.refusal is None:
        (task.out / "sample.json").write_text(json.dumps(_sample(combined)), encoding="utf-8")
    return combined.preview.model_dump(mode="json")


@job
def build(task: JoinTask) -> dict[str, Any]:
    combined = _combine(task, compare_others=False)
    if combined.preview.refusal:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, combined.preview.refusal)
    if _write(task, combined).stat().st_size > task.limits.max_upload_bytes:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"The combined file would be larger than {task.limits.max_upload_bytes // 1024 ** 2} MB.")
    return combined.preview.model_dump(mode="json")


# ---------------------------------------------------------------- suggesting


@dataclass
class _Candidate:
    name: str
    type: str
    filled: int
    distinct: int
    sketch: frozenset[int]
    ceiling: int | None  # the sketch holds every hash up to this one; None means all of them
    counting: bool  # mostly short whole numbers, which two unrelated files share by chance


def _candidates(file: _File) -> list[_Candidate]:
    """Columns that could link files, with a small sketch of their distinct values."""
    found = []
    for name in file.names:
        raw = file.load([name]).to_series()
        guess = infer_type(value_counts(raw), name).logical_type
        if guess in ("empty", "boolean"):
            continue
        # The loosest comparison, so a link that needs one is not missed here. The full values decide later.
        loose = raw.to_frame().select(_key(name, "number").alias(name)).select(_key(name, "case").alias("k")).drop_nulls()["k"]
        unique = loose.unique()
        hashes = unique.hash(seed=1).sort()
        counting = (unique.str.contains(r"^-?\d{1,7}$").mean() or 0.0) >= 0.5
        found.append(_Candidate(name, guess, loose.len(), hashes.len(), frozenset(hashes.head(SKETCH).to_list()),
                                hashes[SKETCH - 1] if hashes.len() > SKETCH else None, counting))
    order = {"identifier": 0, "category": 1, "integer": 2, "text": 3}
    return sorted(found, key=lambda c: (order.get(c.type, 4), -c.distinct))[:MAX_CANDIDATES]


def _estimate(left: _Candidate, right: _Candidate) -> float:
    """About how many of the left column's distinct values are on the right."""
    ceilings = [c for c in (left.ceiling, right.ceiling) if c is not None]
    seen = left.sketch if not ceilings else {h for h in left.sketch if h <= min(ceilings)}
    return len(seen & right.sketch) / len(seen) if seen else 0.0


def _measured(left: _File, right: _File, keys: list[JoinKey]) -> tuple[Compare, _Match, dict[str, int]]:
    """The strictest comparison that finds nearly every match, and what it finds."""
    a, b = left.load([k.left for k in keys]), right.load([k.right for k in keys])
    results: dict[Compare, _Match] = {c: _match(_keyed(a, c, "left"), _keyed(b, c, "right")) for c in ("exact", "case", "number")}
    best: Compare = "exact"
    for other in ("case", "number"):
        if results[other].left_matched > results[best].left_matched + 0.05 * results[other].left_filled:
            best = other
    return best, results[best], {c: m.left_matched for c, m in results.items()}


def _suggest_pair(left: _File, right: _File, lefts: list[_Candidate], rights: list[_Candidate]) -> JoinSuggestion | None:
    """The best way to look rows of `left` up in `right`, or None. The right side must (nearly) hold each value once."""
    options = []
    for a in lefts:
        for b in rights:
            alike = likeness(a.name, b.name, left.label, right.label)
            if alike < 0.9 and (a.counting or b.counting or {a.type, b.type} & {"integer", "number", "date", "datetime", "text"}):
                continue  # small numbers and dates overlap by chance, so values alone prove nothing
            if b.distinct < (0.95 if alike else 1.0) * b.filled:
                continue
            found = _estimate(a, b)
            if found >= (0.3 if alike else 0.8) and (alike or a.distinct >= 5):
                options.append((alike, found, a, b))
    options.sort(key=lambda o: (-o[0], -o[1], o[2].name, o[3].name))
    best: tuple[tuple[float, float], JoinSuggestion] | None = None
    for alike, _found, a, b in options[:3]:
        suggestion = _verified(left, right, [JoinKey(left=a.name, right=b.name)], alike)
        if suggestion and (best is None or (alike, suggestion.matched_share) > best[0]):
            best = (alike, suggestion.matched_share), suggestion
    if best:
        return best[1]
    # No single column identifies a row. Columns with the same name may do so together.
    shared = [(a, b) for a in lefts for b in rights if likeness(a.name, b.name) == 1.0 and "number" not in (a.type, b.type) and _estimate(a, b) >= 0.3]
    shared.sort(key=lambda p: -p[1].distinct)
    for size in range(2, min(3, len(shared)) + 1):
        if suggestion := _verified(left, right, [JoinKey(left=a.name, right=b.name) for a, b in shared[:size]], 1.0):
            return suggestion
    return None


def _verified(left: _File, right: _File, keys: list[JoinKey], alike: float) -> JoinSuggestion | None:
    compare, found, by_compare = _measured(left, right, keys)
    if not found.left_filled or not found.right_filled:
        return None
    fraction, unique = found.left_matched / found.left_filled, found.right_distinct / found.right_filled
    if fraction < (0.5 if alike else 0.9) or unique < (0.95 if alike else 1.0):
        return None
    ours, theirs = (" and ".join(f"“{name}”" for name in names) for names in ([k.left for k in keys], [k.right for k in keys]))
    where = right.label if ours == theirs else f"{theirs} in {right.label}"
    reasons = [f"{share(found.left_matched, found.left_filled)} of the {ours} values in {left.label} are found in {where}."]
    if ours == theirs:
        reasons.append("The column names are the same.")
    elif alike:
        reasons.append("The column names are alike.")
    repeats = found.pairs > found.left_matched
    if repeats:
        reasons.append(f"A few values appear more than once in {right.label}, so {plural(found.pairs - found.left_matched, 'row')} would be added.")
    else:
        reasons.append(f"Each value found appears once in {right.label}, so no row would be repeated.")
    if compare != "exact":
        how = "upper and lower case are ignored" if compare == "case" else "numbers are compared by value, so that 007 and 7 are the same"
        reasons.append(f"Only {share(by_compare['exact'], found.left_filled)} match as written. The rest match when {how}.")
    if blank := left.rows - found.left_filled:
        reasons.append(f"{plural(blank, 'row')} of {left.label} have no value there and would stay without a match.")
    return JoinSuggestion(left=left.id, right=right.id, keys=keys, compare=compare, matched_share=round(fraction, 6), repeats=repeats, reasons=reasons)


@job
def suggest(task: JoinTask) -> dict[str, Any]:
    files: list[_File] = []
    skipped: dict[UUID, str] = {}
    for position, item in enumerate(task.files):
        try:
            files.append(_read(task, position))
        except LunaError as exc:
            skipped[UUID(str(item["id"]))] = exc.message
    columns = {f.id: _candidates(f) for f in files}
    found: list[JoinSuggestion] = []
    for i, one in enumerate(files):
        for two in files[i + 1:]:
            if set(one.names) == set(two.names):
                continue  # the same table for another period: rows to stack, not to match
            options = [s for a, b in ((one, two), (two, one)) if (s := _suggest_pair(a, b, columns[a.id], columns[b.id]))]
            if options:  # each side may identify the other; start from the file with more rows
                size = {f.id: f.rows for f in (one, two)}
                found.append(max(options, key=lambda s: (not s.repeats, size[s.left], s.matched_share)))
    found.sort(key=lambda s: (s.repeats, -s.matched_share))
    linked = {i for s in found for i in (s.left, s.right)}
    return JoinSuggestions(suggestions=found, unconnected=[f.id for f in files if f.id not in linked], skipped=skipped,
                           combined=chain(found)).model_dump(mode="json")


JOBS: dict[str, Callable[[JoinTask], dict[str, Any]]] = {"join_suggest": suggest, "join_preview": preview, "join_build": build}


def run(name: str, work: Path, spec: dict[str, Any], limits: Limits) -> dict[str, Any]:
    recipe = JoinRecipe.model_validate(spec["recipe"]) if spec.get("recipe") else None
    return JOBS[name](JoinTask(work, spec["files"], recipe, limits, bool(spec.get("sample"))))
