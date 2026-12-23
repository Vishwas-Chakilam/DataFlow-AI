"""Scores, the decision threshold and aggregate evidence about one set of predictions."""

from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

from luna_domain.contracts import PredictionContract, TaskType
from luna_domain.views import CalibrationBin, ClassResult, SubgroupResult

MIN_SUBGROUP_CLASS = 10
MAX_SUBGROUP_COLUMNS, MAX_SUBGROUPS = 6, 12
BINARY, MULTICLASS = TaskType.BINARY, TaskType.MULTICLASS
METRIC = {BINARY: "PR-AUC", MULTICLASS: "accuracy", TaskType.REGRESSION: "MAE"}
KEY = {BINARY: "pr_auc", MULTICLASS: "accuracy", TaskType.REGRESSION: "mae"}


def right(y: np.ndarray, predicted: np.ndarray) -> np.ndarray:
    """Several categories: whether the most likely answer is the true one. `predicted` has one column per answer."""
    return predicted.argmax(axis=1) == y


def metric(y: np.ndarray, predicted: np.ndarray, task: TaskType) -> float:
    if task is BINARY:
        return float(average_precision_score(y, predicted))
    return float(right(y, predicted).mean()) if task is MULTICLASS else float(np.mean(np.abs(y - predicted)))


def gain(score: float, reference: float, higher_is_better: bool) -> float:
    """Improvement over a reference: absolute for shares such as PR-AUC, relative for errors."""
    return score - reference if higher_is_better else (reference - score) / max(reference, 1e-12)


def confusion(y: np.ndarray, flagged: np.ndarray) -> dict[str, int]:
    actual = y == 1
    return {"tp": int((flagged & actual).sum()), "fp": int((flagged & ~actual).sum()),
            "fn": int((~flagged & actual).sum()), "tn": int((~flagged & ~actual).sum())}


def error_cost(counts: dict[str, int], contract: PredictionContract) -> float:
    total = max(sum(counts.values()), 1)
    return (counts["fp"] * contract.cost_false_positive + counts["fn"] * contract.cost_false_negative) / total


def cost_threshold(contract: PredictionContract) -> float:
    """The best cut for well-calibrated probabilities, from the declared costs alone."""
    return contract.cost_false_positive / (contract.cost_false_positive + contract.cost_false_negative)


def choose_threshold(y: np.ndarray, probability: np.ndarray, contract: PredictionContract) -> float:
    """The cut with the lowest total cost, placed midway between neighbouring scores."""
    order = np.argsort(-probability, kind="stable")
    p, positive = probability[order], y[order] == 1
    fp = np.concatenate([[0], np.cumsum(~positive)])
    fn = positive.sum() - np.concatenate([[0], np.cumsum(positive)])
    cost = fp * contract.cost_false_positive + fn * contract.cost_false_negative
    edges = np.concatenate([[1.0], p, [0.0]])
    cuts = (edges[:-1] + edges[1:]) / 2  # cut i flags the i highest scores
    allowed = edges[:-1] - edges[1:] > 1e-6
    allowed[0] = True  # flagging nothing is always possible
    return float(cuts[np.argmin(np.where(allowed, cost, np.inf))])


def holdout_metrics(y: np.ndarray, predicted: np.ndarray, task: TaskType, threshold: float | None,
                    contract: PredictionContract) -> dict[str, float]:
    if task is MULTICLASS:
        hit = right(y, predicted)
        return {"accuracy": float(hit.mean()), "balanced_accuracy": float(np.mean([hit[y == c].mean() for c in np.unique(y)]))}
    if task is TaskType.REGRESSION:
        return {"mae": metric(y, predicted, task), "rmse": float(np.sqrt(np.mean((y - predicted) ** 2)))}
    counts = confusion(y, predicted >= threshold)
    return {
        "pr_auc": metric(y, predicted, task), "roc_auc": float(roc_auc_score(y, predicted)),
        "precision": counts["tp"] / max(counts["tp"] + counts["fp"], 1),
        "recall": counts["tp"] / max(counts["tp"] + counts["fn"], 1),
        "brier": float(np.mean((predicted - y) ** 2)), "error_cost_per_row": error_cost(counts, contract),
    }


