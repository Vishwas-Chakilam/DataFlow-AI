"""Text files in a model download. Built only from the spec and the training evidence."""

from __future__ import annotations

import re
from typing import Any

NAMES = {
    "pr_auc": "PR-AUC", "roc_auc": "ROC AUC", "precision": "Precision", "recall": "Recall", "brier": "Brier score",
    "error_cost_per_row": "Error cost per row", "mae": "MAE", "rmse": "RMSE", "accuracy": "Accuracy", "balanced_accuracy": "Balanced accuracy",
    "separation": "Separation (silhouette)", "steadiness": "Steadiness (adjusted Rand index)", "found": "Planted odd records found",
    "flagged": "Ordinary records flagged", "mixed_found": "Found: values mixed from other records", "extreme_found": "Found: extreme values",
}
PYTHON = "3.12"
LICENSES = {
    "numpy": ("BSD-3-Clause", "https://github.com/numpy/numpy"), "pandas": ("BSD-3-Clause", "https://github.com/pandas-dev/pandas"),
    "scikit-learn": ("BSD-3-Clause", "https://github.com/scikit-learn/scikit-learn"), "scipy": ("BSD-3-Clause", "https://github.com/scipy/scipy"),
    "onnxruntime": ("MIT", "https://github.com/microsoft/onnxruntime"),
}


def md(value: Any) -> str:
    """Column names and labels come from the customer's file; keep them from acting as markup."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", " ".join(str(value).split()))


def _table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(md(c) for c in row) + " |" for row in rows])


def _number(value: float | None) -> str:
    return "" if value is None else f"{value:.4g}"


def _bullets(items: list[str]) -> list[str]:
    return [f"- {md(item)}" for item in items]


def requirements(versions: dict[str, str]) -> str:
    return "".join(f"{name}=={number}\n" for name, number in sorted(versions.items()) if name != "python")


def reasons(card: dict[str, Any], spec: dict[str, Any], tolerance: float, checked: list[str]) -> str:
    """Why this model, how good it is, where it is weak, and the technical evidence at the end."""
    run, model = card["run"], card["model"]
    baseline = model["recipe"] == "baseline"
    parts = [f"# Why this model, and how far to trust it: {md(spec['title'])}", "", "Created with DataFlowAI.", ""]
    if baseline:
        parts += ["**This is a baseline, not a trained predictor.** It returns the same value for every row.", ""]
    parts += [f"**Model:** {md(model['name'])}. {md(model['how_it_works'])}", "", "## How good is it?", "", md(model["headline"]), ""]
    if model["comparison"]:
        parts += [md(model["comparison"]), ""]
    if model["why"]:
        parts += ["## Why this one?", "", md(model["why"]), ""]
    if model["drivers"]:
        parts += ["## What it pays most attention to", "", _table(["Field", "Part of the total effect"], [[d["column"], f"{d['share']:.0%}"] for d in model["drivers"]]), "",
                  "This shows what the model uses. It does not show what causes the outcome.", ""]
    if model["groups"]:
        parts += ["## The groups", "", _table(["Group", "Records", "Share", "What stands out"], [[g["label"], f"{g['size']:,}", f"{g['share']:.0%}", "; ".join(g["highlights"])] for g in model["groups"]]), ""]
    parts += ["## Where it is weak", "", *(_bullets(model["weak_spots"]) or ["- No group of records stood out as clearly worse. Small groups could not be judged."]), "",
              "## When not to use it", "", *_bullets(model["avoid_when"]), "", "## Limits of the evidence", "", *_bullets(run["limitations"]), "",
              "---", "", "# Technical details", "", f"- Method: {md(model['technical_name'])}", f"- Learned from {card['used_rows']:,} {'periods' if spec['task'] == 'forecast' else 'rows'}",
              f"- Goal type: {spec['task']}", f"- One record is: {md(spec['prediction_unit'])}"]
    if spec["target"]:
        parts.append(f"- Predicted column: {md(spec['target'])}")
    output = spec.get("output") or {}
    if output.get("type") == "probability":
        parts.append(f"- Answers “{md(output['labels']['positive'])}” when the probability is at least {output['threshold']:.6g}. {md(run['threshold_rule'] or 'Set from the declared costs alone.')}")
    if output.get("unit"):
        parts.append(f"- Unit: {md(output['unit'])}")
    parts += ["", md(run["split_description"] or ""), "", f"{run['train_rows']:,} training and {run['holdout_rows']:,} held-out. The held-out part was opened once, after the recommendation was fixed.", "",
              _table(["Tried", f"Mean validation {run['metric']}", "Spread between folds", "Status"],
                     [[c["name"], _number(c["mean"]) if c["fold_scores"] else "", _number(c["std"]) if c["fold_scores"] else "", c["note"] or c["status"]] for c in run["candidates"]])]
    if model["metrics"]:
        parts += ["", _table(["Held-out score", "This model", "Baseline"], [[NAMES.get(k, k), _number(v), _number(run["baseline_holdout_metrics"].get(k))] for k, v in model["metrics"].items()])]
    if model["interval"]:
        parts += ["", f"95% interval for {run['metric']}: {_number(model['interval'][0])} to {_number(model['interval'][1])}."]
    parts += ["", _table(["Field", "Read as", "Unit", "Date order"], [[c["name"], c["kind"], c.get("unit") or "", (c.get("date_order") or "").replace("_", " ")] for c in spec["columns"]])]
    if run["features_excluded"]:
        parts += ["", "Fields left out:", "", _table(["Field", "Rule", "Reason"], [[d["subject"], d["rule_id"], d["reason"]] for d in run["features_excluded"]])]
    parts += ["", *(f"- {line}" for line in checked), f"- Random seed {run['seed']}. Largest allowed difference from the trained model: {tolerance:.3g}.", "",
              _table(["Training component", "Version"], sorted(run["environment"].items())), ""]
    return "\n".join(parts)


def _use(spec: dict[str, Any]) -> tuple[str, str]:
    """Notebook lines and what they return."""
    task = spec["task"]
    if task == "forecast":
        return ("model.forecast()              # the periods after the history it learned from\nmodel.predict(table)          # the periods after the records in your table",
                f"One line per {spec['period']}: `period_start`, `forecast`, and a likely `low` and `high`.")
    lines = 'model.predict(table)          # the answer for each record\nmodel.predict_table(table)    # answers with details, and notes about gaps'
    if task in ("binary", "multiclass"):
        lines += "\nmodel.predict_proba(table)    # how likely each answer is"
    what = {
        "binary": "`probability` (from 0 to 1), `prediction` and `notes`.", "multiclass": "`probability` of the chosen answer, `prediction` and `notes`.",
        "regression": "`predicted_value` and `notes`.", "groups": "`group_number`, `group` and `notes`.",
        "unusual": "`unusual_score` (higher is stranger), `unusual` (yes or no) and `notes`.",
    }[task]
    return lines, f"One line per record: {what} Notes name fields that were missing, unreadable or held a value the model does not know."


def readme(card: dict[str, Any], spec: dict[str, Any], has_onnx: bool, holds_records: bool) -> str:
    title = md(spec["title"])
    lines, result = _use(spec)
    columns = "\n".join(f"- {md(c['name'])}" for c in spec["columns"])
    forecast = spec["task"] == "forecast"
    portable = """
