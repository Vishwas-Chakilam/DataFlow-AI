"""From raw model outputs to answers. The pickle and the ONNX file share these rules. Needs numpy only."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np


def answers(raw: np.ndarray, output: Mapping[str, Any]) -> dict[str, np.ndarray]:
    """Named result columns, one value per record. The first one is the number that checks compare."""
    kind = output["type"]
    if kind == "probability":
        chance = np.asarray(raw)[:, 1].astype(np.float64)
        labels = np.array([output["labels"]["negative"], output["labels"]["positive"]], dtype=object)
        return {"probability": chance, "prediction": labels[(chance >= output["threshold"]).astype(int)]}
    if kind == "categories":
        table = np.asarray(raw).astype(np.float64)
        best = table.argmax(axis=1)
        return {"probability": table[np.arange(len(table)), best], "prediction": np.array(output["labels"], dtype=object)[best]}
    if kind == "value":
        return {"predicted_value": np.asarray(raw).reshape(-1).astype(np.float64) * output["scale"] + output["center"]}
    if kind == "group":
        number = np.asarray(raw).reshape(-1).astype(np.int64)
        return {"group_number": number.astype(np.float64) + 1, "group": np.array(output["labels"], dtype=object)[number]}
    if kind == "unusual":
        score = np.asarray(raw).reshape(-1).astype(np.float64) * output["sign"]
        return {"unusual_score": score, "unusual": np.where(score >= output["threshold"], "yes", "no").astype(object)}
    raise ValueError("feature_spec.json describes an unknown kind of answer")


def safe_text(text: str) -> str:
    """Stop a spreadsheet from running text as a formula."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def rows(result: Mapping[str, np.ndarray], notes: Sequence[str], first: int = 1) -> list[list[str]]:
    """CSV rows: row number, each answer, then notes about missing or unreadable fields."""
    columns = [[f"{v:.9g}" if isinstance(v, float) else safe_text(str(v)) for v in values.tolist()] for values in result.values()]
    return [[str(first + i), *(c[i] for c in columns), safe_text(notes[i])] for i in range(len(notes))]


def header(output: Mapping[str, Any]) -> list[str]:
    names = {
        "probability": ["probability", "prediction"], "categories": ["probability", "prediction"], "value": ["predicted_value"],
        "group": ["group_number", "group"], "unusual": ["unusual_score", "unusual"],
    }[output["type"]]
    return ["row", *names, "notes"]
