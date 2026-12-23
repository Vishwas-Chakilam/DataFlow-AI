"""The local planner: which stages it picks, why, and that it needs nothing external."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys

import pytest
from agent_fakes import flag, observe

from luna_agent.planner import PlannerSettings, propose_plan
from luna_agent.rules import RULES
from luna_agent.tools import OPTIONAL_KINDS, evaluate
from luna_domain.contracts import TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import bootstrap_graph

LOCAL = PlannerSettings()


async def plan(obs):
    return await propose_plan(obs, LOCAL)


def kinds(outcome):
    return {n.kind for n in outcome.graph.nodes}


def rules_for(outcome, subject):
    return {d.rule_id for d in outcome.decisions if d.subject == subject}


async def test_prediction_run_trains_and_exports():
    out = await plan(observe())
    assert kinds(out) == {"inspect", "profile", "standardize", "deduplicate", "missing", "explore", "train", "export", "publish"}
    assert (out.planner, out.fallback_reason) == ("luna-rules/1", None)
    assert [s.tool for s in out.steps] == ["observe_dataset", *["load_skill"] * 3, "check_plan", "submit_plan"]
    train = out.graph.node("train").params
    assert (train["split"], train["candidates"], train["folds"]) == ("time", ["linear", "forest"], 5)
    dedupe = out.graph.node("deduplicate").params
    assert (dedupe["key"], dedupe["order_by"]) == ("c1", "c2")
    edges = {(e.source, e.target) for e in out.graph.edges}
    assert {("deduplicate", "explore"), ("missing", "train")} <= edges
    assert {s for s, t in edges if t == "publish"} == {"profile", "explore", "train", "export", "missing"}


async def test_descriptive_run_finds_segments_instead():
    out = await plan(observe(contract=False))
    assert "segment" in kinds(out) and not kinds(out) & {"train", "export"}
    assert rules_for(out, "train") == {"PLAN-061"}
    assert out.graph.node("missing").params["on_exceed"] == "warn"


async def test_bootstrap_stages_are_kept_exactly():
    out, base = await plan(observe()), bootstrap_graph()
    assert {n.id: n.kind for n in base.nodes}.items() <= {n.id: n.kind for n in out.graph.nodes}.items()
    assert [e for e in out.graph.edges if e.target in ("inspect", "profile")] == base.edges


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"labeled_rows": 199}, "PLAN-062"),
        ({"minority_rows": 39}, "PLAN-063"),
        ({"minority_rows": 0, "undeclared_outcome_rows": 25}, "PLAN-068"),
        ({"policy": {"allow_training": False}}, "PLAN-064"),
        ({"budget": {"max_memory_mb": 1200}}, "PLAN-065"),
        ({"labeled_rows": None}, "PLAN-067"),
        ({"minority_rows": None}, "PLAN-067"),
    ],
)
async def test_training_is_withheld_with_a_reason(changes, rule):
    out = await plan(observe(**changes))
    assert not kinds(out) & {"train", "export"}
    assert rules_for(out, "train") == {rule}
    assert rules_for(out, "export") == {"PLAN-082"}


async def test_contract_fields_absent_from_the_dataset():
    out = await plan(flag(observe(), "c9", is_target=False))
    assert "train" not in kinds(out) and rules_for(out, "train") == {"PLAN-066"}


async def test_regression_does_not_need_a_minority_count():
    assert "train" in kinds(await plan(observe(task=TaskType.REGRESSION, minority_rows=None)))


async def test_export_follows_policy():
    out = await plan(observe(policy={"allow_model_export": False}))
    assert "train" in kinds(out) and "export" not in kinds(out)
    assert rules_for(out, "export") == {"PLAN-081"}


@pytest.mark.parametrize("changes", [{"budget": {"max_trials": 2}}, {"row_count": 2_000_000}])
async def test_forest_is_dropped_when_the_budget_is_small(changes):
    out = await plan(observe(**changes))
    assert out.graph.node("train").params["candidates"] == ["linear"]
    assert "PLAN-073" in rules_for(out, "train")


@pytest.mark.parametrize(
    ("obs", "rule"),
    [
        (observe(contract=False, row_count=150), "PLAN-053"),
        (flag(observe(contract=False), "c8", logical_type="category"), "PLAN-052"),
        (observe(), "PLAN-051"),
    ],
)
async def test_segments_are_skipped_with_a_reason(obs, rule):
    out = await plan(obs)
    assert "segment" not in kinds(out) and rules_for(out, "segment") == {rule}


async def test_unknown_grain_and_ambiguous_dates_are_never_guessed():
    out = await plan(flag(flag(observe(), "c1", is_event_id=False), "c5", date_order_declared=False))
    assert out.graph.node("deduplicate").params["key"] is None
    assert out.graph.node("standardize").params["date_order"] == {}
    assert rules_for(out, "deduplicate") == {"PLAN-021"}
    assert rules_for(out, "c5") == {"PLAN-011"} == rules_for(out, "c6")


async def test_policy_limits_reach_the_stage_settings():
    out = await plan(observe(policy={"max_missing_fraction": 0.05, "min_group_size": 50, "allow_cleaned_export": False}))
    assert out.graph.node("missing").params["max_missing_fraction"] == 0.05
    assert out.graph.node("explore").params["min_group_size"] == 50
    assert out.graph.node("publish").params["include_cleaned_dataset"] is False
    assert rules_for(out, "c7") == {"PLAN-031"}


@pytest.mark.parametrize("contract", [True, False])
async def test_every_stage_is_explained_without_aliases_in_text(contract):
    out = await plan(observe(contract))
    assert {d.subject for d in out.decisions} >= set(OPTIONAL_KINDS)
    for d in out.decisions:
        assert d.rule_id in RULES
        assert not re.search(r"\bc\d+\b", f"{d.outcome} {d.reason} {d.facts}")


async def test_many_flagged_fields_stay_summarized():
    base = observe(contract=False)
    extra = [base.columns[5].model_copy(update={"alias": f"c{i}"}) for i in range(10, 480)]
    out = await plan(base.model_copy(update={"columns": [*base.columns, *extra]}))
    assert len(out.decisions) < 40
    assert any(d.facts.get("more_fields") for d in out.decisions)


async def test_same_observation_gives_the_same_plan():
    first, second = await plan(observe()), await plan(observe())
    assert first == second
    assert first.graph.digest() == second.graph.digest()


async def test_positions_read_left_to_right_without_overlap():
    for contract in (True, False):
        graph = (await plan(observe(contract))).graph
        x = {n.id: n.position["x"] for n in graph.nodes}
        assert all(x[e.source] < x[e.target] for e in graph.edges)
        assert len({(n.position["x"], n.position["y"]) for n in graph.nodes}) == len(graph.nodes)


async def test_local_planning_needs_no_network_or_key(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert (await plan(observe())).graph.nodes


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"policy": {"allow_profiling": False}}, ErrorCode.POLICY_DENIED), ({"budget": {"max_memory_mb": 512}}, ErrorCode.GRAPH_INVALID)],
)
async def test_impossible_runs_fail_with_a_final_error(changes, code):
    with pytest.raises(LunaError) as caught:
        await plan(observe(**changes))
    assert caught.value.code is code and not caught.value.retryable


def test_the_first_plan_does_not_wait_for_imports():
    # Late imports count against the planning deadline and once made a busy worker miss it.
    code = (
        "import asyncio, sys; from luna_agent.demo import sample_observation as s, propose_plan as p, PlannerSettings as S\n"
        "before = set(sys.modules); asyncio.run(p(s(), S())); print(len(set(sys.modules) - before))"
    )
    done = subprocess.run([sys.executable, "-c", code], env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
                          capture_output=True, text=True, timeout=180, check=True)
    assert int(done.stdout) < 50


async def test_a_broken_local_planner_is_an_internal_error(monkeypatch):
    monkeypatch.setattr("luna_agent.rules_model.build_plan", lambda _obs: 1 / 0)
    with pytest.raises(LunaError) as caught:
        await plan(observe())
    assert caught.value.code is ErrorCode.INTERNAL


# --- replanning ------------------------------------------------------------------------------

DONE = ["inspect", "profile", "standardize", "deduplicate", "missing", "explore"]


async def replan_input(done=DONE, **facts):
    obs = observe()
    graph = (await plan(obs)).graph
    return obs.model_copy(update={"phase": "replan", "current_graph": graph, "finished_nodes": done, "stage_facts": {"missing": facts}})


async def test_replan_without_news_returns_the_same_graph():
    obs = await replan_input(labeled_rows=2280, minority_rows=590)
    out = await plan(obs)
    assert out.graph == obs.current_graph
    assert out.graph.digest() == obs.current_graph.digest()
    assert [d.rule_id for d in out.decisions] == ["PLAN-100"]


@pytest.mark.parametrize("facts", [{"labeled_rows": 120, "minority_rows": 60}, {"labeled_rows": 2000, "minority_rows": 12}])
async def test_replan_drops_training_when_labels_fall_below_policy(facts):
    obs = await replan_input(**facts)
    out = await plan(obs)
    before, after = obs.current_graph, out.graph
    assert {n.id for n in before.nodes} - {n.id for n in after.nodes} == {"train", "export"}
    assert all(after.node(i) == before.node(i) for i in DONE)
    assert [e for e in before.edges if e.target in DONE] == [e for e in after.edges if e.target in DONE]
    assert {"PLAN-101"} == rules_for(out, "run")
    assert evaluate(obs, after)[0] is not None


async def test_finished_stages_are_returned_exactly_as_stored():
    obs = await replan_input(labeled_rows=10, minority_rows=5)
    stored = obs.current_graph
    bare = [n.model_copy(update={"params": {}}) if n.id in ("inspect", "profile") else n for n in stored.nodes]
    obs = obs.model_copy(update={"current_graph": stored.model_copy(update={"nodes": bare})})
    after = (await plan(obs)).graph
    assert "train" not in {n.id for n in after.nodes}
    assert all(after.node(i) == obs.current_graph.node(i) for i in DONE)


async def test_replan_keeps_a_finished_model():
    obs = await replan_input([*DONE, "train"], labeled_rows=10, minority_rows=1)
    assert (await plan(obs)).graph == obs.current_graph


async def test_replan_needs_the_current_graph():
    with pytest.raises(LunaError) as caught:
        await plan(observe(phase="replan"))
    assert caught.value.code is ErrorCode.VALIDATION_FAILED
