"""Behaviour examples A and B: upload to evidence to an independently usable model."""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import uuid
import zipfile
from collections.abc import Iterator

import pytest
from client import Luna, node
from generate import CANARY

SCORE_IMAGE = "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"


@pytest.fixture(scope="module")
def run(luna: Luna, invoices, contract) -> dict:
    finished = luna.wait(luna.start(invoices["id"], **contract))
    assert finished["status"] == "completed", [(n["node_id"], n["state"], n["reason"]) for n in finished["nodes"]]
    return finished


def test_rows_are_fully_accounted_for(run, expected, invoices):
    assert invoices["scan_verdict"] == "clean"
    inspected, resolved = node(run, "inspect")["receipt"]["rows"], node(run, "deduplicate")["receipt"]["rows"]
    assert (inspected["input"], inspected["rejected"], inspected["output"]) == (expected["source_rows"], expected["rejected"], expected["parsed_rows"])
    assert (resolved["merged"], resolved["quarantined"], resolved["output"]) == (expected["merged"], expected["quarantined"], expected["resolved_rows"])


def test_every_stage_has_a_receipt_with_evidence(run):
    for item in run["nodes"]:
        receipt = item["receipt"]
        assert item["state"] == "completed" and receipt["recipe_version"] and receipt["outputs"], item["node_id"]
        assert receipt["started_at"] <= receipt["finished_at"]
        for decision in receipt["decisions"]:
            assert decision["rule_id"] and decision["reason"]


def test_planner_is_local_and_explains_itself(run, luna):
    plan = run["plan"]
    assert plan["planner"].startswith("luna-rules/") and plan["fallback_reason"] is None and plan["steps"]
    rules = luna.get("/registry")["rules"]
    used = {d["rule_id"] for d in plan["decisions"]} | {d["rule_id"] for n in run["nodes"] for d in n["receipt"]["decisions"]}
    assert used <= set(rules), used - set(rules)


def test_model_excludes_post_outcome_fields_and_beats_baseline(run, luna):
    model = luna.get(f"/runs/{run['id']}/model")
    assert model["outcome"] == "qualified", model["outcome_reason"]
    assert not {"closed_date", "days_late", "event_id", "contact_email", "note"} & set(model["features_used"])
    assert {"closed_date", "days_late"} <= {d["subject"] for d in model["features_excluded"]}
    baseline = next(c for c in model["candidates"] if c["recipe"] == "baseline")
    chosen = next(c for c in model["candidates"] if c["status"] == "selected")
    assert chosen["mean"] - baseline["mean"] >= model["promotion_margin"]
    counted = ("train_rows", "holdout_rows", "unlabeled_rows", "unresolved_rows", "gap_rows", "unusable_rows")
    assert sum(model[k] for k in counted) == 2391, {k: model[k] for k in counted}
    assert luna.get(f"/runs/{run['id']}/parity")["passed"]


def test_insights_have_units_and_denominators(run, luna):
    charts = luna.get(f"/runs/{run['id']}/insights")["charts"]
    assert charts
    for chart in charts:
        assert chart["denominator"] > 0 and chart["denominator_label"] and "late_payment" not in chart["source_columns"]


def test_cleaned_csv_is_safe_to_open_in_a_spreadsheet(run, luna):
    artifact = next(a for a in luna.get(f"/runs/{run['id']}/artifacts") if a["kind"] == "cleaned_csv")
    rows = list(csv.DictReader(io.StringIO(luna.download(artifact["id"]).decode())))
    assert len(rows) == 2391
    values = [v for r in rows for v in r.values() if v]
    assert not [v for v in values if v[0] in "=@\t\r" or (v[0] in "+-" and not v[1:].replace(".", "").isdigit())]
    assert [v for v in values if v.startswith("'=HYPERLINK")]
    assert any(r["po_number"].startswith("0") for r in rows)


@pytest.fixture
def packages() -> Iterator[str]:
    """A volume for the installed packages: thousands of small files are slow in a folder shared with Windows."""
    name = f"dataflow-bundle-{uuid.uuid4().hex[:12]}"
    yield name
    subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True)