def _ranking(predicted: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Rows from highest to lowest score, and the last position of each distinct score."""
    order = np.argsort(-predicted, kind="stable")
    return order, np.append(np.flatnonzero(np.diff(predicted[order])), len(order) - 1)


def _average_precision(positive: np.ndarray, drawn: np.ndarray, last: np.ndarray) -> float:
    """The same value as scikit-learn's for rows already ranked, each counted `drawn` times."""
    flagged, hits = np.cumsum(drawn)[last], np.cumsum(drawn * positive)[last]
    return float(np.diff(hits, prepend=0) @ (hits / np.maximum(flagged, 1)) / hits[-1])


def _weighted_metric(y: np.ndarray, predicted: np.ndarray, task: TaskType):
    """The same value as `metric` on repeated rows, computed from how often each row was drawn."""
    if task is not BINARY:
        error = right(y, predicted).astype(float) if task is MULTICLASS else np.abs(y - predicted)
        return lambda times: float(times @ error / times.sum())
    order, last = _ranking(predicted)
    return lambda times: _average_precision(y[order], times[order], last)


def chance_score(y: np.ndarray, predicted: np.ndarray, seed: int) -> float:
    """The PR-AUC that shuffled outcomes stay under 97.5% of the time.

    On small samples a meaningless ranking scores above the positive rate on average, and resampling
    does not reveal that.
    """
    rng = np.random.default_rng(seed)
    _, last = _ranking(predicted)
    once = np.ones(len(y))
    return float(np.percentile([_average_precision(rng.permutation(y), once, last) for _ in range(1000)], 97.5))


def bootstrap(y: np.ndarray, predicted: np.ndarray, constant: np.ndarray, groups: np.ndarray | None, task: TaskType,
              seed: int) -> tuple[list[float], float]:
    """95% interval for the score, and the low end of the 95% interval for the gain over the baseline.

    Both come from the same resamples. Whole groups are drawn together because their rows are not independent.
    """
    rng = np.random.default_rng(seed)
    inverse = np.arange(len(y)) if groups is None else np.unique(groups, return_inverse=True)[1]
    units = int(inverse.max()) + 1
    model, baseline = _weighted_metric(y, predicted, task), _weighted_metric(y, constant, task)
    scores, gains = [], []
    for _ in range(1000):
        times = np.bincount(rng.integers(0, units, units), minlength=units)[inverse]
        if times.sum() == 0 or (task is BINARY and not 0 < times @ y < times.sum()):
            continue
        scores.append(model(times))
        gains.append(gain(scores[-1], baseline(times), task is not TaskType.REGRESSION))
    return [float(v) for v in np.percentile(scores, [2.5, 97.5])], float(np.percentile(gains, 2.5))


def calibration_bins(y: np.ndarray, predicted: np.ndarray, min_group: int) -> list[CalibrationBin]:
    count = min(10, len(y) // max(3 * min_group, 30))
    order = np.argsort(predicted, kind="stable")
    return [CalibrationBin(predicted=float(predicted[b].mean()), observed=float(y[b].mean()), n=len(b))
            for b in np.array_split(order, max(count, 1))]


def subgroup_results(columns: dict[str, np.ndarray], known: dict[str, list[str]], y: np.ndarray, predicted: np.ndarray,
                     task: TaskType, min_group: int) -> tuple[list[SubgroupResult], int]:
    """Holdout score per category. Returns the results and how many small groups were withheld."""
    results, withheld = [], 0
    for column, values in list(columns.items())[:MAX_SUBGROUP_COLUMNS]:
        names, inverse = np.unique(values.astype(str), return_inverse=True)
        sizes = np.bincount(inverse)
        for g in sorted(range(len(names)), key=lambda g: (-sizes[g], names[g]))[:MAX_SUBGROUPS]:
            if sizes[g] < min_group or names[g] not in known[column]:
                withheld += 1
                continue
            rows = inverse == g
            enough = sizes[g] >= 30 and (task is not BINARY or min(y[rows].sum(), sizes[g] - y[rows].sum()) >= MIN_SUBGROUP_CLASS)
            results.append(SubgroupResult(
                column=column, group=names[g], n=int(sizes[g]),
                metric=metric(y[rows], predicted[rows], task) if enough else None,
                note=None if enough else "Insufficient evidence for a score.",
            ))
    return results, withheld


def class_results(y: np.ndarray, predicted: np.ndarray, labels: list[str]) -> list[ClassResult]:
    said = predicted.argmax(axis=1)
    return [ClassResult(
        label=label, n=int((y == c).sum()), found=float((said[y == c] == c).mean()) if (y == c).any() else 0.0,
        right_when_said=float((y[said == c] == c).mean()) if (said == c).any() else None,
    ) for c, label in enumerate(labels)]
