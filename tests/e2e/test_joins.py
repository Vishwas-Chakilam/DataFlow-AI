"""Combining uploaded files: suggestion, preview, creation, rebuild and deletion on the running system."""

from __future__ import annotations

import time

import pytest
from client import ApiError, Luna, node

PRODUCTS = "product_id,category,weight\n" + "".join(f"p{i:04d}x,{'' if i % 50 == 0 else f'kind {i % 8}'},{100 + i}\n" for i in range(300))
NAMES = "category,english\n" + "".join(f"kind {i},Kind number {i}\n" for i in range(8))


def settled(client: Luna, job: dict) -> dict:
    deadline = time.monotonic() + 90
    while job["status"] == "queued":
        assert time.monotonic() < deadline, "the job did not finish"
        time.sleep(0.5)
        job = client.get(f"/joins/{job['id']}")
    assert job["status"] == "done", job["error_message"]
    return job


def refused(call, status: int) -> dict:
    with pytest.raises(ApiError) as caught:
        call()
    assert caught.value.status == status, caught.value
    return caught.value.body


def test_files_are_combined_rebuilt_and_deleted_together(tmp_path):
    luna, viewer = Luna(role="analyst"), Luna(role="viewer")
    project = luna.project("Combining")
    for name, content in (("products.csv", PRODUCTS), ("names.csv", NAMES)):
        (tmp_path / name).write_text(content, encoding="utf-8")
    products, names = (luna.upload(project, tmp_path / n) for n in ("products.csv", "names.csv"))

    refused(lambda: viewer.post(f"/projects/{project}/joins/suggestions"), 403)
    job = settled(luna, luna.post(f"/projects/{project}/joins/suggestions"))
    assert luna.post(f"/projects/{project}/joins/suggestions")["id"] == job["id"], "the same files are not checked twice"
    [found] = job["suggestions"]["suggestions"]
    assert (found["left"], found["right"], found["keys"]) == (products["id"], names["id"], [{"left": "category", "right": "category"}])

    recipe = {"base": found["left"], "steps": [{"dataset_version_id": found["right"], "keys": found["keys"]}]}
    preview = settled(luna, luna.post(f"/projects/{project}/joins/preview", {"recipe": recipe}))
    assert (preview["preview"]["rows"], preview["preview"]["steps"][0]["unmatched"], preview["preview"]["steps"][0]["blank"]) == (300, 6, 6)
    refused(lambda: luna.post("/joins", {"preview_id": preview["id"], "name": "names.csv"}), 422)
    asked = luna.post("/joins", {"preview_id": preview["id"], "name": "Products in English"})
    assert luna.post("/joins", {"preview_id": preview["id"], "name": "Products in English"})["id"] == asked["id"]
    combined = luna.wait_dataset(settled(luna, asked)["output_version_id"])
    assert combined["status"] == "ready" and combined["inspection"]["columns"] == ["product_id", "category", "weight", "english"]
    run = luna.wait(luna.start(combined["id"]))
    assert run["status"] == "completed" and node(run, "inspect")["receipt"]["rows"]["output"] == 300

    [made] = viewer.get(f"/projects/{project}/joins")["combined"]
    assert [(s["name"], s["number"], s["newer_number"]) for s in made["sources"]] == [("products.csv", 1, None), ("names.csv", 1, None)]
    refused(lambda: luna.post(f"/dataset-versions/{combined['id']}/rebuild-preview"), 409)

    (tmp_path / "names.csv").write_text(NAMES.replace("Kind number", "Sort"), encoding="utf-8")
    luna.upload(project, tmp_path / "names.csv")
    again = settled(luna, luna.post(f"/dataset-versions/{combined['id']}/rebuild-preview"))
    second = luna.wait_dataset(settled(luna, luna.post("/joins", {"preview_id": again["id"]}))["output_version_id"])
    assert (second["dataset_id"], second["number"], second["status"]) == (combined["dataset_id"], 2, "ready")

    # Both versions of the combined file came from the products, so both go with it, after a warning.
    listed = {d["dataset_version_id"] for d in luna.get(f"/dataset-versions/{products['id']}/combined")}
    assert listed == {combined["id"], second["id"]}
    assert "2 combined files" in refused(lambda: luna.call("DELETE", f"/dataset-versions/{products['id']}"), 409)["message"]
    assert luna.get(f"/dataset-versions/{products['id']}")["status"] == "ready"
    luna.call("DELETE", f"/dataset-versions/{products['id']}?with_combined=true")
    deadline = time.monotonic() + 60
    for version in (products["id"], *listed):
        while (deletion := luna.get(f"/dataset-versions/{version}/deletion"))["status"] != "completed":
            assert time.monotonic() < deadline
            time.sleep(0.5)
        assert deletion["receipt"]["remaining_objects"] == 0
    assert luna.get(f"/projects/{project}/joins") == {"combined": [], "building": []}
    refused(lambda: luna.get(f"/joins/{preview['id']}"), 404)


def test_repeats_need_a_yes_and_another_organization_sees_nothing(tmp_path):
    luna, outsider = Luna(role="analyst"), Luna(role="analyst", org="Second")
    project = luna.project("Repeats")
    (tmp_path / "a.csv").write_text("code,n\n" + "".join(f"c{i % 5}q,{i}\n" for i in range(20)), encoding="utf-8")
    (tmp_path / "b.csv").write_text("code,m\n" + "".join(f"c{i % 5}q,{i}\n" for i in range(10)), encoding="utf-8")
    a, b = (luna.upload(project, tmp_path / n) for n in ("a.csv", "b.csv"))
    recipe = {"base": a["id"], "steps": [{"dataset_version_id": b["id"], "keys": [{"left": "code", "right": "code"}]}]}
    refused(lambda: outsider.post(f"/projects/{project}/joins/preview", {"recipe": recipe}), 404)
    preview = settled(luna, luna.post(f"/projects/{project}/joins/preview", {"recipe": recipe}))
    assert (preview["preview"]["rows"], preview["preview"]["steps"][0]["repeats"]) == (40, "both")
    refused(lambda: outsider.get(f"/joins/{preview['id']}"), 404)
    refused(lambda: outsider.post("/joins", {"preview_id": preview["id"], "name": "x"}), 404)
    refused(lambda: luna.post("/joins", {"preview_id": preview["id"], "name": "Both"}), 422)
    done = settled(luna, luna.post("/joins", {"preview_id": preview["id"], "name": "Both", "accept_repeats": True}))
    assert luna.wait_dataset(done["output_version_id"])["inspection"]["row_estimate"] == 40
