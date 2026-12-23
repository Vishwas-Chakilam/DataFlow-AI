"""Turning a chosen idea into a run: the person's answers, the workflow, and what the policy allows."""

from uuid import uuid4

import pytest

from luna_domain.algorithms import algorithms_for
from luna_domain.contracts import Budget, Limits, Policy, PredictionContract, TaskType
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import CompileContext, compile_graph
from luna_domain.views import ModelIdea
from luna_platform.studio import WORSE, TrainingRequest, contract_for, studio_graph
from luna_workflows.models import SuggestModels

COLUMNS = ["joined", "plan", "spend", "churned"]


def idea(task: TaskType, **over) -> ModelIdea:
    needs = {
        TaskType.BINARY: {"target_column": "churned", "positive_label": "yes", "negative_labels": ["no"]},
        TaskType.MULTICLASS: {"target_column": "plan"}, TaskType.REGRESSION: {"target_column": "spend"},
        TaskType.FORECAST: {"target_column": "spend", "prediction_time_column": "joined", "period": "month", "periods_ahead": 3},
    }.get(task, {})
    fields = [] if task is TaskType.FORECAST else [c for c in COLUMNS if c != needs.get("target_column")]
    base = {
        "id": "a", "task": task, "title": "Predict it", "why": ["It fits."], "readiness": "ready", "rows": 900, "fields_used": fields,
        "answers": ["yes", "no"] if task is TaskType.BINARY else [], "algorithms": algorithms_for(task),
        "contract": PredictionContract(task=task, prediction_unit="one record", feature_columns=fields, **needs),
    }
    return ModelIdea.model_validate(base | over)


def ask(chosen: ModelIdea, **over) -> TrainingRequest:
    return TrainingRequest.model_validate({"dataset_version_id": uuid4(), "idea_id": chosen.id, "algorithms": chosen.algorithms[:1]} | over)


@pytest.mark.parametrize("task", list(TaskType))
@pytest.mark.parametrize("export", [True, False])
def test_every_goal_gives_a_workflow_the_compiler_accepts(task, export):
    chosen, policy = idea(task), Policy(allow_model_export=export)
    contract = contract_for(chosen, ask(chosen))
    graph = studio_graph(contract, chosen.algorithms, policy)
    result = compile_graph(graph, CompileContext(policy=policy, limits=Limits(), budget=Budget(), prediction_contract=contract, columns=COLUMNS))
    assert result.plan is not None, [d.message for d in result.diagnostics]
    assert result.plan.graph.node("train").params["candidates"] == chosen.algorithms
    assert ("export" in {n.kind for n in result.plan.graph.nodes}) is export


def test_a_policy_without_training_stops_the_workflow():
    chosen = idea(TaskType.BINARY)
    contract, policy = contract_for(chosen, ask(chosen)), Policy(allow_training=False)
    graph = studio_graph(contract, ["linear"], policy)
    assert compile_graph(graph, CompileContext(policy=policy, limits=Limits(), budget=Budget(), prediction_contract=contract, columns=COLUMNS)).plan is None


def test_answers_change_only_what_was_asked():
    chosen = idea(TaskType.BINARY)
    contract = contract_for(chosen, ask(chosen, worse_mistake="missed", leave_out=["plan"]))
    assert (contract.cost_false_negative, contract.cost_false_positive) == (WORSE, 1.0)
    assert contract.feature_columns == ["joined", "spend"]
    assert contract.positive_label == "yes"


def test_looking_for_the_other_answer_swaps_both_sides():
    chosen = idea(TaskType.BINARY)
    contract = contract_for(chosen, ask(chosen, look_for="NO"))
    assert contract.positive_label == "no"
    assert "no" not in contract.negative_labels


@pytest.mark.parametrize(("body", "code"), [
    ({"algorithms": ["kmeans"]}, ErrorCode.VALIDATION_FAILED), ({"look_for": "maybe"}, ErrorCode.VALIDATION_FAILED),
    ({"leave_out": ["joined", "plan", "spend"]}, ErrorCode.VALIDATION_FAILED),
])
def test_impossible_requests_are_refused(body, code):
    chosen = idea(TaskType.BINARY)
    with pytest.raises(LunaError) as refused:
        contract_for(chosen, ask(chosen, **body))
    assert refused.value.code == code


def test_a_goal_without_enough_data_is_refused():
    chosen = idea(TaskType.REGRESSION, readiness="not_ready", concerns=["Only 12 records."])
    with pytest.raises(LunaError, match="Only 12 records"):
        contract_for(chosen, ask(chosen))


def test_forecast_length():
    chosen = idea(TaskType.FORECAST)
    assert contract_for(chosen, ask(chosen)).periods_ahead == 3
    assert contract_for(chosen, ask(chosen, periods_ahead=6)).periods_ahead == 6


def test_the_workflow_is_registered():
    from luna_worker import main

    assert SuggestModels in vars(main).values()
