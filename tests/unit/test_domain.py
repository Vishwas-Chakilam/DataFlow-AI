"""Contracts, shared field parsing and the plan compiler."""

from datetime import date

import pytest
from pydantic import ValidationError

from luna_domain import fields
from luna_domain.contracts import DataContract, Policy, PredictionContract
from luna_domain.graph import CompileContext, Graph, GraphEdge, GraphNode, bootstrap_graph, compile_graph
from luna_domain.labels import classify_labels
from luna_domain.planning import alias_map, map_columns
from luna_domain.receipts import RowCounts

CONTRACT = PredictionContract(
    prediction_unit="one invoice", target_column="late", positive_label="yes", prediction_time_column="issued", feature_columns=["amount"]
)


def edge(source: str, target: str, out: str = "table", into: str = "table") -> GraphEdge:
    return GraphEdge(source=source, source_port=out, target=target, target_port=into)


def full_graph() -> Graph:
    kinds = ["inspect", "profile", "standardize", "deduplicate", "missing", "explore", "train", "export", "publish"]
    return Graph(nodes=[GraphNode(id=k, kind=k) for k in kinds], edges=[
        edge("inspect", "profile"), edge("inspect", "standardize"), edge("standardize", "deduplicate"), edge("deduplicate", "missing"),
        edge("deduplicate", "explore"), edge("missing", "train"), edge("train", "export", "model", "model"),
        edge("profile", "publish", "profile", "evidence"), edge("explore", "publish", "insights", "evidence"),
        edge("export", "publish", "bundle", "evidence"),
    ])


def codes(graph: Graph, **ctx) -> set[str]:
    return {d.code for d in compile_graph(graph, CompileContext(**{"prediction_contract": CONTRACT} | ctx)).diagnostics if d.severity == "error"}


@pytest.mark.parametrize(("text", "expected"), [
    ("1,234.50", (1234.5, "ok")), ("1.234,50", (1234.5, "ok")), ("USD 12", (12.0, "ok")), ("$1", (1.0, "ok")), ("(12)", (-12.0, "ok")),
    ("1e3", (1000.0, "ok")), ("", (None, "absent")), (None, (None, "absent")), ("N/A", (None, "inapplicable")), ("?", (None, "unknown")),
    ("see note", (None, "invalid")), ("1e999", (None, "invalid")), ("12,34", (None, "invalid")), ("12 34", (None, "invalid")),
])
def test_numbers(text, expected):
    assert fields.parse_number(text) == expected


@pytest.mark.parametrize(("text", "order", "expected"), [
    ("2025-02-03", None, (date(2025, 2, 3), "ok")), ("03 Feb 2025", None, (date(2025, 2, 3), "ok")), ("Feb 3, 2025", None, (date(2025, 2, 3), "ok")),
    ("25/04/2025", None, (date(2025, 4, 25), "ok")), ("04/25/2025", None, (date(2025, 4, 25), "ok")), ("05/05/2025", None, (date(2025, 5, 5), "ok")),
    ("03/04/2025", None, (None, "ambiguous")), ("03/04/2025", "day_first", (date(2025, 4, 3), "ok")), ("03/04/2025", "month_first", (date(2025, 3, 4), "ok")),
    ("2025-02-30", None, (None, "invalid")), ("31 Foo 2025", None, (None, "invalid")), ("13/13/2025", None, (None, "invalid")),
])
def test_dates_are_never_guessed(text, order, expected):
    assert fields.parse_date(text, order) == expected


def test_valid_graph_compiles_and_digest_ignores_position():
    graph = full_graph()
    first = compile_graph(graph, CompileContext(prediction_contract=CONTRACT))
    assert first.ok and first.plan.order[0] == "inspect"
    moved = graph.model_copy(deep=True)
    moved.nodes[0].position = {"x": 9, "y": 9}
    assert compile_graph(moved, CompileContext(prediction_contract=CONTRACT)).plan.digest == first.plan.digest
    changed = graph.model_copy(deep=True)
    changed.nodes[5].params = {"max_charts": 3}
    assert compile_graph(changed, CompileContext(prediction_contract=CONTRACT)).plan.digest != first.plan.digest


def without(graph: Graph, node_id: str) -> Graph:
    return Graph(nodes=[n for n in graph.nodes if n.id != node_id], edges=[e for e in graph.edges if node_id not in (e.source, e.target)])


