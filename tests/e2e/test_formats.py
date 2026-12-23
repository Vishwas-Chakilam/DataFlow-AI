"""Excel and Parquet uploads, from file to finished run."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import openpyxl
import polars as pl
import pytest
from client import ApiError, Luna, node

ROWS = [{"visit": f"{i:04d}", "site": ("north", "south", "east")[i % 3], "day": date(2024, 1, 1) + timedelta(days=i),
         "reading": Decimal(i * 137 % 1000) / 10} for i in range(240)]


@pytest.fixture(scope="module")
def analyst() -> Luna:
    return Luna(role="analyst")


def finished_run(client: Luna, version: dict) -> dict:
    assert version["status"] == "ready", version
    run = client.wait(client.start(version["id"]))
    assert run["status"] == "completed", [(n["node_id"], n["state"], n["reason"]) for n in run["nodes"]]
    rows = node(run, "inspect")["receipt"]["rows"]
    assert (rows["input"], rows["output"], rows["rejected"]) == (240, 240, 0)
    return client.get(f"/runs/{run['id']}/profile")


def test_a_workbook_and_a_parquet_file_give_the_same_profile(analyst, tmp_path):
    book = openpyxl.Workbook()
    book.active.title = "Cover"
    book.active["A1"] = "Invented readings"
    sheet = book.create_sheet("Readings")
    sheet.append(["Readings for 2024"])
    sheet.append(list(ROWS[0]))
    for row in ROWS:
        sheet.append(list(row.values()))
    book.save(tmp_path / "readings.xlsx")
    pl.DataFrame(ROWS).write_parquet(tmp_path / "readings.parquet")
    project = analyst.project("Formats")

    workbook = analyst.upload(project, tmp_path / "readings.xlsx")
    found = workbook["inspection"]
    assert (found["format"], found["sheet"], found["other_sheets"], found["header_row"]) == ("xlsx", "Readings", ["Cover"], 2)
    parquet = analyst.upload(project, tmp_path / "readings.parquet")
    assert parquet["inspection"]["format"] == "parquet" and parquet["inspection"]["sheet"] is None
    assert found["columns"] == parquet["inspection"]["columns"] == list(ROWS[0])

    profiles = [finished_run(analyst, version) for version in (workbook, parquet)]
    seen = [[(c["name"], c["logical_type"], c["minimum"], c["maximum"]) for c in p["columns"]] for p in profiles]
    assert seen[0] == seen[1] and profiles[0]["row_count"] == 240


def test_names_and_content_that_are_refused(analyst, tmp_path):
    project = analyst.project("Refused formats")
    for name in ("a.pdf", "a.docx", "a.png", "a.xlsm", "a.gz"):
        with pytest.raises(ApiError) as caught:
            analyst.post("/uploads", {"project_id": project, "filename": name, "bytes": 5})
        assert (caught.value.status, caught.value.code) == (415, "unsupported_format"), name
    path = tmp_path / "report.xlsx"
    path.write_bytes(b"%PDF-1.7 not a workbook")
    version = analyst.upload(project, path)
    assert (version["status"], version["error_code"]) == ("rejected", "unsupported_format")
