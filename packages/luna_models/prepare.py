"""Labels, the fixed holdout and validation folds. Nothing here looks at a feature."""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import polars as pl
from sklearn.model_selection import (
    GroupKFold,
    KFold,
    StratifiedGroupKFold,
    StratifiedKFold,
    train_test_split,
)

from luna_domain import fields, labels
from luna_domain.contracts import Policy, PredictionContract, TaskType, label_key
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.labels import classify_labels
from luna_domain.receipts import Decision

ROW_ID = "_luna_row"
MAX_LABELED_ROWS = 200_000
MIN_HOLDOUT_CLASS, MIN_HOLDOUT_ROWS = 10, 30
MIN_FOLD_CLASS, MIN_FOLD_ROWS, MIN_FOLD_TRAIN_ROWS = 5, 10, 50
MAX_CLASSES = 20
CHOICE = (TaskType.BINARY, TaskType.MULTICLASS)


class Ineligible(Exception):
    """The data cannot support a trustworthy model. Not a failure."""

    def __init__(self, rule_id: str, reason: str, **facts):
        super().__init__(rule_id)
        self.decision = Decision(rule_id=rule_id, subject="run", outcome="ineligible", reason=reason, facts=facts)


class Table:
    """Column-at-a-time access to the original text of the resolved table."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.names = pl.read_parquet_schema(path)
        except Exception:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "The input table could not be read.") from None
        self.columns = [n[: -len("__raw")] for n in self.names if n.endswith("__raw")]
        if ROW_ID not in self.names:
            raise LunaError(ErrorCode.STRUCTURE_INVALID, "The input table has no row numbers.")

    def require(self, columns: list[str]) -> None:
        absent = sorted({c for c in columns if c not in self.columns})
        if absent:
            raise LunaError(ErrorCode.COLUMN_NOT_FOUND, "The table is missing these columns: " + ", ".join(absent))

    def _read(self, column: str, rows: np.ndarray | None) -> pl.Series:
        series = pl.read_parquet(self.path, columns=[column]).to_series()
        return series if rows is None else series.gather(rows)

    def raw(self, column: str, rows: np.ndarray | None = None) -> list[str | None]:
        return self._read(f"{column}__raw", rows).cast(pl.String).to_list()

    def status(self, column: str, rows: np.ndarray) -> np.ndarray:
        name = f"{column}__status"
        if name not in self.names:
            return np.full(len(rows), "", dtype=object)
        return np.array(self._read(name, rows).cast(pl.String).to_list(), dtype=object)

    @property
    def height(self) -> int:
        return pl.scan_parquet(self.path).select(pl.len()).collect().item()

    def row_ids(self) -> np.ndarray:
        return self._read(ROW_ID, None).to_numpy()


@dataclass
class Labeled:
    """Rows with a known outcome. Every index below refers to positions in these arrays."""

    rows: np.ndarray  # positions in the table
    ids: np.ndarray
    y: np.ndarray
    unlabeled: int
    unresolved: int = 0
    not_sampled: int = 0
    too_rare: int = 0  # rows whose category is too rare to learn
    classes: list[str] = field(default_factory=list)  # several categories: the text behind each number in y
    negative_label: str | None = None
    decisions: list[Decision] = field(default_factory=list)


def _categories(raw: list[str | None], minimum: int) -> tuple[np.ndarray, list[str], int, int]:
    """(numbers, the text of each number, rows of rare categories, rare categories). Spelling differences in case are ignored."""
    read = {text: fields.parse_category(text)[0] for text in set(raw)}
    spellings: dict[str, Counter] = {}
    for text in raw:
        if read[text] is not None:
            spellings.setdefault(label_key(read[text]), Counter())[" ".join(read[text].split())] += 1
    sizes = {key: sum(c.values()) for key, c in spellings.items()}
    kept = sorted(sorted((k for k, n in sizes.items() if n >= minimum), key=lambda k: (-sizes[k], k))[:MAX_CLASSES])
    number = {key: i for i, key in enumerate(kept)}
    y = np.array([np.nan if read[t] is None else number.get(label_key(read[t]), -1) for t in raw], dtype=np.float64)
    names = [min(spellings[k], key=lambda t: (-spellings[k][t], t)) for k in kept]
    return y, names, int((y == -1).sum()), len(sizes) - len(kept)


def load_labels(table: Table, contract: PredictionContract, seed: int, policy: Policy) -> Labeled:
    target = contract.target_column
    raw = table.raw(target)
    unresolved, negative, classes, too_rare = 0, None, [], 0
    decisions = []
    if contract.task is TaskType.BINARY:
        if fields.null_status(contract.positive_label) is not None:
            raise Ineligible("ELIG-001", "The positive label reads as a missing value. Choose a different label.")
        meaning = classify_labels(raw, contract)
        undeclared = {label_key(v) for v, m in meaning.items() if m == labels.UNDECLARED}
        if undeclared:
            raise Ineligible(
                "ELIG-007", f"{target} has {len(undeclared)} values besides the positive label. "
                "List the ones that mean the outcome did not happen. Any others will be treated as not settled yet.",
                undeclared_values=len(undeclared), rows=sum(meaning[t] == labels.UNDECLARED for t in raw),
            )
        value = {labels.POSITIVE: 1.0, labels.NEGATIVE: 0.0}
        y = np.array([value.get(meaning[t], np.nan) for t in raw])
        unresolved = sum(meaning[t] == labels.UNRESOLVED for t in raw)
        spellings = Counter(" ".join(t.split()) for t in raw if meaning[t] == labels.NEGATIVE)
        if len({label_key(t) for t in spellings}) == 1:
            negative = min(spellings, key=lambda t: (-spellings[t], t))
    elif contract.task is TaskType.MULTICLASS:
        y, classes, too_rare, rare = _categories(raw, policy.min_minority_rows)
        if too_rare:
            decisions.append(Decision(
                rule_id="LABEL-003", subject=target, outcome="excluded from training",
                reason=f"Categories need at least {policy.min_minority_rows} rows to be learned, and at most {MAX_CLASSES} are used. The model never answers with the others.",
                facts={"rows": too_rare, "categories": rare, "categories_used": len(classes)},
            ))
            y = np.where(y == -1, np.inf, y)
    else:
        parsed = {text: fields.parse_number(text)[0] for text in set(raw)}
        y = np.array([np.nan if parsed[t] is None else parsed[t] for t in raw], dtype=np.float64)

    known = np.flatnonzero(np.isfinite(y))
    unlabeled = len(y) - len(known) - unresolved - too_rare
    if unlabeled:
        decisions.append(Decision(
            rule_id="LABEL-001", subject=target, outcome="excluded from training",
            reason="These rows have no usable outcome. They remain in the rest of the analysis.",
            facts={"rows": unlabeled, "total_rows": len(y)},
        ))
    if unresolved:
        decisions.append(Decision(
            rule_id="LABEL-002", subject=target, outcome="excluded from training",
            reason="The outcome of these rows is not settled, so they count as neither yes nor no.",
            facts={"rows": unresolved, "total_rows": len(y)},
        ))
    not_sampled = max(len(known) - MAX_LABELED_ROWS, 0)
    if not_sampled:
        decisions.append(Decision(
            rule_id="SPLIT-005", subject="run", outcome="sampled",
            reason="Training used an even random sample to stay within its resource limits.",
            facts={"rows_used": MAX_LABELED_ROWS, "labeled_rows": len(known)},
        ))
        known = np.sort(np.random.default_rng(seed).choice(known, MAX_LABELED_ROWS, replace=False))
    return Labeled(known, table.row_ids()[known], y[known], unlabeled, unresolved, not_sampled, too_rare, classes, negative, decisions)


def require_labels(data: Labeled, contract: PredictionContract, policy: Policy) -> None:
    y, rows = data.y, len(data.y) + data.not_sampled
    waiting = f" {data.unresolved} more are not settled yet." if data.unresolved else ""
    if rows < policy.min_labeled_rows:
        raise Ineligible("ELIG-002", f"Only {rows} rows have a known outcome; at least {policy.min_labeled_rows} are needed.{waiting}",
                         labeled_rows=rows, required=policy.min_labeled_rows)
    if len(np.unique(y)) < 2:
        raise Ineligible("ELIG-003", "Every labeled row has the same outcome, so there is nothing to learn.", labeled_rows=rows)
    if contract.task is TaskType.BINARY:  # rare categories were already left out when there are several
        minority = int(min(y.sum(), len(y) - y.sum()))
        if minority < policy.min_minority_rows:
            raise Ineligible("ELIG-004", f"The less common outcome has only {minority} rows; at least {policy.min_minority_rows} are needed.{waiting}",
                             minority_rows=minority, required=policy.min_minority_rows)


def prediction_times(raw: list[str | None], order: str | None) -> np.ndarray:
    """Days since 1970 as a float; NaN when missing, invalid or ambiguous."""
    seen: dict[str | None, float] = {}
    for text in set(raw):
        moment, status = fields.parse_datetime(text)
        day, day_status = fields.parse_date(text, order)
        if status == fields.OK:
            seen[text] = float(np.datetime64(moment, "s").astype(np.int64) / 86400)
        elif day_status == fields.OK:
            seen[text] = float(np.datetime64(day, "D").astype(np.int64))
        else:
            seen[text] = np.nan
    return np.array([seen[t] for t in raw])


def group_keys(raw: list[str | None], ids: np.ndarray) -> np.ndarray:
    """A row without a group stands alone."""
    parsed = {t: fields.parse_category(t)[0] for t in set(raw)}
    return np.array([f"g:{parsed[t].casefold()}" if parsed[t] is not None else f"row:{i}" for t, i in zip(raw, ids, strict=True)], dtype=object)


@dataclass
class Split:
    train: np.ndarray
    holdout: np.ndarray
    description: str
    gap: np.ndarray = field(default_factory=lambda: np.array([], dtype=int))
    untimed: np.ndarray = field(default_factory=lambda: np.array([], dtype=int))
    folds: list[tuple[np.ndarray, np.ndarray]] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)


def _enough(y: np.ndarray, answers: int, rows: int, minority: int) -> bool:
    """`answers` is how many different answers there are; 0 for a numeric outcome."""
    return len(y) >= rows and (not answers or np.bincount(y.astype(int), minlength=answers).min() >= minority)


def _answers(y: np.ndarray, contract: PredictionContract) -> int:
    return int(y.max()) + 1 if contract.task in CHOICE and len(y) else 0


def _time_blocks(times: np.ndarray) -> np.ndarray:
    """Whole days, so rows from one day never straddle a boundary; exact times for short spans."""
    days = np.floor(times)
    return days if len(np.unique(days)) >= 10 else times


def split_holdout(kind: str, y: np.ndarray, times: np.ndarray, groups: np.ndarray | None, contract: PredictionContract,
                  policy: Policy, fraction: float, seed: int) -> Split:
    answers = _answers(y, contract)
    everyone = np.arange(len(y))
    if kind == "time":
        split = _split_by_time(y, times, contract, policy, fraction)
    elif kind == "group":
        if groups is None:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "A group split needs a group column.")
        names, inverse = np.unique(groups, return_inverse=True)
        sizes = np.bincount(inverse)[order := np.random.default_rng(seed).permutation(len(names))]
        take = int(np.searchsorted(np.cumsum(sizes), fraction * len(y))) + 1
        held = np.isin(inverse, order[:take])
        split = Split(everyone[~held], everyone[held], f"{take:,} of {len(names):,} groups held out; no group is on both sides.")
    else:
        train, holdout = train_test_split(everyone, test_size=fraction, random_state=seed, stratify=y if answers else None)
        split = Split(np.sort(train), np.sort(holdout), "A random share of rows held out" + (", with the same outcome mix." if answers else "."))
    split.decisions.insert(0, Decision(
        rule_id="SPLIT-001", subject="run", outcome=f"{kind} holdout", reason=split.description,
        facts={"train_rows": len(split.train), "holdout_rows": len(split.holdout)},
    ))
    if groups is not None and kind != "group":
        shared = np.isin(groups[split.holdout], np.unique(groups[split.train])).mean()
        if shared > 0:
            split.limitations.append(
                f"{shared:.1%} of holdout rows belong to a {contract.group_column} that also appears in training. "
                "Scores for entirely new ones may be lower."
            )
            split.decisions.append(Decision(
                rule_id="SPLIT-006", subject=contract.group_column or "", outcome="overlap reported",
                reason="Some groups appear in both training and holdout rows.", facts={"holdout_share": round(float(shared), 3)},
            ))
    return split


def _split_by_time(y, times, contract, policy, fraction) -> Split:
    timed = np.flatnonzero(~np.isnan(times))
    untimed = np.flatnonzero(np.isnan(times))
    if not len(timed):
        raise Ineligible("ELIG-005", "No row has a readable prediction time, so a time-based holdout is not possible.")
    blocks = _time_blocks(times[timed])
    starts, counts = np.unique(blocks, return_counts=True)
    if len(starts) < 2:
        raise Ineligible("ELIG-005", "All rows share one prediction time, so a time-based holdout is not possible.")
    held_share = 1 - np.cumsum(counts)[:-1] / len(timed)
    cutoff = starts[1:][np.argmin(np.abs(held_share - fraction))]
    holdout, before = timed[blocks >= cutoff], timed[blocks < cutoff]
    split = Split(before, holdout, f"The latest {len(holdout) / len(timed):.0%} of rows by {contract.prediction_time_column} held out.")
    if len(untimed):
        split.untimed = untimed
        split.decisions.append(Decision(
            rule_id="SPLIT-003", subject=contract.prediction_time_column, outcome="excluded from training",
            reason="These rows have no readable prediction time, so they cannot be shown to come before the holdout.",
            facts={"rows": len(untimed)},
        ))
        split.limitations.append(f"{len(untimed):,} labeled rows without a readable prediction time were left out.")
    if not contract.horizon_days:
        split.limitations.append("No time for outcomes to become known is declared, so training may use outcomes that were not known yet at the holdout start.")
        return split
    settled = before[times[before] < cutoff - contract.horizon_days]
    split.train, split.gap = settled, np.setdiff1d(before, settled)
    split.limitations.append(f"The newest holdout rows may be less than {contract.horizon_days} days old, so check that their outcomes are final.")
    if len(split.gap):
        split.description += f" The {contract.horizon_days} days before it are left out of training."
        split.decisions.append(Decision(
            rule_id="SPLIT-002", subject=contract.prediction_time_column, outcome="gap applied",
            reason="Outcomes of these rows would not have been known when the holdout starts.",
            facts={"rows": len(split.gap), "horizon_days": contract.horizon_days},
        ))
    return split


def _forward_folds(times: np.ndarray, train: np.ndarray, k: int, gap: float, start_share: float) -> list[tuple[np.ndarray, np.ndarray]]:
    """Validate on k successive blocks. Each fold trains only on rows whose outcomes were known when its block starts."""
    ordered = train[np.argsort(times[train], kind="stable")]
    blocks = _time_blocks(times[ordered])
    begin = int(len(ordered) * start_share)
    edges = [blocks[begin + i * (len(ordered) - begin) // k] for i in range(k)] + [np.inf]
    return [
        (np.sort(ordered[times[ordered] < start - gap]), np.sort(ordered[(blocks >= start) & (blocks < end)]))
        for start, end in zip(edges[:-1], edges[1:], strict=True)
    ]


def _waiting(kind: str, contract: PredictionContract) -> tuple[str, str]:
    if kind != "time" or not contract.horizon_days:
        return "", ""
    return f" after leaving out {contract.horizon_days} days for outcomes to become known", " More history or a shorter horizon would help."


def require_support(split: Split, kind: str, y: np.ndarray, contract: PredictionContract, policy: Policy) -> None:
    """The policy minimums must still hold once the gap and undated rows are left out."""
    answers = _answers(y, contract)
    waiting, advice = _waiting(kind, contract)
    used = np.concatenate([split.train, split.holdout])
    if not _enough(y[split.holdout], answers, MIN_HOLDOUT_ROWS, MIN_HOLDOUT_CLASS):
        raise Ineligible("ELIG-005", "The holdout would be too small to give a meaningful score.", holdout_rows=len(split.holdout))
    if not (_enough(y[used], answers, policy.min_labeled_rows, policy.min_minority_rows)
            and _enough(y[split.train], answers, 3 * MIN_FOLD_TRAIN_ROWS, 3 * MIN_FOLD_CLASS)):
        raise Ineligible(
            "ELIG-005", f"Too few examples are left for training{waiting or ' once the holdout is set aside'}.{advice}",
            train_rows=len(split.train), holdout_rows=len(split.holdout), required_rows=policy.min_labeled_rows, required_minority=policy.min_minority_rows,
        )


def make_folds(split: Split, kind: str, y: np.ndarray, times: np.ndarray, groups: np.ndarray | None,
               contract: PredictionContract, k: int, seed: int) -> None:
    """Folds made from training rows. Known outcomes come first, then keeping groups apart."""
    answers = _answers(y, contract)
    train, group = split.train, contract.group_column
    waiting, advice = _waiting(kind, contract)
    def usable(folds):
        return all(_enough(y[f], answers, MIN_FOLD_TRAIN_ROWS, MIN_FOLD_CLASS) and _enough(y[v], answers, MIN_FOLD_ROWS, MIN_FOLD_CLASS)
                   for f, v in folds)

    if kind == "time":
        options = (_forward_folds(times, train, k, contract.horizon_days or 0, share) for share in (0.5, 0.6, 0.7))
        folds = next((f for f in options if usable(f)), None)
        if folds is None:
            raise Ineligible("ELIG-005", f"Validation folds would have too few examples{waiting}.{advice}", folds=k, train_rows=len(train))
        how = f"{k} validation folds, each later than its training rows" + (f" by at least {contract.horizon_days} days." if waiting else ".")
        if groups is not None:
            apart = [(a[~np.isin(groups[a], groups[b])], b) for a, b in folds]
            if usable(apart):
                folds = apart
                how += f" No {group} is on both sides of a fold."
                split.limitations.append(f"Validation scores describe later rows from a {group} not seen in training. The holdout score includes familiar ones.")
            else:
                split.limitations.append(f"Validation and holdout scores describe later rows, including from a {group} seen in training. They do not show how well entirely new ones are predicted.")
    else:
        split.limitations.append("Holdout rows are not later than training rows, so the score does not show how well future rows are predicted.")
        if groups is not None and len(np.unique(groups[train])) >= 2 * k:
            splitter = (StratifiedGroupKFold if answers else GroupKFold)(k, shuffle=True, random_state=seed)
            folds = [(train[a], train[b]) for a, b in splitter.split(train, y[train], groups[train])]
            how = f"{k} validation folds keep rows from one {group} together."
        else:
            if groups is not None:
                split.limitations.append(f"There are too few groups in {group} to keep them apart in validation folds.")
            splitter = (StratifiedKFold if answers else KFold)(k, shuffle=True, random_state=seed)
            folds, how = [(train[a], train[b]) for a, b in splitter.split(train, y[train])], f"{k} random validation folds."
        if not usable(folds):
            raise Ineligible("ELIG-005", "Some validation folds would be too small to give a meaningful score.", folds=k, train_rows=len(train))
    split.folds = folds
    split.description += " " + how
    split.decisions.append(Decision(rule_id="SPLIT-004", subject="run", outcome="folds fixed", reason=how, facts={"folds": k}))


def fingerprint(ids: np.ndarray) -> str:
    return "sha256:" + hashlib.sha256("\n".join(map(str, sorted(ids.tolist()))).encode()).hexdigest()
