"""Export job: package each good model, then prove the finished package gives the same answers in a clean process.

Outputs parity.json always, and one zip per model that passes. The recommended model's zip feeds port "bundle".
A model that fails its check is left out and explained; the others are still offered.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import subprocess  # noqa: S404 - runs our own checker in a clean interpreter
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

import dataflow_model
from dataflow_model.answers import header, rows
from luna_domain import fields
from luna_domain.algorithms import ALGORITHMS, BASELINE
from luna_domain.contracts import Sensitivity
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import ExportParams
from luna_domain.jobs import JobContext
from luna_domain.receipts import ArtifactKind, Check, Decision, JobResult, OutputFile, StageStatus
from luna_domain.views import PackageCheck, ParityCase, ParityView

from . import documents
from .archive import read_zip, write_zip

MODEL_FILES = re.compile(rf"index\.json|({'|'.join((BASELINE, *ALGORITHMS))})/(model\.pkl|model\.onnx|feature_spec\.json|metadata\.json|reference\.json)")
SHIPPED = Path(dataflow_model.__file__).parent
SCRIPTS = Path(__file__).parent / "bundle_scripts"
RUNNER = Path(__file__).with_name("verify_runner.py")
MAX_CHECK_SECONDS = 180
PICKLE_NEEDS, ONNX_NEEDS = ("numpy", "pandas", "scikit-learn", "scipy"), ("numpy", "onnxruntime")
Files = dict[str, bytes]


class Failed(Exception):
    """One package did not pass. The message is safe to show."""


def run(ctx: JobContext) -> JobResult:
    if not ctx.policy.allow_model_export:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow model downloads.")
    tolerance = ExportParams.model_validate(ctx.params).tolerance
    ctx.progress(0.05, "reading_model")
    packed = read_zip(ctx.input("model"), MODEL_FILES)
    try:
        order = json.loads(packed["index.json"])["models"]
        models = {r: {n.split("/")[1]: body for n, body in packed.items() if n.startswith(f"{r}/")} for r in order}
        for files in models.values():
            files["parsed"] = {n: json.loads(files[f"{n}.json"]) for n in ("feature_spec", "metadata", "reference")}  # type: ignore[assignment]
    except (ValueError, KeyError):
        raise LunaError(ErrorCode.STRUCTURE_INVALID, "The model file does not have the expected contents.") from None
    if BASELINE in models and not ctx.policy.allow_baseline_export:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow baseline downloads.")

    ctx.out_dir.mkdir(parents=True, exist_ok=True)
    timeout = min(ctx.budget.max_seconds, MAX_CHECK_SECONDS)
    score_python = str(ctx.context.get("score_python") or sys.executable)
    results: list[PackageCheck] = []
    outputs: list[OutputFile] = []
    decisions: list[Decision] = []
    with tempfile.TemporaryDirectory(dir=ctx.out_dir, prefix="work-") as work_dir:
        versions = {"pickle": _versions(sys.executable, PICKLE_NEEDS, Path(work_dir), timeout), "onnx": _versions(score_python, ONNX_NEEDS, Path(work_dir), timeout)}
        for i, recipe in enumerate(order):
            ctx.progress(0.1 + 0.85 * i / len(order), f"checking_{recipe}")
            model = models[recipe]["parsed"]["metadata"]["model"]
            work = Path(work_dir) / recipe
            work.mkdir()
            result, files = _package(models[recipe], versions, score_python, tolerance, work, timeout)
            if not result.passed and result.pickle_cases and models[recipe].pop("model.onnx", None):  # the portable copy is an extra
                dropped, model["has_onnx"] = result.reason, False
                (work / "again").mkdir()
                result, files = _package(models[recipe], versions, score_python, tolerance, work / "again", timeout)
                decisions.append(Decision(rule_id="EXPORT-001", subject=model["technical_name"], outcome="no portable copy", reason=dropped or ""))
            results.append(result)
            decisions.append(Decision(
                rule_id="PARITY-001", subject=model["technical_name"], outcome="download created" if result.passed else "no download", reason=result.reason or "",
                facts={"answers_checked": sum(c.rows for c in result.pickle_cases), "largest_difference": max((c.max_abs_difference for c in result.pickle_cases), default=None), "tolerance": tolerance}))
            if result.passed:
                (ctx.out_dir / result.file_name).write_bytes(write_zip(files))
                outputs.append(OutputFile(
                    name=result.file_name, kind=ArtifactKind.BUNDLE, media_type="application/zip", port=None if any(o.port for o in outputs) or model["holds_records"] else "bundle",
                    sensitivity=Sensitivity.RESTRICTED if model["holds_records"] else Sensitivity.INTERNAL))

    passed = [r for r in results if r.passed]
    first = passed[0] if passed else results[0]
    parity = ParityView(passed=bool(passed), tolerance=tolerance, runtime=versions["pickle"] | versions["onnx"], cases=first.pickle_cases, models=results)
    (ctx.out_dir / "parity.json").write_text(parity.model_dump_json(indent=2), encoding="utf-8")
    if not passed:
        raise LunaError(ErrorCode.PARITY_FAILED, "No finished model gave the same answers in a separate process, so no download was created.",
                        details={"failed_models": [r.recipe for r in results], "tolerance": tolerance})
    failed = [r for r in results if not r.passed]
    ctx.progress(1.0, "done")
    checked = sum(c.rows for r in passed for c in (*r.pickle_cases, *r.onnx_cases))
    return JobResult(
        status=StageStatus.WARN if failed else StageStatus.PASS,
        outputs=[*outputs, OutputFile(name="parity.json", kind=ArtifactKind.PARITY, media_type="application/json", sensitivity=Sensitivity.AGGREGATE)],
        checks=[
            *(Check(rule_id="PARITY-001", label=f"{r.name}: same answers in a separate process", passed=r.passed, detail=r.reason or "") for r in results),
            Check(rule_id="EXPORT-003", label="Every file has a recorded checksum", passed=True, detail=f"{len(passed)} downloads"),
        ],
        warnings=[f"{r.name}: {r.reason}" for r in failed], decisions=decisions,
        metrics={"models": len(passed), "parity_rows": checked, "largest_difference": max(c.max_abs_difference for r in passed for c in r.pickle_cases),
                 "bundle_bytes": sum((ctx.out_dir / r.file_name).stat().st_size for r in passed)},
    )


def _package(files: dict[str, Any], versions: dict[str, dict[str, str]], score_python: str, tolerance: float, work: Path, timeout: float) -> tuple[PackageCheck, Files]:
    spec, card, cases = files["parsed"]["feature_spec"], files["parsed"]["metadata"], files["parsed"]["reference"]["cases"]
    model = card["model"]
    result = PackageCheck(recipe=model["recipe"], name=model["name"], file_name=model["file_name"], passed=False)
    try:
        body = build_bundle(files, spec, card, cases[0], versions, tolerance)
        folder = work / "bundle"
        for name, content in body.items():  # names are fixed by build_bundle
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (work / "cases.json").write_text(json.dumps([{"name": c["name"], "columns": c["columns"]} for c in cases]), encoding="utf-8")
        result.pickle_cases = _check("pickle", sys.executable, spec, cases, folder, work, tolerance, timeout)
        if "model.onnx" in files:
            result.onnx_cases = _check("onnx", score_python, spec, cases, folder, work, tolerance, timeout)
    except Failed as problem:
        result.reason = str(problem)
        return result, {}
    result.passed = True
    result.reason = f"A separate process opened the finished download and reproduced {sum(c.rows for c in result.pickle_cases)} reference answers within {tolerance:g}."
    return result, body


def build_bundle(files: dict[str, Any], spec: dict[str, Any], card: dict[str, Any], example: dict[str, Any], versions: dict[str, dict[str, str]], tolerance: float) -> Files:
    model, has_onnx = card["model"], "model.onnx" in files
    output = spec.get("output") or {}
    spec["tolerance"] = tolerance * (output.get("scale") or spec.get("scale") or 1.0)  # numeric answers: in their own unit
    checked = [f"Checked in a separate process with Python {versions['pickle']['python']} and the versions in requirements.txt."]
    names = [c["name"] for c in spec["columns"]]
    count = len(example["columns"][names[0]])
    given = [["" if example["columns"][n][i] is None else example["columns"][n][i] for n in names] for i in range(count)]
    text = {
        "README.md": documents.readme(card, spec, has_onnx, model["holds_records"]),
        "REASONS.md": documents.reasons(card, spec, tolerance, checked),
        "feature_spec.json": json.dumps(spec, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        "requirements.txt": documents.requirements(versions["pickle"]),
        "LICENSES/THIRD_PARTY.md": documents.third_party([*PICKLE_NEEDS, *(["onnxruntime"] if has_onnx else [])], versions["onnx"] | versions["pickle"]),
        "example_input.csv": _csv([names, *given]), "expected_output.csv": _csv(_expected(spec, example)),
        "predict.py": (SCRIPTS / "predict.py").read_text(encoding="utf-8"),
        **{f"dataflow_model/{p.name}": p.read_text(encoding="utf-8") for p in sorted(SHIPPED.glob("*.py"))},
        "dataflow_model/fields.py": Path(fields.__file__).read_text(encoding="utf-8"),  # the full rules, not the in-app shortcut
    }
    if has_onnx:
        text |= {"score.py": (SCRIPTS / "score.py").read_text(encoding="utf-8"), "requirements-onnx.txt": documents.requirements(versions["onnx"])}
    body = {name: content.encode() for name, content in text.items()} | {n: files[n] for n in ("model.pkl", "model.onnx") if n in files}
    manifest = {
        "created_with": "DataFlowAI", "bundle_version": "bundle/2", "title": spec["title"], "recipe": model["recipe"], "method": model["technical_name"],
        "evaluation": card["run"]["outcome"], "opset": int(card["run"]["environment"]["opset"]), "holds_records": model["holds_records"],
        "runtime": versions, "field_rules": spec["field_rules"], "feature_rules": spec["spec_version"],
        "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for name, content in sorted(body.items())},
    }
    return body | {"manifest.json": (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()}


def _expected(spec: dict[str, Any], example: dict[str, Any]) -> list[list[Any]]:
    if spec["task"] == "forecast":
        return [["period_start", "forecast"], *([day, f"{v:.9g}"] for day, v in zip(example["labels"], example["numbers"], strict=True))]
    named = {"number": np.array(example["numbers"], dtype=np.float64)} | ({"label": np.array(example["labels"], dtype=object)} if example["labels"] else {})
    lines = rows(named, [""] * len(example["numbers"]))
    return [header(spec["output"])[:-1], *(line[:-1] for line in lines)]


def _csv(lines: list[list[Any]]) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(lines)
    return buffer.getvalue()


def _python(python: str, args: list[str], work: Path, timeout: float) -> subprocess.CompletedProcess:
    """Run the checker isolated from this environment. Its error output is never repeated: it could quote data."""
    env = {"HOME": str(work), "TMPDIR": str(work), "TEMP": str(work), "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
    if "SYSTEMROOT" in os.environ:  # Windows cannot start Python without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return subprocess.run([python, "-I", "-B", str(RUNNER), *args], cwd=work, env=env, timeout=timeout,  # noqa: S603
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)


def _versions(python: str, names: tuple[str, ...], work: Path, timeout: float) -> dict[str, str]:
    try:
        done = _python(python, ["--versions", *names], work, timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise LunaError(ErrorCode.EXPORT_UNAVAILABLE, "The separate checking process could not be started.") from None
    if done.returncode:
        raise LunaError(ErrorCode.EXPORT_UNAVAILABLE, "The separate checking process is missing a required package.")
    return json.loads(done.stdout)


def _check(kind: str, python: str, spec: dict[str, Any], cases: list[dict[str, Any]], folder: Path, work: Path, tolerance: float, timeout: float) -> list[ParityCase]:
    what = "Python file" if kind == "pickle" else "portable file"
    try:
        done = _python(python, [kind, str(folder), str(work / "cases.json"), str(work / f"{kind}.json")], work, timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise Failed(f"Checking the {what} took too long.") from None
    if done.returncode:
        raise Failed(f"The {what} could not be used in a separate process.")
    actual = json.loads((work / f"{kind}.json").read_text(encoding="utf-8"))
    found = _compare(spec, cases, actual["cases"], tolerance)
    if not all(c.passed for c in found) or not actual["check_passed"]:
        raise Failed(f"The {what} did not give the same answers as the trained model.")
    return found


def _compare(spec: dict[str, Any], cases: list[dict[str, Any]], actual: dict[str, Any], tolerance: float) -> list[ParityCase]:
    """Numeric answers are compared in training standard deviations: float32 cannot hold 0.0001 of a large amount."""
    limit, found = spec["tolerance"], []
    for case in cases:
        want, have = np.array(case["numbers"], dtype=np.float64), np.array(actual[case["name"]]["numbers"], dtype=np.float64)
        difference = float(np.max(np.abs(want - have))) / (limit / tolerance) if have.shape == want.shape else float("inf")
        equal = actual[case["name"]]["labels"] == case["labels"]
        found.append(ParityCase(name=case["name"], rows=len(want), max_abs_difference=difference if np.isfinite(difference) else 1e308,
                                decisions_equal=equal, passed=equal and difference <= tolerance))
    return found
