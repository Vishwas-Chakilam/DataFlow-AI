"""Behaviour example C, control commands and the published graph driving execution."""

from __future__ import annotations

import json
import time
import uuid

import pytest
from client import ApiError, Luna, node
from conftest import sql
from generate import CANARY


@pytest.mark.parametrize("point", ["before_commit", "after_commit"])
def test_worker_death_publishes_exactly_one_result(luna, invoices, contract, point):
    sql(f"INSERT INTO dev_faults (point, node_kind) VALUES ('{point}', 'deduplicate')")
    run_id = luna.start(invoices["id"], data_contract=contract["data_contract"])
    finished = luna.wait(run_id)
    assert finished["status"] == "completed"
    assert sql("SELECT count(*) FROM dev_faults WHERE consumed_at IS NULL") == "0"
    attempts = [a["outcome"] for a in luna.get(f"/runs/{run_id}/attempts") if a["node_id"] == "deduplicate"]
    assert attempts == (["lost", "committed"] if point == "before_commit" else ["committed", "recovered"])
    assert sql(f"SELECT count(*) FROM manifests WHERE run_id = '{run_id}' AND node_id = 'deduplicate' AND status = 'committed'") == "1"
    names = [a["name"] for a in luna.get(f"/runs/{run_id}/artifacts") if a["node_id"] == "deduplicate"]
    assert len(names) == len(set(names))
    if point == "after_commit":
        audit = Luna("developer").get("/audit?limit=200")
        assert any(a["action"] == "node.recovered" and a["object_id"] == run_id for a in audit)


def read_stream(luna: Luna, run_id: str, last_id: int | None, stop_after: int | None = None) -> list[tuple[int, str]]:
    headers = {"Accept": "text/event-stream"} | ({"Last-Event-ID": str(last_id)} if last_id is not None else {})
    seen, current, kind = [], 0, ""
    with luna.raw("GET", f"/runs/{run_id}/events", headers=headers, timeout=120) as response:
        for line in response:
            text = line.decode().strip()
            if text.startswith("id: "):
                current = int(text[4:])
            elif text.startswith("event: "):
                kind = text[7:]
            elif text.startswith("data: "):
                seen.append((current, kind))
                if kind == "end" or (stop_after and len(seen) >= stop_after):
                    break
    return seen


def test_event_stream_resumes_without_gaps(luna, invoices):
    run_id = luna.start(invoices["id"])
    first = read_stream(luna, run_id, None, stop_after=6)
    rest = read_stream(luna, run_id, first[-1][0])
    ids = [i for i, kind in first + rest if kind == "run"]
    assert ids == list(range(1, len(ids) + 1)) and rest[-1][1] == "end"
    page = luna.get(f"/runs/{run_id}/events/page?after=0")
    assert page["last_seq"] == ids[-1]
    assert read_stream(luna, run_id, 99999, stop_after=1)[0][1] == "reset"


def test_edited_workflow_changes_what_runs(luna, invoices, contract):
    planned = luna.wait(luna.start(invoices["id"], data_contract=contract["data_contract"]))
    template = luna.post("/templates", {"name": "Edited plan", "from_run_id": planned["id"]})
    graph = template["draft_graph"]
    next(n for n in graph["nodes"] if n["kind"] == "explore")["params"]["max_charts"] = 2
    next(n for n in graph["nodes"] if n["kind"] == "publish")["params"]["include_cleaned_dataset"] = False
    saved = luna.call("PUT", f"/templates/{template['id']}/draft", {"graph": graph, "expected_revision": template["draft_revision"]})
    with pytest.raises(ApiError) as stale:
        luna.call("PUT", f"/templates/{template['id']}/draft", {"graph": graph, "expected_revision": template["draft_revision"]})
    assert stale.value.status == 409
    published = luna.post(f"/templates/{template['id']}/publish", {"expected_revision": saved["draft_revision"]})
    revision = published["revisions"][0]
    finished = luna.wait(luna.start(invoices["id"], data_contract=contract["data_contract"], plan_revision_id=revision["id"]))
    assert finished["status"] == "completed" and finished["mode"] == "template" and finished["plan"]["digest"] == revision["digest"]
    assert finished["plan"]["digest"] != planned["plan"]["digest"]
    before, after = (luna.get(f"/runs/{r['id']}/insights")["charts"] for r in (planned, finished))
    assert len(after) == 2 < len(before)
    kinds = {a["kind"] for a in luna.get(f"/runs/{finished['id']}/artifacts")}
    assert "cleaned_csv" not in kinds

    broken = {**graph, "edges": [e for e in graph["edges"] if e["target"] != "deduplicate"]}
    check = luna.post("/templates/validate", {"graph": broken})
    assert not check["valid"] and any(d["node_id"] == "deduplicate" and d["code"] == "MISSING_INPUT" for d in check["diagnostics"])
    draft = luna.call("PUT", f"/templates/{template['id']}/draft", {"graph": broken, "expected_revision": published["draft_revision"]})
    with pytest.raises(ApiError) as invalid:
        luna.post(f"/templates/{template['id']}/publish", {"expected_revision": draft["draft_revision"]})
    assert invalid.value.code == "graph_invalid"


