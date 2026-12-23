"""What each ability gives a model, who may use it, and that no cell value gets out."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from luna_domain.assistant import reference
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import assistant_memory, conversations
from luna_platform.db import tx

from .world import SECRETS, Notes, World, conversation, message, question, rows

pytestmark = pytest.mark.asyncio


def context(world: World, person: Any, *, share: bool = False, tenant: str = "acme"):
    from luna_abilities.registry import Context

    chat = conversation(person, world.projects[tenant])
    answer = question(person, chat, "What is in my data?")
    with tx() as conn:
        conversations.begin(conn, answer, "test:model")
        row = conversations.conversation(conn, person, chat)
    return Context(person, row, answer, share_categories=share)


async def use(ctx: Any, name: str, **arguments: Any) -> dict[str, Any]:
    import luna_abilities.service  # noqa: F401  registers everything
    from luna_abilities.registry import ABILITIES, parse

    return await asyncio.to_thread(ABILITIES[name].run, ctx, parse(ABILITIES[name], arguments))


def assert_no_values(found: Any) -> None:
    text = json.dumps(found, default=str)
    for value in (*SECRETS["region"], *SECRETS["status"], *SECRETS["industry"], "ORD-0", "@example.invalid"):
        assert value not in text, value


def names(world: World) -> tuple[str, str]:
    return reference("data", world.data["orders.csv"]), reference("run", world.run_id)


PARTS = ["overview", "columns", "cleaning", "missing_values", "patterns", "model", "segments", "changes"]


@pytest.mark.parametrize("part", PARTS)
async def test_no_part_of_a_run_carries_a_cell_value(world, part):
    ctx = context(world, world.person("admin"))
    found = await use(ctx, "read_results", run=names(world)[1], part=part)
    assert_no_values(found)
    if part not in ("segments", "changes"):
        assert "nothing" not in found, found
        assert message(ctx.message_id)["sources"][0]["id"] == world.run_id


async def test_plan_reasons_and_columns_carry_no_cell_value(world):
    ctx = context(world, world.person())
    data, run = names(world)
    plan = await use(ctx, "explain_decision", run=run)
    assert {s["stage"] for s in plan["stages"]} >= {"inspect", "profile", "standardize"} and all(d["meaning"] for d in plan["decisions"])
    assert_no_values([plan, await use(ctx, "describe_data", item=run), await use(ctx, "describe_data", item=data), await use(ctx, "list_data")])
    assert {c["name"] for c in (await use(ctx, "describe_data", item=data))["columns"]} >= {"region", "amount", "status"}


async def test_a_figure_question_gives_the_person_words_and_the_model_stand_ins(world):
    ctx = context(world, world.person())
    run = names(world)[1]
    found = await use(ctx, "ask_data", item=run, measures=[{"operation": "sum", "column": "amount"}, {"operation": "rate", "column": "status", "value": "overdueish"}], group_by=[{"column": "region"}])
    assert_no_values(found)
    assert [line[0] for line in found["lines"]] == ["value_1", "value_2", "value_3"] and found["shown_to_the_person"] == "table and chart"
    stored = rows("SELECT * FROM answers WHERE message_id = %s", ctx.message_id)[0]["result"]
    assert {r[0] for r in stored["rows"]} == set(SECRETS["region"])
    with tx() as conn:
        behind = conversations.words_behind(conn, ctx.conversation_id)
    assert behind["value_1"] == stored["rows"][0][0]
    # The model repeats a stand-in; the question uses the word behind it.
    again = await use(ctx, "ask_data", item=run, measures=[{"operation": "count"}], filters=[{"column": "region", "compare": "is", "values": ["value_1"]}])
    assert again["matching_rows"] == 200


async def test_near_misses_are_suggested_as_stand_ins(world):
    ctx = context(world, world.person())
    found = await use(ctx, "ask_data", item=names(world)[1], measures=[{"operation": "count"}], filters=[{"column": "region", "compare": "is", "values": ["Quokkavile"]}])
    assert found["matching_rows"] == 0 and found["did_you_mean"][0].startswith("value_")
    assert_no_values(found)


async def test_sharing_categories_needs_the_admin_and_the_persons_own_access(world):
    run, ask = names(world)[1], {"measures": [{"operation": "count"}], "group_by": [{"column": "region"}]}
    shared = await use(context(world, world.person(), share=True), "ask_data", item=run, **ask)
    assert {line[0] for line in shared["lines"]} == set(SECRETS["region"])
    assert_no_values(await use(context(world, world.person(raw=False), share=True), "ask_data", item=run, **ask))


async def test_row_level_questions_need_row_level_access(world):
    run = names(world)[1]
    for arguments in ({"measures": [{"operation": "count"}], "group_by": [{"column": "contact_email"}]}, {"measures": [{"operation": "max", "column": "amount"}]}):
        with pytest.raises(LunaError) as refused:
            await use(context(world, world.person(raw=False)), "ask_data", item=run, **arguments)
        assert refused.value.code is ErrorCode.FORBIDDEN


async def test_a_raw_dataset_can_be_asked_about_without_a_run(world):
    ctx = context(world, world.person())
    found = await use(ctx, "ask_data", item=names(world)[0], measures=[{"operation": "average", "column": "amount"}], group_by=[{"column": "issued", "period": "quarter"}])
    assert len(found["lines"]) == 4 and found["rows_in_table"] == 600
    assert_no_values(found)


async def test_another_organizations_data_does_not_exist(world):
    foreign = reference("data", world.data["elsewhere.csv"])
    with pytest.raises(LunaError) as refused:
        await use(context(world, world.person()), "describe_data", item=foreign)
    assert refused.value.code is ErrorCode.NOT_FOUND
    with pytest.raises(LunaError):
        await use(context(world, world.person("admin", "other"), tenant="other"), "read_results", run=names(world)[1], part="overview")
    assert "elsewhere" not in json.dumps(await use(context(world, world.person()), "list_data"))


CHANGING = {"propose_run", "propose_run_command", "propose_training", "propose_workflow"}


@pytest.mark.parametrize("role", ["viewer", "analyst", "reviewer", "developer", "admin"])
async def test_only_people_who_may_act_are_offered_proposals(world, role):
    import luna_abilities.service  # noqa: F401
    from luna_abilities.registry import offered

    offers = {a.name for a in offered(context(world, world.person(role)))}
    assert offers >= {"list_data", "describe_data", "read_results", "explain_decision", "ask_data"}
    assert CHANGING.isdisjoint(offers) if role == "viewer" else offers >= CHANGING
    assert {"remember", "recall"}.isdisjoint(offers)  # no memory store is connected


async def test_gaps_are_the_missing_values(world):
    found = await use(context(world, world.person()), "read_results", run=names(world)[1], part="missing_values")
    assert {c["column"]: c["missing_percent"] for c in found["columns_with_gaps"]} == {"amount": 5.0}
    assert found["columns_with_gaps"][0]["left_empty"] == 30


# --- notes hold no category -------------------------------------------------------------------------

@pytest.fixture
def notes():
    made = Notes()
    assistant_memory.connect(made)
    yield made
    assistant_memory.connect(None)


def says(ctx, text: str) -> None:
    with tx() as conn:
        conn.execute("UPDATE messages SET content = %s WHERE conversation_id = %s AND author = 'person'", (text, ctx.conversation_id))


@pytest.mark.parametrize("share", [False, True])
async def test_a_note_never_names_a_category(world, notes, share):
    """Not even when categories may be sent, because the note lasts longer than that setting."""
    ctx = context(world, world.person(), share=share)
    says(ctx, "Orders from Zanzibarquay or value_1 are late after 45 days, and so are those of person7@example.invalid.")
    shown = await use(ctx, "ask_data", item=names(world)[1], measures=[{"operation": "count"}], group_by=[{"column": "region"}])
    assert (shown["lines"][0][0] in SECRETS["region"]) is share
    for text in ("Orders from Zanzibarquay are late after 45 days", "Orders from ZANZIBARQUAY, are late after 45 days", "Orders from value_1 are late after 45 days"):
        with pytest.raises(LunaError) as refused:
            await use(ctx, "remember", decision=text)
        assert "category" in refused.value.message and "anzibar" not in refused.value.message
    assert notes.kept == {}
    assert (await use(ctx, "remember", decision="Orders are late after 45 days"))["saved"] and list(notes.kept.values()) == ["Orders are late after 45 days"]


async def test_a_word_only_this_conversation_asked_about_is_known(world, notes):
    """No run has looked at this file, so only the question itself tells us that the word is a category."""
    version = await world.upload(world.person("admin"), ("shop,amount\n" + "Brindlewick,1\n" * 30 + "Osterfield,2\n" * 30).encode(), "shops.csv")
    ctx = context(world, world.person())
    says(ctx, "Brindlewick is our main shop")
    await use(ctx, "ask_data", item=reference("data", version), measures=[{"operation": "count"}], filters=[{"column": "shop", "compare": "is", "values": ["Brindlewick"]}])
    with pytest.raises(LunaError):
        await use(ctx, "remember", decision="Brindlewick is our main shop")
    assert notes.kept == {}


async def test_recall_checks_again_because_settings_and_notes_change(world, notes):
    """Someone corrected a note by hand and used a category in it."""
    notes.kept = {0: "Zanzibarquay pays late in summer", 1: "Late means after 45 days", 2: "Ask person7@example.invalid about returns"}
    with tx() as conn:  # a private value that an earlier conversation of the project has seen
        conversations.stand_ins(conn, context(world, world.person()).conversation_id, world.data["orders.csv"], ["person7@example.invalid"], restricted=True)

    async def told(**how):
        return [m["text"] for m in (await use(context(world, world.person(raw=how.pop("raw", True)), **how), "recall", about="late"))["saved_earlier"]]

    assert await told(share=True) == [notes.kept[0], notes.kept[1]]  # sharing covers categories, never private values
    assert await told() == await told(share=True, raw=False) == [notes.kept[1]]
