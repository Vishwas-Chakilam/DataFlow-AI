"""The two pieces of work done for each model, each in its own process: checking it on folds, and building it.

This is the only place that writes a pickle. The app never opens one, except this fresh file in the
sandboxed check that decides whether it is offered (verify_runner.py).
"""

from __future__ import annotations

import json
import pickle  # noqa: S403 - written here, never read here
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from dataflow_model.answers import answers
from dataflow_model.model import TableModel
from luna_domain.contracts import TaskType

from . import evaluate, recipes

PICKLE_PROTOCOL = 5
LOCAL_PARITY = 1e-4
SCRAMBLES = 3


def cross_validate(recipe: str, inputs: recipes.Inputs, y: np.ndarray, folds: list, task: TaskType, seed: int, min_count: int,
                   seconds: float) -> dict[str, Any]:
    """Fold scores and out-of-fold predictions, or a status of "skipped" when it would not finish in time."""
    began, scores = time.monotonic(), []
    shape = (len(y), int(y.max()) + 1) if task is TaskType.MULTICLASS else (len(y),)
    predictions = np.full(shape, np.nan)
    for i, (learn, check) in enumerate(folds):
        spent = time.monotonic() - began
        if spent + (spent / i if i else 0) * (len(folds) - i) > seconds:
            return {"status": "skipped", "seconds": spent}
        model = recipes.fit(recipe, recipes.take(inputs, learn), y[learn], task, seed, min_count)
        predictions[check] = model.predict(recipes.take(inputs, check))
        scores.append(evaluate.metric(y[check], predictions[check], task))
    return {"status": "evaluated", "scores": scores, "predictions": predictions, "seconds": time.monotonic() - began}


@dataclass
class Order:
    """Everything needed to build one model once the choice between models is made."""

    recipe: str
    task: TaskType
    inputs: recipes.Inputs
    y: np.ndarray | None
    seed: int
    min_count: int
    spec: dict[str, Any]
    held: recipes.Inputs
    held_y: np.ndarray | None = None
    cases: list[tuple[str, recipes.Inputs]] = field(default_factory=list)
    count: int = 0  # groups only
    package: bool = True


def make(order: Order) -> recipes.Fitted:
    if order.task is TaskType.GROUPS:
        return recipes.fit_groups(order.recipe, order.inputs, order.count, order.seed, order.min_count)
    if order.task is TaskType.UNUSUAL:
        return recipes.fit_unusual(order.recipe, order.inputs, order.seed, order.min_count)
    return recipes.fit(order.recipe, order.inputs, order.y, order.task, order.seed, order.min_count)


def build(order: Order) -> dict[str, Any]:
    """Fit on every training row, predict the held-out rows and write the model's files."""
    began = time.monotonic()
    fitted = make(order)
    result: dict[str, Any] = {"held": fitted.predict(order.held) if order.y is not None else fitted.raw(order.held), "used_rows": fitted.used_rows}
    if order.held_y is not None and order.recipe != "baseline":
        result["effects"] = _effects(fitted, order)
    if order.package:
        spec = order.spec | {"output": order.spec["output"] | {"method": fitted.method}}
        if spec["output"]["type"] == "value":
            spec["output"] |= {"center": fitted.center, "scale": fitted.scale}
        onnx, problem = _convert(fitted, order, spec["output"])
        spec = plain(spec)
        result |= {
            "spec": spec, "onnx_problem": problem,
            "files": {"model.pkl": pickle.dumps(TableModel(spec, fitted.pipeline), PICKLE_PROTOCOL)} | ({"model.onnx": onnx} if onnx else {}),
            "answers": [_answer(fitted.raw(inputs), spec["output"]) for _, inputs in order.cases],
        }
    return result | {"seconds": time.monotonic() - began}


def plain(spec: dict[str, Any]) -> dict[str, Any]:
    """The same content always becomes the same pickle bytes, however its parts were shared in memory."""
    return json.loads(json.dumps(spec, sort_keys=True))


def _convert(fitted: recipes.Fitted, order: Order, output: dict[str, Any]) -> tuple[bytes | None, str | None]:
    """The portable copy, or why there is none. The pickle does not depend on it."""
    try:
        body, name = recipes.convert(fitted, order.inputs)
        for inputs in (recipes.take(order.inputs, np.arange(min(len(next(iter(order.inputs.values()))), 2000))), *(i for _, i in order.cases)):
            if not recipes.onnx_difference(body, name, fitted, inputs) <= LOCAL_PARITY:
                return None, "The portable copy did not give the same answers, so only the Python file is offered."
        output["onnx_output"] = name
        return body, None
    except Exception:  # converters raise many types, and their messages may quote data
        return None, "This model could not be turned into the portable format, so only the Python file is offered."


def _answer(raw: np.ndarray, output: dict[str, Any]) -> dict[str, Any]:
    named = list(answers(raw, output).values())
    return {"numbers": named[0].tolist(), "labels": named[1].tolist() if len(named) > 1 else None}


def _effects(fitted: recipes.Fitted, order: Order) -> dict[str, float]:
    """How much worse the held-out score gets when one field's values are swapped between records."""
    higher = order.task is not TaskType.REGRESSION
    pick = np.random.default_rng(order.seed).permutation(len(order.held_y))[:5000]
    held, y = recipes.take(order.held, pick), order.held_y[pick]
    whole = evaluate.metric(y, fitted.predict(held), order.task)
    sources: dict[str, list[str]] = {}
    for item in order.spec["features"]:
        sources.setdefault(item["column"], []).append(item["input"])
    effects = {}
    for column, names in sources.items():
        rng, losses = np.random.default_rng(order.seed), []
        for _ in range(SCRAMBLES):
            mixed = rng.permutation(len(y))
            score = evaluate.metric(y, fitted.predict(held | {n: held[n][mixed] for n in names}), order.task)
            losses.append(whole - score if higher else score - whole)
        effects[column] = max(float(np.mean(losses)), 0.0)
    return effects