def gappy(data, tmp_path):
    """The invoices file with 60% of a declared model field blanked, which exceeds policy."""
    import csv

    source = list(csv.DictReader((data / "invoices.csv").open(encoding="utf-8")))
    rows = [r for r in source if r["late_payment"] is not None]
    for i, row in enumerate(rows):
        if i % 5 < 3:
            row["amount"] = ""
    path = tmp_path / "gappy.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, [c for c in rows[0] if c])
        writer.writeheader()
        writer.writerows([{k: v for k, v in r.items() if k} for r in rows])
    return path


@pytest.fixture(scope="module")
def gappy_version(luna, data, tmp_path_factory):
    folder = tmp_path_factory.mktemp("gappy")
    return luna.upload(luna.project(), gappy(data, folder))


def waiting(run):
    return run["status"] == "waiting_review"


def test_missingness_over_policy_holds_only_training(luna, gappy_version, contract):
    run_id = luna.start(gappy_version["id"], **contract)
    held = luna.wait(run_id, waiting)
    assert node(held, "missing")["state"] == "waiting" and node(held, "explore")["state"] == "completed"
    assert node(held, "train")["state"] == "queued" and held["reviews"][0]["status"] == "open"
    with pytest.raises(ApiError) as denied:
        luna.command(run_id, "approve", "missing")  # analysts cannot approve their own hold
    assert denied.value.status == 403
    reviewer, command_id = Luna("reviewer"), str(uuid.uuid4())
    first = reviewer.command(run_id, "approve", "missing", command_id)
    assert reviewer.command(run_id, "approve", "missing", command_id)["id"] == first["id"]
    finished = luna.wait(run_id)
    assert finished["reviews"][0]["status"] == "approved" and node(finished, "train")["state"] == "completed"
    assert finished["commands"][0]["status"] == "applied"


def test_stop_during_an_open_review(luna, gappy_version, contract):
    run_id = luna.start(gappy_version["id"], **contract)
    luna.wait(run_id, waiting)
    luna.command(run_id, "cancel")
    finished = luna.wait(run_id, timeout=40)
    assert finished["status"] == "cancelled" and finished["reviews"][0]["status"] == "cancelled"
    assert not [n for n in finished["nodes"] if n["state"] in ("queued", "active", "waiting")]


def test_pause_resume_and_stop_training(luna, invoices, contract):
    run_id = luna.start(invoices["id"], **contract)
    luna.command(run_id, "pause")
    paused = luna.wait(run_id, lambda r: r["status"] == "paused", timeout=60)
    with pytest.raises(ApiError) as stale:
        luna.command(run_id, "resume", revision=paused["revision"] - 1)
    assert stale.value.status == 409
    done = [n["node_id"] for n in paused["nodes"] if n["state"] == "completed"]
    time.sleep(2)
    assert done == [n["node_id"] for n in luna.get(f"/runs/{run_id}")["nodes"] if n["state"] == "completed"]
    luna.command(run_id, "resume")
    luna.wait(run_id, lambda r: any(n["node_id"] == "train" and n["state"] == "active" for n in r["nodes"]))
    started = time.time()
    luna.command(run_id, "cancel")
    finished = luna.wait(run_id, timeout=40)
    assert finished["status"] == "cancelled" and time.time() - started < 20
    assert node(finished, "train")["state"] == "cancelled" and node(finished, "publish")["state"] == "cancelled"


def test_repeated_start_requests_return_one_run(luna, invoices):
    key = str(uuid.uuid4())
    assert luna.start(invoices["id"], request_key=key) == (run_id := luna.start(invoices["id"], request_key=key))
    luna.wait(run_id)


def test_events_never_carry_cell_values(luna, invoices, contract):
    run_id = luna.start(invoices["id"], data_contract=contract["data_contract"])
    luna.wait(run_id)
    text = json.dumps(luna.get(f"/runs/{run_id}/events/page?after=0")) + json.dumps(luna.get(f"/runs/{run_id}"))
    assert CANARY not in text and "CUST-" not in text
