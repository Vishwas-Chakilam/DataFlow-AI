"""Every model DataFlowAI can train, in words a business reader understands. No library is imported here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

from .contracts import TaskType

Algorithm = Literal[
    "linear", "neighbors", "forest", "extra_trees", "boosting", "neural",  # with an outcome
    "smoothing",  # forecasts
    "kmeans", "mixture", "hierarchy",  # groups
    "isolation",  # unusual records
]
ALGORITHMS: tuple[str, ...] = get_args(Algorithm)
BASELINE = "baseline"
_OUTCOME = (TaskType.BINARY, TaskType.MULTICLASS, TaskType.REGRESSION)
_F, _G, _U = TaskType.FORECAST, TaskType.GROUPS, TaskType.UNUSUAL


@dataclass(frozen=True)
class AlgorithmWords:
    key: str
    name: str
    technical: dict[TaskType, str]  # also says which goals it serves
    how: str
    good: str
    limits: str
    deep: bool = False
    rank: int = 0  # simpler models come first and win when scores are close


def _same(name: str, *tasks: TaskType) -> dict[TaskType, str]:
    return dict.fromkeys(tasks, name)


CATALOG: dict[str, AlgorithmWords] = {a.key: a for a in (
    AlgorithmWords(
        "linear", "Weighted score",
        {TaskType.BINARY: "Logistic regression", TaskType.MULTICLASS: "Multinomial logistic regression", TaskType.REGRESSION: "Ridge regression",
         _F: "Ridge regression on recent periods"},
        "Adds up the fields, giving each one a fixed weight.", "Easy to explain and steady on small data.",
        "Misses patterns that only appear when two fields act together.", rank=1),
    AlgorithmWords(
        "smoothing", "Trend and season", _same("Holt-Winters exponential smoothing", _F),
        "Follows the level, the trend and the repeating season, trusting recent periods more.", "Dependable with a short history.",
        "Reacts slowly to a sudden change.", rank=2),
    AlgorithmWords(
        "neighbors", "Similar past cases", {**_same("k-nearest neighbours", *_OUTCOME), _U: "Local outlier factor"},
        "Looks up the most similar past records and copies what happened to them.", "Simple to picture, and needs no assumptions.",
        "Weak when there are many fields. Its file holds the scaled past records, so its download is larger and more sensitive.", rank=3),
    AlgorithmWords(
        "forest", "Forest of decision trees", {**_same("Random forest", *_OUTCOME), _F: "Random forest on recent periods"},
        "Asks hundreds of small question trees and combines their answers.", "Finds combinations of fields without tuning.",
        "Cannot predict beyond the values it has seen.", rank=4),
    AlgorithmWords(
        "extra_trees", "Forest with random splits", _same("Extremely randomized trees", *_OUTCOME),
        "Like the forest, but each tree splits at random points, which averages out noise.", "Often steadier than the forest on noisy data.",
        "Cannot predict beyond the values it has seen.", rank=5),
    AlgorithmWords(
        "boosting", "Trees that learn from mistakes", {**_same("Histogram gradient boosting", *_OUTCOME), _F: "Histogram gradient boosting on recent periods"},
        "Builds small trees one after another, each correcting the last.", "Often the most accurate on business tables.",
        "Needs more records than simpler models and is harder to explain.", rank=6),
    AlgorithmWords(
        "neural", "Neural network",
        {**_same("Feed-forward network with category embeddings (PyTorch)", *_OUTCOME), _F: "Recurrent network, GRU (PyTorch)", _U: "Autoencoder (PyTorch)"},
        "Deep learning: layers of connected units learn their own combinations of the fields.", "Can pick up subtle patterns in large tables.",
        "Needs the most records and time, and is the hardest to explain.", deep=True, rank=7),
    AlgorithmWords(
        "kmeans", "Groups around a centre", _same("K-means", _G),
        "Places each record with the nearest typical record.", "Clear groups that are easy to describe.", "Assumes groups of a similar spread.", rank=1),
    AlgorithmWords(
        "mixture", "Overlapping groups", _same("Gaussian mixture", _G),
        "Allows groups of different shapes that overlap at the edges.", "Better when groups differ in spread.", "Can be unstable with few records.", rank=2),
    AlgorithmWords(
        "hierarchy", "Groups built step by step", _same("Agglomerative clustering (Ward)", _G),
        "Starts with single records and keeps joining the two closest groups.", "Finds small, tight groups.",
        "Learns from at most 5,000 records; the rest join the nearest group.", rank=3),
    AlgorithmWords(
        "isolation", "Easy to single out", _same("Isolation forest", _U),
        "Splits records at random. The unusual ones end up alone after a few splits.", "Fast, and works with many fields.",
        "Can miss a record that is only unusual next to similar ones.", rank=1),
)}


def algorithms_for(task: TaskType) -> list[str]:
    """Simplest first."""
    return [a.key for a in sorted(CATALOG.values(), key=lambda a: a.rank) if task in a.technical]


def plain_name(key: str, task: TaskType) -> str:
    if key != BASELINE:
        return CATALOG[key].name
    return {
        TaskType.BINARY: "Guessing without a model", TaskType.MULTICLASS: "Always the most common answer", TaskType.REGRESSION: "Always the middle value",
        TaskType.FORECAST: "Repeating the last season", TaskType.GROUPS: "Records with no groups", TaskType.UNUSUAL: "Picking records at random",
    }[task]


def technical_name(key: str, task: TaskType) -> str:
    if key != BASELINE:
        return CATALOG[key].technical[task]
    return {
        TaskType.BINARY: "Class rate only", TaskType.MULTICLASS: "Majority class", TaskType.REGRESSION: "Median only",
        TaskType.FORECAST: "Seasonal naive", TaskType.GROUPS: "Shuffled columns", TaskType.UNUSUAL: "Random choice",
    }[task]
