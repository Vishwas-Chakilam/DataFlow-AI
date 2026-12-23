"""Skills are text, so nothing stops them drifting from the code except these tests.

Every name a skill mentions must exist, every number must match the rules model, and every worked
example is planned for real.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest
from agent_fakes import OBSERVE, STAGES, ScriptedModel, flag, hosted, observe, plan_args

from fixtures.generate import generate
from luna_agent import rules_model as rm
from luna_agent import skill_tools
from luna_agent.demo import sample_observation
from luna_agent.guard import find_forbidden, strings
from luna_agent.planner import PlannerSettings, propose_plan
from luna_agent.rules import RULES
from luna_agent.skill_tools import load_skills, skill_catalog
from luna_agent.tools import TOOL_NAMES, evaluate
from luna_domain import graph as graph_module
from luna_domain.contracts import Budget, Policy
from luna_domain.graph import REGISTRY, Graph
from luna_domain.planning import ColumnFact, PlannerObservation

SKILLS = load_skills()
FOLDER = Path(skill_tools.__file__).parent / "skills"
HOSTED = PlannerSettings(model="gemini-9.9-test", timeout_seconds=10)
each_skill = pytest.mark.parametrize("name", SKILLS)
_FACTS = set(PlannerObservation.model_fields) | set(ColumnFact.model_fields)
_GROUPS = {"policy": set(Policy.model_fields), "budget": set(Budget.model_fields)}
_ERROR_CODE = re.compile(r"\b[A-Z]{3,}(?:_[A-Z]+)+\b")


@pytest.fixture(scope="module")
def fixture_headers(tmp_path_factory) -> list[str]:
    folder = tmp_path_factory.mktemp("fixtures")
    generate(folder)
    files = list(folder.glob("*.csv"))
    assert files
    return sorted({h for f in files for h in next(csv.reader(f.open(encoding="utf-8")))} | {"customer", "amount", "region"})


def unknown_names(text: str) -> list[str]:
    """Rule IDs, error codes and `quoted` names in a skill that the product does not have."""
    prose = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    sources = Path(graph_module.__file__).read_text("utf-8") + (FOLDER.parent / "tools.py").read_text("utf-8")
    bad = [r for r in re.findall(r"PLAN-\w+", text) if r not in RULES]
    bad += [c for c in _ERROR_CODE.findall(prose) if f'"{c}"' not in sources]
    return bad + [t for t in re.findall(r"`([^`]+)`", prose) if not _known(t)]


def _known(token: str) -> bool:
    if token in _FACTS or token in REGISTRY or token in TOOL_NAMES or token in SKILLS or token == "run":
        return True
    owner, _, rest = token.partition(".")
    if owner in _GROUPS:
        return rest in _GROUPS[owner]
    if owner not in REGISTRY:
        return False
    params, (name, has_value, value) = REGISTRY[owner].params_model, rest.partition("=")
    if name not in params.model_fields:
        return False
    try:
        return not has_value or bool(params.model_validate({name: value}))
    except ValueError:
        return False


@each_skill
def test_skills_only_name_things_that_exist(name):
    skill = SKILLS[name]
    assert unknown_names(f"{skill.instructions}\n{skill.description}") == []


@pytest.mark.parametrize("text", ["PLAN-999", "`forecast`", "`train.depth`", "`train.split=shuffled`", "`policy.allow_all`", "MADE_UP_CODE"])
def test_the_name_check_catches_mistakes(text):
    assert unknown_names(text)


@each_skill
def test_skills_are_short_plain_text(name):
    skill = SKILLS[name]
    assert [f.name for f in (FOLDER / name).iterdir()] == ["SKILL.md"]  # no scripts, references or assets
    assert not skill.frontmatter.metadata and not skill.frontmatter.allowed_tools
    assert "Use " in skill.description and len(skill.description) < 200
    assert len(skill.instructions) < 4500
    for heading in ("## Procedure", "## Gotchas", "## Example"):
        assert heading in skill.instructions


def test_numbers_in_skills_match_the_rules_model():
    explore, predict = SKILLS["descriptive-exploration"].instructions, SKILLS["prediction-readiness"].instructions
    for text in (f"`row_count` is below {rm.MIN_SEGMENT_ROWS}", f"at least {rm.MIN_SEGMENT_VALUES}", f"to {rm.MIN_GROUP} or"):
        assert text in explore
    for text in (f"{REGISTRY['train'].memory_mb} MB", f"below {rm.FOREST_MIN_TRIALS}", f"{rm.FOREST_BASE_MB} MB plus",
                 f"{rm.FOREST_BYTES_PER_CELL} bytes", f"fewer than {rm.FULL_FOLD_ROWS} rows"):
        assert text in predict
    assert f"at most {rm.MAX_FIELD_DECISIONS} field decisions" in SKILLS["missing-values"].instructions


# --- worked examples -------------------------------------------------------------------------


def example(name: str) -> dict:
    return json.loads(re.search(r"```json\n(.*?)```", SKILLS[name].instructions, re.DOTALL)[1])


def observation_from(given: dict) -> PlannerObservation:
    """The example's facts over ordinary ones; a replan starts from Luna's own first plan."""
    rows = given["row_count"]
    columns = [{"null_fraction": 0.0, "distinct_fraction": min(1.0, c["distinct_count"] / rows)} | c for c in given["columns"]]
    facts = {"has_prediction_contract": False, "policy": Policy(), "budget": Budget()} | given | {"columns": columns}
    if facts.get("phase") == "replan":
        first = {k: v for k, v in facts.items() if k not in ("phase", "finished_nodes", "stage_facts")}
        plan = rm.build_plan(PlannerObservation.model_validate(first))
        facts["current_graph"] = Graph(nodes=plan.nodes, edges=plan.edges)
    return PlannerObservation.model_validate(facts)


@each_skill
async def test_worked_examples_are_what_luna_really_does(name):
    shown = example(name)
    obs = observation_from(shown["given"])
    assert name in rm.relevant_skills(obs)
    out = await propose_plan(obs, PlannerSettings())
    cited = {(d.rule_id, d.subject) for d in out.decisions}
    assert {tuple(d) for d in shown["decisions"]} <= cited
    assert not {n.kind for n in out.graph.nodes} & set(shown.get("absent", []))
    for stage, settings in shown.get("settings", {}).items():
        assert settings.items() <= out.graph.node(stage).params.items()


def _replan(**facts) -> PlannerObservation:
    plan = rm.build_plan(observe())
    done = ["inspect", "profile", "standardize", "deduplicate", "missing"]
    return observe(phase="replan", current_graph=Graph(nodes=plan.nodes, edges=plan.edges).model_dump(),
                   finished_nodes=done, stage_facts={"missing": facts})


@pytest.mark.parametrize(
    "obs",
    [
        *(observe(contract, policy={"allow_cleaned_export": False, "max_missing_fraction": 0.05}) for contract in (True, False)),
        observe(labeled_rows=10), observe(labeled_rows=None), observe(minority_rows=12), observe(minority_rows=60),
        observe(undeclared_outcome_rows=30), observe(policy={"allow_training": False}),
        observe(policy={"allow_model_export": False}), observe(budget={"max_trials": 1}), observe(budget={"max_memory_mb": 1100}),
        flag(observe(), "c9", is_target=False), flag(observe(), "c2", is_order=False), flag(observe(), "c1", is_event_id=False),
        observe(contract=False, row_count=90), flag(observe(contract=False), "c8", logical_type="category"),
        _replan(labeled_rows=2000, minority_rows=500), _replan(labeled_rows=9), _replan(minority_rows=9),
    ],
)
def test_the_loaded_skills_explain_every_decision(obs):
    read = "\n".join(SKILLS[n].instructions for n in rm.relevant_skills(obs))
    cited = {d.rule_id for d in rm.build_plan(obs).decisions} - {"PLAN-001"}  # the bootstrap rule is in the prompt
    assert not {rule for rule in cited if rule not in read}


@pytest.mark.parametrize(
    ("stage", "params", "code"),
    [
        ("deduplicate", {"order_by": "c7"}, "UNDECLARED_ORDER"),
        ("missing", {"max_missing_fraction": 0.9}, "POLICY_MISSINGNESS"),
        ("explore", {"min_group_size": 5}, "POLICY_GROUP_SIZE"),
    ],
)
def test_remaining_refusals_named_in_skills_are_real(stage, params, code):
    plan = rm.build_plan(observe())
    next(n for n in plan.nodes if n.id == stage).params.update(params)
    accepted, problems = evaluate(observe(), Graph(nodes=plan.nodes, edges=plan.edges))
    assert accepted is None and code in {p.code for p in problems}


# --- loading ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("obs", "expected"),
    [
        (observe(), ["grain-and-duplicates", "missing-values", "prediction-readiness"]),
        (observe(contract=False), ["grain-and-duplicates", "missing-values", "descriptive-exploration"]),
    ],
)
async def test_the_audit_names_each_skill_the_local_planner_loaded(obs, expected):
    out = await propose_plan(obs, PlannerSettings())
    assert [s.detail for s in out.steps if s.tool == "load_skill" and s.outcome == "ok"] == expected


async def test_local_plans_do_not_depend_on_skill_text(monkeypatch):
    before = await propose_plan(observe(), PlannerSettings())
    monkeypatch.setattr(rm, "relevant_skills", lambda _obs: ["replan-after-cleaning"])
    after = await propose_plan(observe(), PlannerSettings())
    assert (after.graph, after.decisions) == (before.graph, before.decisions)
    assert after.steps != before.steps


async def test_a_hosted_model_reads_skills_through_the_same_tool(use_model, fixture_headers):
    submit = ("submit_plan", plan_args(hosted()))
    loads = [("load_skill", {"skill_name": n}) for n in rm.relevant_skills(hosted())]
    model = use_model(ScriptedModel(script=[OBSERVE, loads, STAGES, submit]))
    names = frozenset(c for c in fixture_headers if c != "event_id")
    out = await propose_plan(hosted(), HOSTED, names)
    assert out.fallback_reason is None
    assert [s.tool for s in out.steps] == ["observe_dataset", *["load_skill"] * 3, "list_stages", "submit_plan"]
    last = model.requests[-1]
    offered = {f.name for t in last.config.tools for f in t.function_declarations}
    assert offered == set(TOOL_NAMES)  # reading only: no script, resource or search tool
    assert skill_catalog() in last.config.system_instruction
    sent = list(strings(last.contents))
    assert all(SKILLS[n].instructions in sent for n in rm.relevant_skills(hosted()))
    assert sum(len(s) for s in strings([last.contents, last.config])) < 60_000


async def test_unknown_and_repeated_skills_are_refused(use_model):
    good = ("load_skill", {"skill_name": "missing-values"})
    bad = [("load_skill", {"skill_name": v}) for v in ("../rules", ["missing-values"])]
    use_model(ScriptedModel(script=[OBSERVE, [good, *bad], good, ("load_skill", {}), ("submit_plan", plan_args(hosted()))]))
    out = await propose_plan(hosted(), HOSTED)
    assert out.fallback_reason is None
    details = [s.detail for s in out.steps if s.tool == "load_skill"]
    assert sorted(details) == ["already_loaded", "missing-values", "unknown_skill", "unknown_skill", "unknown_skill"]


async def test_a_skill_cannot_get_a_bad_plan_accepted(use_model):
    donor = plan_args(hosted())
    script = [OBSERVE, ("load_skill", {"skill_name": "prediction-readiness"}), ("submit_plan", donor)]
    use_model(ScriptedModel(script=script))
    out = await propose_plan(hosted(labeled_rows=60), HOSTED)
    assert out.fallback_reason == "no_progress"
    assert "train" not in {n.kind for n in out.graph.nodes}


# --- data safety -----------------------------------------------------------------------------


def test_skill_text_does_not_weaken_the_name_check(fixture_headers):
    # Terms in our fixed text are exempt from the egress check, so skills must avoid business words.
    exempt = [h for h in fixture_headers if not find_forbidden({"leak": h}, frozenset({h}))]
    assert exempt == ["event_id"]


@each_skill
def test_examples_use_aliases_only(name):
    given = example(name)["given"]
    assert all(set(c) <= set(ColumnFact.model_fields) for c in given["columns"])
    assert set(given) <= set(PlannerObservation.model_fields)


def test_every_skill_is_used_by_some_run():
    base = sample_observation()
    runs = [base, sample_observation(False), base.model_copy(update={"phase": "replan"})]
    assert {s for obs in runs for s in rm.relevant_skills(obs)} == set(SKILLS)