## Without Python objects: model.onnx

`model.onnx` gives the same answers and holds no code. It needs two small packages.

```
python -m venv onnx-env
onnx-env/bin/python -m pip install -r requirements-onnx.txt
onnx-env/bin/python score.py input.csv -o predictions.csv
```

On Windows use `onnx-env\\Scripts\\python`, and install the current Microsoft Visual C++ Redistributable (x64) first.
""" if has_onnx else "\nThere is no `model.onnx` in this download, because this model could not be converted without changing its answers.\n"
    records = "\n> **Row-level data inside.** This model answers by looking up past records, so `model.pkl` contains them in scaled form.\n> Protect it like the original data.\n" if holds_records else ""
    return f"""# {title}

This model was created with DataFlowAI. Read `REASONS.md` for how good it is, why it was chosen and when not to use it.

> **Safety.** `model.pkl` is a Python pickle. Opening a pickle runs code, so only open it if you trust where this
> download came from. `predict.py` first checks that the file is the one listed in `manifest.json`.
{records}
## 1. Set it up once

You need Python {PYTHON}. Unzip the download, open a terminal in its folder and run:

Linux or macOS:

```
python{PYTHON} -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python predict.py --check
```

Windows:

```
py -{PYTHON} -m venv .venv
.venv\\Scripts\\python -m pip install -r requirements.txt
.venv\\Scripts\\python predict.py --check
```

The last command should say `Check passed`. Use the exact versions in `requirements.txt`: a pickle may fail or
answer differently with others. Only the installation needs a network.

## 2. Use it on a CSV file

```
.venv/bin/python predict.py input.csv -o predictions.csv
```

{"Without an input file it continues from the history it learned from. Add `--periods 6` to look 6 " + spec["period"] + "s ahead." if forecast else "`example_input.csv` holds invented records that show the layout."}

Your file needs a header with these columns, in any order. Other columns are ignored.

{columns}

{result}

## 3. Use it in a notebook

```python
import pickle
import sys
import pandas as pd

folder = "path/to/this/folder"
sys.path.insert(0, folder)          # the model needs the dataflow_model folder next to it
with open(f"{{folder}}/model.pkl", "rb") as file:
    model = pickle.load(file)       # only for files you trust

# Read everything as text, so codes such as 007 stay as they are.
table = pd.read_csv("input.csv", dtype=str, keep_default_na=False)
{lines}
```

## 4. Use it behind an API

Install FastAPI and Uvicorn next to the packages above, save this as `api.py` in this folder, and run
`.venv/bin/python -m uvicorn api:app`. Add your own sign-in before opening it to others.

```python
import pickle
from pathlib import Path

import pandas as pd
from fastapi import FastAPI

app = FastAPI()
model = pickle.loads((Path(__file__).parent / "model.pkl").read_bytes())


@app.post("/predict")
def predict(records: list[dict]) -> list[dict]:
    {"return model.predict(pd.DataFrame(records)).to_dict('records')" if forecast else "return model.predict_table(pd.DataFrame(records)).to_dict('records')"}
```
{portable}
## What is in this folder

- `model.pkl`: the model. `dataflow_model/` is the code it needs.
- `predict.py`: uses `model.pkl` on a CSV file.{" `score.py` does the same with `model.onnx`." if has_onnx else ""}
- `REASONS.md`: results, reasons, weak spots and limits.
- `feature_spec.json`: how each column is read.
- `example_input.csv`, `expected_output.csv`: invented records and the answers they must give.
- `manifest.json`: a SHA-256 checksum for every other file.
"""


def third_party(names: list[str], versions: dict[str, str]) -> str:
    rows = "\n".join(f"| {n} | {versions[n]} | {LICENSES[n][0]} | {LICENSES[n][1]} |" for n in sorted(names))
    return f"""# Third-party packages

This download contains no third-party code. The requirements files install these packages from your package index:

| Package | Version | License | Source |
|---|---|---|---|
{rows}

Each package installs its own license text and may install further dependencies under their own licenses.
"""