def test_compiler_rejects_unsafe_graphs():
    graph = full_graph()
    assert "NO_PREDICTION_CONTRACT" in codes(graph, prediction_contract=None)
    assert "POLICY_TRAINING" in codes(graph, policy=Policy(allow_training=False))
    assert "POLICY_EXPORT" in codes(graph, policy=Policy(allow_model_export=False))
    assert "REQUIRED_STAGE" in codes(without(graph, "inspect"))
    assert "MISSING_INPUT" in codes(without(graph, "standardize"))
    assert "REQUIRED_STAGE" in codes(bootstrap_graph())
    assert "COLUMN_NOT_FOUND" in codes(graph, columns=["other"])

    bypass = without(graph, "missing")
    bypass.edges.append(edge("standardize", "train"))
    assert "TRAIN_ORDER" in codes(bypass)

    wrong = graph.model_copy(deep=True)
    wrong.edges.append(edge("profile", "missing", "profile", "table"))
    assert "PORT_TYPE" in codes(wrong)
    double = graph.model_copy(deep=True)
    double.edges.append(edge("inspect", "missing"))
    assert "PORT_OCCUPIED" in codes(double)
    unknown = graph.model_copy(deep=True)
    unknown.nodes.append(GraphNode(id="shell", kind="shell"))
    assert "UNKNOWN_KIND" in codes(unknown)
    params = graph.model_copy(deep=True)
    params.nodes[5].params = {"max_charts": 3, "sql": "drop"}
    assert "PARAMETER" in codes(params)
    small = graph.model_copy(deep=True)
    small.nodes[5].params = {"min_group_size": 2}
    assert "POLICY_GROUP_SIZE" in codes(small)


def test_compiler_rejects_cycles():
    graph = full_graph()
    graph.edges = [e for e in graph.edges if (e.source, e.target) != ("inspect", "standardize")] + [edge("missing", "standardize")]
    assert "CYCLE" in codes(graph)


def test_alias_round_trip():
    graph = full_graph()
    graph.nodes[3].params = {"key": "event", "order_by": None}
    graph.nodes[2].params = {"date_order": {"issued": "day_first"}}
    names = alias_map(["event", "issued", "amount"])
    aliased = map_columns(graph, {v: k for k, v in names.items()})
    assert aliased.node("deduplicate").params["key"] == "c1" and aliased.node("standardize").params["date_order"] == {"c2": "day_first"}
    assert map_columns(aliased, names).digest() == graph.digest()
    with pytest.raises(KeyError):
        map_columns(graph, {})


def test_unfinished_outcomes_are_never_counted_as_no():
    contract = PredictionContract(**CONTRACT.model_dump() | {"positive_label": "Late"})
    assert classify_labels(["late", " LATE ", "on time", "", "n/a"], contract) == {
        "late": "positive", " LATE ": "positive", "on time": "negative", "": "missing", "n/a": "missing"}
    assert classify_labels(["late", "on time", "pending"], contract) == {"late": "positive", "on time": "undeclared", "pending": "undeclared"}
    declared = contract.model_copy(update={"negative_labels": ["On Time"]})
    assert classify_labels(["late", "on time", "pending"], declared) == {"late": "positive", "on time": "negative", "pending": "unresolved"}
    with pytest.raises(ValidationError):
        PredictionContract(**contract.model_dump() | {"negative_labels": ["LATE"]})


def test_datetime_at_the_edge_of_the_calendar():
    assert fields.parse_datetime("0001-01-01T00:00:00+05:00") == (None, "invalid")


def test_contract_and_row_rules():
    with pytest.raises(ValidationError):
        RowCounts(input=10, output=8, merged=1)
    with pytest.raises(ValidationError):
        PredictionContract(**CONTRACT.model_dump() | {"feature_columns": ["late"]})
    with pytest.raises(ValidationError):
        DataContract(unexpected=True)


def test_a_declared_negative_that_reads_like_a_gap_keeps_its_meaning():
    contract = PredictionContract(
        prediction_unit="row", target_column="t", positive_label="fraud", negative_labels=["None"], prediction_time_column="d", feature_columns=["x"])
    assert classify_labels(["fraud", "none", "", "n/a"], contract) == {"fraud": "positive", "none": "negative", "": "missing", "n/a": "missing"}
