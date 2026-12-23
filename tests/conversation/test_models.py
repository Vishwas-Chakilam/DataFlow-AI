"""The model studio on a real database: suggestions, the card, the run that starts, and an automatic run that repeats it."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from luna_domain.assistant import reference
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.db import tx

from .test_abilities import assert_no_values, context, use
from .world import World, message, rows

pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module")
async def found(world: World):
    """Intake queued the job; run it the way the worker does."""
    from temporalio.testing import ActivityEnvironment

    from luna_activities.models import find_model_ideas
    from luna_workflows.messages import DatasetRef

    version = world.data["orders.csv"]
    assert rows("SELECT 1 FROM outbox WHERE topic = 'suggest_models' AND key = %s", f"{version}:1")
    assert await ActivityEnvironment().run(find_model_ideas, DatasetRef(world.tenants["acme"], version)) == "done"
    return version


async def test_the_page_and_the_chat_see_the_same_goals_and_the_model_sees_no_value(world, found):
    person = world.person()
    page = world.browser(person).get(f"/api/v1/dataset-versions/{found}/model-ideas").json()
    assert page["status"] == "done"
    ctx = context(world, person)
    told = await use(ctx, "suggest_models", data=reference("data", found))
    assert [g["goal"] for g in told["goals"]] == [i["id"] for i in page["ideas"]["ideas"]]
    assert any(g["predicts"] == "status" and g["ready"] != "not_ready" for g in told["goals"])
    assert_no_values(told)
    assert message(ctx.message_id)["sources"][0]["id"] == found


async def test_a_confirmed_card_trains_the_chosen_models_once(world, found):
    person = world.person()
    ctx = context(world, person)
    goal = next(g for g in (await use(ctx, "suggest_models", data=reference("data", found)))["goals"] if g["predicts"] == "status" and g["kind"] == "binary")
    said = await use(ctx, "propose_training", data=reference("data", found), goal=goal["goal"], models=["linear", "forest"], look_for=goal["answers"][1], worse_mistake="missed", leave_out=["industry"])
    assert_no_values(said)
    proposal = rows("SELECT * FROM proposals WHERE message_id = %s", ctx.message_id)[0]
    card = {line["label"]: line["value"] for line in proposal["card"]["lines"]}
    assert card["Looks for"] in ("overdueish", "paidish")  # the person sees the real word
    assert card["Left out on request"] == "industry"
    before = rows("SELECT count(*) AS n FROM runs WHERE mode = 'models'")[0]["n"]

    browser = world.browser(person)
    answer = browser.post(f"/api/v1/proposals/{proposal['id']}/confirm", json={"digest": proposal["digest"]})
    assert answer.status_code == 200, answer.text
    assert browser.post(f"/api/v1/proposals/{proposal['id']}/confirm", json={"digest": proposal["digest"]}).status_code == 409
    runs = rows("SELECT * FROM runs WHERE mode = 'models' ORDER BY created_at DESC")
    assert len(runs) == before + 1
    run = runs[0]
    contract = run["prediction_contract"]
    assert contract["positive_label"] == card["Looks for"]
    assert contract["cost_false_negative"] == 3
    assert "industry" not in contract["feature_columns"]
    plan = rows("SELECT * FROM plan_revisions WHERE id = %s", run["plan_revision_id"])[0]
    assert plan["source"] == "models"
    assert next(n for n in plan["graph"]["nodes"] if n["kind"] == "train")["params"]["candidates"] == ["linear", "forest"]
    listed = browser.get("/api/v1/runs", params={"mode": "models"}).json()
    assert listed[0]["title"] == card["Goal"]
    assert browser.get(f"/api/v1/runs/{run['id']}").json()["plan"]["source"] == "models"
    assert browser.get(f"/api/v1/runs/{run['id']}/model").json() is None  # not trained yet

    from luna_platform.triggers import _setup

    with tx() as conn:
        setup = _setup(conn, {"plan_revision_id": None, "setup_run_id": run["id"], "tenant_id": run["tenant_id"]})
    assert next(n for n in setup.built.nodes if n.kind == "train").params["candidates"] == ["linear", "forest"]
    with tx() as conn:
        conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = %s", (run["id"],))  # leaves room for other tests


async def test_the_page_starts_training_and_a_viewer_cannot(world, found):
    goals = world.browser(world.person()).get(f"/api/v1/dataset-versions/{found}/model-ideas").json()["ideas"]["ideas"]
    goal = next(g for g in goals if g["readiness"] != "not_ready")
    body = {"dataset_version_id": found, "idea_id": goal["id"], "algorithms": goal["algorithms"][:1], "request_key": str(uuid4())}
    assert world.browser(world.person("viewer")).post("/api/v1/model-runs", json=body).status_code == 403
    browser = world.browser(world.person())
    first, again = browser.post("/api/v1/model-runs", json=body), browser.post("/api/v1/model-runs", json=body)
    assert first.status_code == 202, first.text
    assert first.json()["id"] == again.json()["id"]
    assert browser.post("/api/v1/model-runs", json=body | {"idea_id": "unknown", "request_key": None}).status_code == 404
    with tx() as conn:
        conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = %s", (first.json()["id"],))


async def test_a_viewer_can_ask_but_not_start_and_other_organizations_see_nothing(world, found):
    told = await use(context(world, world.person("viewer")), "suggest_models", data=reference("data", found))
    assert told["goals"]
    with pytest.raises(LunaError) as refused:
        await use(context(world, world.person("admin", "other"), tenant="other"), "suggest_models", data=reference("data", found))
    assert refused.value.code is ErrorCode.NOT_FOUND
    assert world.browser(world.person("admin", "other")).get(f"/api/v1/dataset-versions/{found}/model-ideas").status_code == 404


async def test_a_failed_check_is_told_and_can_be_repeated(world):
    from temporalio.testing import ActivityEnvironment

    from luna_activities.models import fail_model_ideas
    from luna_workflows.messages import DatasetRef

    version, person = world.data["elsewhere.csv"], world.person("admin", "other")
    await ActivityEnvironment().run(fail_model_ideas, DatasetRef(world.tenants["other"], version), str(ErrorCode.JOB_TIMEOUT))
    browser, path = world.browser(person), f"/api/v1/dataset-versions/{version}/model-ideas"
    assert "too long" in browser.get(path).json()["message"]
    assert browser.post(path).json()["status"] == "working"
    assert rows("SELECT 1 FROM outbox WHERE topic = 'suggest_models' AND key = %s", f"{version}:2")
    assert json.dumps(browser.get("/api/v1/algorithms").json()).count('"deep_learning": true') == 1
