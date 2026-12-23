"""What a score means, in everyday words. Numbers come from the evidence; nothing here adds a claim of its own."""

from __future__ import annotations

from luna_domain.contracts import PredictionContract, TaskType

ALWAYS = [
    "Do not use it as the only basis for a decision about a person.",
    "Check its answers against what really happens, and train it again when they drift apart.",
]


def often(share: float, *compared: float) -> str:
    """8 times out of 10, or out of 100 when the numbers it is compared with would look the same or misleading."""
    tens = [round(v * 10) for v in (share, *compared)]
    fine = len(set(tens)) < len(tens) or any(abs(v * 10 - t) > 0.35 for v, t in zip((share, *compared), tens, strict=True)) or 0 in tens or 10 in tens
    base = 100 if fine else 10
    return f"{round(share * base)} times out of {base}"


def amount(value: float, unit: str | None = None) -> str:
    size = abs(value)
    text = f"{value:,.0f}" if size >= 100 else f"{value:,.1f}" if size >= 10 else f"{value:.2g}" if size else "0"
    return f"{text} {unit}" if unit else text


def default_title(contract: PredictionContract) -> str:
    target = contract.target_column
    return contract.title or {
        TaskType.BINARY: f"Predict whether {target} is “{contract.positive_label}”", TaskType.MULTICLASS: f"Predict {target}",
        TaskType.REGRESSION: f"Predict {target}", TaskType.GROUPS: "Group similar records", TaskType.UNUSUAL: "Find unusual records",
        TaskType.FORECAST: f"Forecast {'the number of records' if target is None else target} per {contract.period}",
    }[contract.task]


def yes_no(label: str, metrics: dict[str, float], rate: float) -> tuple[str, str]:
    right, found = metrics["precision"], metrics["recall"]
    if found == 0:
        return f"It never answers “{label}” at the current setting.", f"“{label}” is the true answer {often(rate)}."
    return (f"When it says “{label}”, it is right {often(right, rate)}. It finds “{label}” {often(found)} when it is the true answer.",
            f"Picking records without a model would be right {often(rate, right)}.")


def categories(accuracy: float, common: float, label: str) -> tuple[str, str]:
    return f"Right {often(accuracy, common)}.", f"Always answering “{label}” would be right {often(common, accuracy)}."


def number(error: float, baseline: float, unit: str | None) -> tuple[str, str]:
    return f"Typically off by {amount(error, unit)}.", f"Always guessing the middle value would typically be off by {amount(baseline, unit)}."


def unproven(task: TaskType) -> str:
    return {
        TaskType.FORECAST: "Not more accurate than repeating the past.", TaskType.GROUPS: "No clear and steady groups found.",
        TaskType.UNUSUAL: "Not clearly better at finding odd records than picking at random.",
    }.get(task, "Not clearly better than guessing without a model.")
