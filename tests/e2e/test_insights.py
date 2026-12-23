"""Findings, the explorer, corrected meanings and dashboards, through the public API."""

from __future__ import annotations

import csv
import io
import time

import pytest
from client import ApiError, Luna

MONTHS = [(2025, m) for m in range(1, 9)]


def sales(months=MONTHS, extra: float = 0) -> str:
    out = io.StringIO()
    write = csv.writer(out)
    write.writerow(["order_id", "order_date", "region", "amount_usd", "price_level", "buyer_email"])
    i = 0
    for year, month in months:
        for day in range(1, 29):
            for region in ("North", "North", "South", "East"):
                i += 1
                write.writerow([f"O{i:05d}", f"{year}-{month:02d}-{day:02d}", region, 100 + (50 if region == "North" else 0) + i % 7 + extra, i % 5 + 1, f"p{i}@example.com"])
        write.writerow([f"R{month:05d}", f"{year}-{month:02d}-28", "Remote", 999, 1, f"r{month}@example.com"])  # eight records in all
    return out.getvalue()


def answered(luna: Luna, asked: dict, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while asked["status"] in ("queued", "running") and time.time() < deadline:
        time.sleep(0.4)
        asked = luna.get(f"/explorations/{asked['id']}")
    return asked


COUNT = [{"operation": "count"}]
TOTAL = [{"operation": "sum", "column": "amount_usd"}]
BY_REGION = {"measures": COUNT, "group_by": [{"column": "region"}]}


def ask(luna: Luna, run: str, **question) -> dict:
    return answered(luna, luna.post(f"/runs/{run}/explorations", {"question": question}))


def settled(luna: Luna, board: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = luna.get(f"/dashboards/{board}")
        if all(t["status"] != "updating" for t in view["tiles"]):
            return view
        time.sleep(0.4)
    raise AssertionError("the dashboard kept updating")


@pytest.fixture(scope="module")
def world(luna, tmp_path_factory) -> dict:
    folder = tmp_path_factory.mktemp("sales")
    (folder / "sales.csv").write_text(sales(), encoding="utf-8")
    project = luna.project("Insights")
    version = luna.upload(project, folder / "sales.csv")
    run = luna.wait(luna.start(version["id"]))
    assert run["status"] == "completed", [(n["node_id"], n["reason"]) for n in run["nodes"]]
    return {"project": project, "version": version["id"], "run": run["id"], "folder": folder}


def test_findings_say_what_the_data_is_about(luna, world):
    view = luna.get(f"/runs/{world['run']}/insights")
    about = view["about"]
    assert about["row_meaning"] == "one order" and about["row_guessed"] and about["row_count"] == 904
    assert (about["time_start"], about["time_end"]) == ("2025-01-01", "2025-08-28")
    assert view["charts"] and all(c["title"] and c["method"] for c in view["charts"])


def test_an_answer_matches_the_file(luna, world):
    done = ask(luna, world["run"], measures=TOTAL, group_by=[{"column": "region"}], filters=[{"column": "region", "compare": "is_one_of", "values": ["North", "South"]}])
    assert done["status"] == "done", done["error_message"]
    expected: dict[str, float] = {}
    for row in csv.DictReader(io.StringIO(sales())):
        if row["region"] in ("North", "South"):
            expected[row["region"]] = expected.get(row["region"], 0) + float(row["amount_usd"])
    assert {r["x"]: r["y"] for r in done["chart"]["rows"]} == expected
    again = luna.post(f"/runs/{world['run']}/explorations", {"question": done["question"]})
    assert (again["id"], again["status"]) == (done["id"], "done")


def test_small_groups_and_private_columns_stay_hidden(luna, world):
    split = ask(luna, world["run"], **BY_REGION)["chart"]
    assert "Remote" not in str(split) and any(r["note"] == "rest" for r in split["rows"])
    for question, words in (
        (BY_REGION | {"filters": [{"column": "region", "compare": "is", "values": ["Remote"]}]}, "ewer than 10 records"),
        ({"measures": COUNT, "group_by": [{"column": "buyer_email"}]}, "private"), (BY_REGION | {"measures": [{"operation": "sum", "column": "salary"}]}, "not in this data"),
    ):
        refused = ask(luna, world["run"], **question)
        assert refused["status"] == "failed" and words in refused["error_message"] and refused["chart"] is None


def test_who_may_ask_and_edit(luna, world):
    viewer, outsider = Luna("viewer"), Luna("analyst", "Second")
    question = {"question": BY_REGION}
    done = ask(luna, world["run"], **BY_REGION)
    board = luna.post("/dashboards", {"project_id": world["project"], "name": "Access"})
    assert viewer.get(f"/explorations/{done['id']}")["status"] == "done" and viewer.get(f"/dashboards/{board['id']}")["name"] == "Access"
    edits = [("POST", f"/runs/{world['run']}/explorations", question), ("PUT", f"/runs/{world['run']}/meanings", {"row_meaning": "x"}),
             ("POST", f"/dashboards/{board['id']}/tiles", {"run_id": world["run"], **question}), ("POST", f"/dashboards/{board['id']}/refresh", {}),
             ("PUT", f"/dashboards/{board['id']}", {"name": "x", "tiles": [], "expected_revision": 1}), ("DELETE", f"/dashboards/{board['id']}", None)]
    reads = [("GET", f"/explorations/{done['id']}", None), ("GET", f"/dashboards/{board['id']}", None)]
    for who, calls, code in ((viewer, edits + [("POST", "/dashboards", {"project_id": world["project"], "name": "x"})], "forbidden"), (outsider, edits + reads, "not_found")):
        for method, path, body in calls:
            with pytest.raises(ApiError) as caught:
                who.call(method, path, body)
            assert caught.value.code == code, (method, path)
    assert outsider.get("/dashboards") == []
    luna.call("DELETE", f"/dashboards/{board['id']}")


def test_a_correction_and_a_dashboard_carry_over_to_new_data(luna, world):
    run, project = world["run"], world["project"]
    board = luna.post("/dashboards", {"project_id": project, "name": "Sales"})["id"]
    total, trend = BY_REGION | {"measures": TOTAL}, {"measures": COUNT, "group_by": [{"column": "order_date", "period": "month"}]}
    for question in (total, trend):
        view = luna.post(f"/dashboards/{board}/tiles", {"run_id": run, "question": question})
    with pytest.raises(ApiError, match="already on that dashboard"):
        luna.post(f"/dashboards/{board}/tiles", {"run_id": run, "question": total})
    tiles = [{"id": t["id"], "width": "full", "heading": None} for t in reversed(view["tiles"])]
    edited = luna.call("PUT", f"/dashboards/{board}", {"name": "Sales overview", "tiles": tiles, "expected_revision": view["revision"]})
    assert [t["id"] for t in edited["tiles"]] == [t["id"] for t in tiles] and edited["name"] == "Sales overview"
    with pytest.raises(ApiError) as caught:
        luna.call("PUT", f"/dashboards/{board}", {"name": "Late", "tiles": [], "expected_revision": view["revision"]})
    assert caught.value.code == "conflict"

    # what a person says replaces the guess, here and on the dashboard
    done = answered(luna, luna.call("PUT", f"/runs/{run}/meanings", {"row_meaning": "one web order", "columns": {"amount_usd": {"label": "Net sales"}, "price_level": {"use": "group"}}}))
    assert done["status"] == "done", done["error_message"]
    about = luna.get(f"/runs/{run}/insights")["about"]
    assert about["row_meaning"] == "one web order" and not about["row_guessed"]
    assert next(m for m in about["meanings"] if m["column"] == "price_level")["use"] == "group"
    first = next(t for t in settled(luna, board)["tiles"] if t["question"]["group_by"][0]["column"] == "region")
    assert "net sales" in first["chart"]["title"] and first["dataset_version"] == 1 and first["received_at"]

    # a new version of the same file: the correction is reused, the tile moves on, the change is told
    (world["folder"] / "sales.csv").write_text(sales([*MONTHS, (2025, 9)], extra=20), encoding="utf-8")
    second = luna.upload(project, world["folder"] / "sales.csv")
    later = luna.wait(luna.start(second["id"]))
    view = luna.get(f"/runs/{later['id']}/insights")
    assert view["about"]["row_meaning"] == "one web order"
    change = next(c for c in view["charts"] if c["topic"] == "change")
    assert "net sales is" in change["title"] and "than in the previous run" in change["title"]
    tile = next(t for t in settled(luna, board)["tiles"] if t["question"]["group_by"][0]["column"] == "region")
    assert (tile["run_id"], tile["dataset_version"], tile["status"]) == (later["id"], 2, "ready")
    assert sum(r["n"] for r in tile["chart"]["rows"]) == view["about"]["row_count"]

    # deleting the newer data brings back the earlier figures; deleting all of it leaves nothing behind
    for version, left in ((second["id"], 2), (world["version"], 0)):
        luna.call("DELETE", f"/dataset-versions/{version}")
        deadline = time.time() + 60
        while luna.get(f"/dataset-versions/{version}/deletion")["status"] != "completed" and time.time() < deadline:
            time.sleep(0.4)
        tiles = settled(luna, board)["tiles"]
        assert len(tiles) == left and all(t["run_id"] == run and t["chart"] for t in tiles)
    with pytest.raises(ApiError):
        luna.get(f"/explorations/{done['id']}")
    with pytest.raises(ApiError, match="deleted"):
        luna.post(f"/runs/{run}/explorations", {"question": trend})
