"""Suggesting something for the person to confirm. Nothing here starts, stops or saves anything."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from luna_agent.layout import place
from luna_domain.assistant import RunCommand, RunSetup, WorkflowDraft
from luna_domain.contracts import DataContract, DateOrder, PredictionContract, Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import REGISTRY, CompileContext, Graph, GraphEdge, GraphNode, ancestors, compile_graph
from luna_platform import proposals
from luna_platform.db import tx
from luna_platform.identity import EDIT
from luna_platform.runs import dataset_version, one, raise_invalid, tenant_policy

from .read import name_of, run_row
from .registry import Ability, Context, register

SHOWN = "The person now sees a card with a button and decides. Nothing has started or changed. Say what you suggested and that they can confirm it. Do not say it is done."


class DateReading(Strict):
    column: str = Field(max_length=300)
    order: DateOrder


class Outcome(Strict):
    """What to predict. Ask the person when you do not know one of these."""

    column: str = Field(max_length=300, description="The column that holds the outcome")
    kind: Literal["yes_no", "number"] = Field("yes_no")
    yes_value: str | None = Field(None, max_length=120, description="The value that means yes. Needed for yes_no")
    no_values: list[str] = Field(default_factory=list, max_length=50, description="The values that mean no. Needed when the column has more than two values")
    one_prediction_is_for: str = Field(min_length=1, max_length=120, description="For example: one invoice")
    made_on: str = Field(max_length=300, description="The date column that says when the prediction would be made")
    known_by_then: list[str] = Field(min_length=1, max_length=200, description="Columns whose values are already known on that date. Leave out anything recorded later")
    keep_together: str | None = Field(None, max_length=300, description="A column such as customer whose rows belong together")


class ProposeRun(Strict):
    data: str = Field(max_length=40, description="A data: name from list_data")
    predict: Outcome | None = Field(None, description="Leave out to only describe the data")
    event_id: str | None = Field(None, max_length=300, description="The column that identifies one event, so exact repeats can be merged")
    order_of_events: str | None = Field(None, max_length=300, description="The date column that orders repeats")
    dates: list[DateReading] = Field(default_factory=list, max_length=20, description="Only when the person said how dates are written")
    workflow: str | None = Field(None, max_length=40, description="A workflow: name to run instead of a plan made for this data")
    compare_with: str | None = Field(None, max_length=40, description="An earlier run: name")


class ProposeCommand(Strict):
    run: str = Field(max_length=40, description="A run: name from list_data")
    action: Literal["pause", "resume", "stop"]


class Setting(Strict):
    name: str = Field(max_length=60)
    value: str | float | bool | list[str]


class Change(Strict):
    action: Literal["set", "add", "remove"]
    stage: str = Field(max_length=40, description=f"One of: {', '.join(REGISTRY)}")
    settings: list[Setting] = Field(default_factory=list, max_length=12)


class ProposeWorkflow(Strict):
    start_from: str = Field(max_length=40, description="A run: or workflow: name to copy the stages from")
    name: str = Field(min_length=1, max_length=120)
    changes: list[Change] = Field(min_length=1, max_length=12)


def propose(context: Context, kind: str, arguments: Strict) -> dict[str, Any]:
    with tx() as conn:
        row = proposals.propose(conn, context.principal, context.conversation_id, context.message_id, kind, arguments)
    return {"suggestion": row["card"]["title"], "warnings": row["card"]["warnings"], "next": SHOWN}


def propose_run(context: Context, form: ProposeRun) -> dict[str, Any]:
    with tx() as conn:
        _, data_id = context.find(conn, form.data, "data")
        version = dataset_version(conn, context.tenant_id, data_id)
        baseline = run_row(conn, context, form.compare_with)["id"] if form.compare_with else None
        revision = None
        if form.workflow:
            _, template_id = context.find(conn, form.workflow, "workflow")
            revision = conn.execute("SELECT id FROM plan_revisions WHERE template_id = %s AND tenant_id = %s ORDER BY number DESC LIMIT 1", (template_id, context.tenant_id)).fetchone()
            if revision is None:
                raise LunaError(ErrorCode.CONFLICT, "This workflow has not been published yet. The person can publish it on the workflow page.")
        budget = tenant_policy(conn, context.tenant_id).max_budget
    columns = (version["inspection"] or {}).get("columns", [])
    named = [form.event_id, form.order_of_events, *(d.column for d in form.dates)]
    if p := form.predict:
        named += [p.column, p.made_on, p.keep_together, *p.known_by_then]
    unknown = sorted({c for c in named if c and c not in columns})
    if unknown:
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"These are not columns of this dataset: {', '.join(unknown)[:300]}. Use the exact names from describe_data.")
    prediction = None
    if p:
        if p.kind == "yes_no" and not p.yes_value:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "Say which value of the outcome means yes. Ask the person if you are not sure.")
        if p.column in p.known_by_then:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "The outcome itself cannot be one of the columns known beforehand.")
        yes, no = context.words(p.yes_value), [context.words(v) for v in dict.fromkeys(p.no_values)]
        prediction = PredictionContract(task="binary" if p.kind == "yes_no" else "regression", prediction_unit=p.one_prediction_is_for, target_column=p.column,  # type: ignore[arg-type]
                                        positive_label=yes if p.kind == "yes_no" else None, negative_labels=[v for v in no if v != yes] if p.kind == "yes_no" else [], prediction_time_column=p.made_on,
                                        feature_columns=list(dict.fromkeys(p.known_by_then)), group_column=p.keep_together)
    usual = RunSetup.model_fields["budget"].get_default(call_default_factory=True)
    setup = RunSetup(
        dataset_version_id=version["id"], prediction_contract=prediction, plan_revision_id=revision["id"] if revision else None, baseline_run_id=baseline,
        data_contract=DataContract(event_id_column=form.event_id, order_column=form.order_of_events, date_order={d.column: d.order for d in form.dates}),
        budget=usual.model_copy(update={f: min(getattr(usual, f), getattr(budget, f)) for f in type(usual).model_fields}))
    return propose(context, "start_run", setup)


def propose_command(context: Context, form: ProposeCommand) -> dict[str, Any]:
    with tx() as conn:
        run = run_row(conn, context, form.run)
    return propose(context, "run_command", RunCommand(run_id=run["id"], action="cancel" if form.action == "stop" else form.action, expected_revision=run["revision"]))


# --- changing a workflow -----------------------------------------------------------------------

LINE = ("inspect", "standardize", "deduplicate", "missing")  # each hands a table to the next
NEEDS_TABLE = {"explore": "insights", "segment": "segments", "train": "model"}


def _stage(graph: Graph, kind: str) -> GraphNode | None:
    return next((n for n in graph.nodes if kind in (n.id, n.kind)), None)


def _last_table(graph: Graph) -> str:
    return max((n.id for n in graph.nodes if n.kind in LINE), key=lambda i: len(ancestors(graph, i)))


def add(graph: Graph, kind: str) -> Graph:
    if _stage(graph, kind):
        raise LunaError(ErrorCode.CONFLICT, f"“{REGISTRY[kind].title}” is already part of this workflow.")
    node, edges = GraphNode(id=kind, kind=kind), list(graph.edges)
    if kind in LINE:
        before = max((n for n in graph.nodes if n.kind in LINE and LINE.index(n.kind) < LINE.index(kind)), key=lambda n: LINE.index(n.kind)).id
        moved = [e for e in edges if e.source == before and e.source_port == "table" and graph.node(e.target).kind != "profile"]
        edges = [e for e in edges if e not in moved] + [e.model_copy(update={"source": kind}) for e in moved]
        edges.append(GraphEdge(source=before, source_port="table", target=kind, target_port="table"))
    elif kind in NEEDS_TABLE or kind == "export":
        if kind == "export":
            model = _stage(graph, "train")
            if model is None:
                raise LunaError(ErrorCode.CONFLICT, "Exporting needs a “Train and compare” stage. Add that first.")
            edges.append(GraphEdge(source=model.id, source_port="model", target=kind, target_port="model"))
        else:
            edges.append(GraphEdge(source=_last_table(graph), source_port="table", target=kind, target_port="table"))
        if publish := _stage(graph, "publish"):
            edges.append(GraphEdge(source=kind, source_port="bundle" if kind == "export" else NEEDS_TABLE[kind], target=publish.id, target_port="evidence"))
    else:
        raise LunaError(ErrorCode.CONFLICT, f"“{REGISTRY[kind].title}” is always part of a workflow.")
    return graph.model_copy(update={"nodes": [*graph.nodes, node], "edges": edges})


def remove(graph: Graph, stage: str) -> Graph:
    """Take a stage out. A stage that hands on a table is bypassed; anything else goes with what depends on it."""
    node = _stage(graph, stage)
    if node is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This workflow has no such stage.")
    if node.kind in ("inspect", "profile", "publish"):
        raise LunaError(ErrorCode.CONFLICT, f"“{REGISTRY[node.kind].title}” is always part of a workflow.")
    gone, edges = {node.id}, list(graph.edges)
    if node.kind in LINE:
        source = next((e for e in edges if e.target == node.id), None)
        if source:
            edges = [e.model_copy(update={"source": source.source, "source_port": source.source_port}) if e.source == node.id else e for e in edges]
    else:
        gone |= {n.id for n in graph.nodes if node.id in ancestors(graph, n.id) and n.kind != "publish"}
    edges = list({(e.source, e.source_port, e.target, e.target_port): e for e in edges if not {e.source, e.target} & gone}.values())
    return graph.model_copy(update={"nodes": [n for n in graph.nodes if n.id not in gone], "edges": edges})


def change(graph: Graph, item: Change) -> Graph:
    if item.stage not in REGISTRY and not (item.action != "add" and _stage(graph, item.stage)):
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"The stages are: {', '.join(REGISTRY)}.")
    if item.action == "remove":
        return remove(graph, item.stage)
    if item.action == "add":
        graph = add(graph, item.stage)
    node = _stage(graph, item.stage)
    if node is None:
        raise LunaError(ErrorCode.NOT_FOUND, f"This workflow has no “{REGISTRY[item.stage].title}” stage. Use add first.")
    allowed = REGISTRY[node.kind].params_model.model_fields
    if unknown := [s.name for s in item.settings if s.name not in allowed]:
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"“{REGISTRY[node.kind].title}” has no setting {', '.join(unknown)[:200]}. It has: {', '.join(allowed)}.")
    changed = node.model_copy(update={"params": node.params | {s.name: s.value for s in item.settings}})
    return graph.model_copy(update={"nodes": [changed if n.id == node.id else n for n in graph.nodes]})


def propose_workflow(context: Context, form: ProposeWorkflow) -> dict[str, Any]:
    with tx() as conn:
        kind, found = context.find(conn, form.start_from, "run", "workflow")
        columns = None
        if kind == "run":
            run = run_row(conn, context, form.start_from)
            graph = conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s", (run["plan_revision_id"], context.tenant_id)).fetchone()["graph"]
            columns = (dataset_version(conn, context.tenant_id, run["dataset_version_id"])["inspection"] or {}).get("columns")
        else:
            graph = one(conn.execute("SELECT draft_graph FROM workflow_templates WHERE id = %s AND tenant_id = %s", (found, context.tenant_id)).fetchone(), "workflow")["draft_graph"]
        policy = tenant_policy(conn, context.tenant_id)
    changed = Graph.model_validate(graph)
    for item in form.changes:
        changed = change(changed, item)
    checked = compile_graph(changed, CompileContext(policy=policy, columns=columns))
    blocking = [d for d in checked.diagnostics if d.severity == "error" and d.code not in ("NO_PREDICTION_CONTRACT", "GROUP_REQUIRED")]
    if blocking:
        raise_invalid(checked.model_copy(update={"diagnostics": blocking}))
    return propose(context, "save_workflow", WorkflowDraft(name=form.name.strip() or "Untitled", graph=place(changed)))


register(Ability("propose_run", "Suggest a new analysis of a dataset, with everything filled in. The person confirms it with a button. "
                 "Look at describe_data first. Ask the person about anything you do not know instead of guessing.", ProposeRun, propose_run,
                 lambda c, f: f"Prepared an analysis of {name_of(c, f.data)}", EDIT))
register(Ability("propose_run_command", "Suggest pausing, resuming or stopping a run. The person confirms it with a button.", ProposeCommand, propose_command,
                 lambda c, f: f"Prepared to {f.action} the run of {name_of(c, f.run)}", EDIT))
register(Ability("propose_workflow", "Suggest a changed copy of the stages of a run or workflow, to save as a draft. The person confirms it with a button. "
                 "explain_decision shows the current stages and settings.", ProposeWorkflow, propose_workflow, lambda c, f: "Prepared a changed workflow", EDIT))
