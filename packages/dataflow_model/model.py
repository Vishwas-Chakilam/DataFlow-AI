"""What `model.pkl` holds: one object that takes a pandas table with your original column names."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from .answers import answers
from .features import build_inputs, parse_fields, row_notes
from .forecast import ahead_of


def to_frame(inputs: dict[str, np.ndarray]) -> pd.DataFrame:
    return pd.DataFrame({n: pd.Series(v[:, 0], dtype=v.dtype) for n, v in inputs.items()})


def _text(value: Any) -> str | None:
    """A cell as it would be written in a CSV file, because that is what the model learned from."""
    if value is None or value is pd.NaT or (isinstance(value, float) and np.isnan(value)) or value is pd.NA:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, date):  # includes timestamps
        return value.isoformat()
    if isinstance(value, np.generic):
        return _text(value.item())
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))  # pandas turns whole numbers into 3.0 when a column has gaps
    return str(value)


def text_columns(table: pd.DataFrame, names: list[str]) -> dict[str, list[str | None]]:
    if not isinstance(table, pd.DataFrame):
        raise TypeError("Give the model a pandas DataFrame with your original column names.")
    missing = [n for n in names if n not in table.columns]
    if missing:
        raise ValueError("The table is missing these columns: " + ", ".join(missing))
    return {n: [_text(v) for v in table[n].astype(object)] for n in names}


class TableModel:
    """Predicts, groups or checks one record per row."""

    def __init__(self, spec: dict[str, Any], pipeline: Any):
        self.spec, self.pipeline = spec, pipeline

    def __repr__(self) -> str:
        return f"<DataFlowAI model: {self.spec['title']}>"

    @property
    def columns(self) -> list[str]:
        """The columns your table needs. Others are ignored."""
        return [c["name"] for c in self.spec["columns"]]

    def _raw(self, columns: dict[str, list[str | None]]) -> tuple[np.ndarray, list[str]]:
        parsed = parse_fields(columns, self.spec)
        frame = to_frame(build_inputs(parsed, self.spec))
        return np.asarray(getattr(self.pipeline, self.spec["output"]["method"])(frame)), row_notes(parsed, self.spec)

    def answers(self, columns: dict[str, list[str | None]]) -> tuple[dict[str, np.ndarray], list[str]]:
        raw, notes = self._raw(columns)
        return answers(raw, self.spec["output"]), notes

    def predict(self, table: pd.DataFrame) -> pd.Series:
        """The answer for each row."""
        found, _ = self.answers(text_columns(table, self.columns))
        name = list(found)[-1]
        return pd.Series(found[name], index=table.index, name=name)

    def predict_proba(self, table: pd.DataFrame) -> pd.DataFrame:
        """How likely each possible answer is. Only for models that choose between answers."""
        output = self.spec["output"]
        if output["type"] not in ("probability", "categories"):
            raise TypeError("This model does not choose between answers, so it has no probabilities.")
        raw, _ = self._raw(text_columns(table, self.columns))
        labels = output["labels"] if output["type"] == "categories" else [output["labels"]["negative"], output["labels"]["positive"]]
        return pd.DataFrame(raw, index=table.index, columns=labels)

    def predict_table(self, table: pd.DataFrame) -> pd.DataFrame:
        """Everything: the answer, how sure the model is, and what was missing in each row."""
        found, notes = self.answers(text_columns(table, self.columns))
        return pd.DataFrame({**found, "notes": notes}, index=table.index)


class ForecastModel:
    """Looks ahead from past records."""

    def __init__(self, spec: dict[str, Any], pipeline: Any = None):
        self.spec, self.pipeline = spec, pipeline

    def __repr__(self) -> str:
        return f"<DataFlowAI forecast: {self.spec['title']}>"

    @property
    def columns(self) -> list[str]:
        return [c["name"] for c in self.spec["columns"]]

    def _step(self, inputs: np.ndarray) -> np.ndarray:
        return self.pipeline.predict(inputs)

    def rows_ahead(self, columns: dict[str, list[str | None]] | None = None, periods: int | None = None) -> list[dict[str, Any]]:
        return ahead_of(self.spec, columns, periods, self._step)

    def forecast(self, periods: int | None = None) -> pd.DataFrame:
        """What comes after the history the model was trained on."""
        return pd.DataFrame(self.rows_ahead(None, periods))

    def predict(self, table: pd.DataFrame, periods: int | None = None) -> pd.DataFrame:
        """What comes after the records in this table, which needs the original date and value columns."""
        return pd.DataFrame(self.rows_ahead(text_columns(table, self.columns), periods))