def test_bundle_scores_offline_in_a_clean_container(run, luna, data, tmp_path, packages):
    """Follow the README: install the pinned packages, then use model.pkl with networking disabled."""
    artifact = next(a for a in luna.get(f"/runs/{run['id']}/artifacts") if a["kind"] == "bundle")
    payload = luna.download(artifact["id"])
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        blob = b"".join(archive.read(n) for n in archive.namelist())
        archive.extractall(tmp_path / "bundle")
    assert (tmp_path / "bundle/model.pkl").is_file()
    assert CANARY.encode() not in blob and b"CUST-0" not in blob
    shutil.copy(data / "invoices_new.csv", tmp_path / "bundle/new.csv")
    mount = ["-v", f"{(tmp_path / 'bundle').as_posix()}:/bundle", "-v", f"{packages}:/packages", "-w", "/bundle"]
    subprocess.run(["docker", "run", "--rm", *mount, SCORE_IMAGE, "pip", "install", "-q", "--root-user-action=ignore", "--target", "/packages",
                    "-r", "requirements.txt"], check=True, capture_output=True, timeout=600)
    offline = ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", "-e", "PYTHONPATH=/packages", *mount, SCORE_IMAGE]
    check = subprocess.run([*offline, "python", "predict.py", "--check"], capture_output=True, text=True, timeout=90)
    assert check.returncode == 0, check.stdout + check.stderr
    score = subprocess.run([*offline, "python", "predict.py", "new.csv", "-o", "predictions.csv"], capture_output=True, text=True, timeout=90)
    assert score.returncode == 0, score.stdout + score.stderr
    predictions = list(csv.DictReader((tmp_path / "bundle/predictions.csv").open(encoding="utf-8")))
    assert len(predictions) == 12


def test_without_a_contract_the_same_file_gets_descriptive_results(luna, invoices, contract):
    finished = luna.wait(luna.start(invoices["id"], data_contract=contract["data_contract"]))
    assert finished["status"] == "completed"
    assert not {"train", "export"} & {n["node_id"] for n in finished["nodes"]}
    assert luna.get(f"/runs/{finished['id']}/insights")["charts"]
    assert luna.get(f"/runs/{finished['id']}/summary")["model_outcome"] == "not_requested"


def test_unknown_grain_stays_descriptive(luna, data):
    version = luna.upload(luna.project(), data / "field_notes.csv")
    finished = luna.wait(luna.start(version["id"]))
    assert finished["status"] == "completed", finished["nodes"]
    rows = node(finished, "deduplicate")["receipt"]["rows"]
    assert rows["merged"] == 0 and rows["output"] == 654  # identical rows may both be valid
    profile = luna.get(f"/runs/{finished['id']}/profile")
    assert profile["grain"] == "unknown" and profile["exact_duplicate_rows"] >= 14
    visit = next(c for c in profile["columns"] if c["name"] == "visit")
    assert visit["ambiguous_date_count"] > 0
    missing = {c["column"]: c for c in luna.get(f"/runs/{finished['id']}/missingness")["columns"]}
    assert missing["pressure"]["inapplicable"] > 0 and missing["legacy_ref"]["absent"] == 654
    assert [a for a in luna.get(f"/runs/{finished['id']}/artifacts") if a["downloadable"]]
    assert json.dumps(luna.get(f"/runs/{finished['id']}/insights")).count(CANARY) == 0


def test_next_period_is_compared_with_the_last_run(run, luna, data, contract):
    """Same settings, new export: the renamed column, row counts and control total are explained."""
    version = luna.upload(luna.project(), data / "invoices_next.csv")
    finished = luna.wait(luna.start(version["id"], data_contract=contract["data_contract"], baseline_run_id=run["id"]))
    assert finished["status"] == "completed" and finished["baseline_run_id"] == run["id"]
    view = luna.get(f"/runs/{finished['id']}/comparison")
    assert view["available"] and view["rows_balanced"]
    assert view["possible_renames"][0]["before"] == "po_number" and view["possible_renames"][0]["after"] == "purchase_order"
    assert view["totals"][0]["column"] == "amount" and view["totals"][0]["before"] != view["totals"][0]["after"]
    assert view["model"]["score_before"] > 0.6 and view["model"]["score_after"] is None  # this run asked for no model
    assert view["settings_changed"] == ["Prediction settings: removed"]
    assert luna.get(f"/runs/{run['id']}/comparison") is None
