"""Which models a dataset supports, and training the chosen ones.

The web API and Luna's abilities call the same functions: suggest_models and start_training here, explain_model in reads.
Each expects the caller to have checked that the person may do it.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from luna_domain.algorithms import ALGORITHMS, Algorithm
from luna_domain.contracts import Budget, DataContract, Policy, PredictionContract, Strict, TaskType, label_key
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import Graph, GraphEdge, GraphNode
from luna_domain.views import ModelIdea, ModelIdeas

from .db import Row, audit, enqueue
from .runs import dataset_version, one, start_run, tenant_policy

TOPIC = "suggest_models"
WORSE = 3.0  # how much more the mistake a person calls worse counts
STUDIO_SECONDS = 1800


class TrainingRequest(Strict):
    """Everything a person decides. The rest comes from the idea."""

    dataset_version_id: UUID
    idea_id: str = Field(min_length=1, max_length=40)
    algorithms: list[Algorithm] = Field(min_length=1, max_length=len(ALGORITHMS), description="One or several. Each becomes its own model.")
    look_for: str | None = Field(None, max_length=120, description="Yes/no goals: the answer to look for, one of the idea's answers")
    worse_mistake: Literal["missed", "false_alarm", "same"] = Field("same", description="Yes/no goals. The worse one counts three times as much")
    periods_ahead: int | None = Field(None, ge=1, le=366, description="Forecasts: how far to look ahead")
    leave_out: list[str] = Field(default_factory=list, max_length=500, description="Fields the models must not use")
    request_key: UUID | None = Field(None, description="Repeat-safe key: the same key returns the same run.")


class _Run(Strict):
    """What start_run needs to know."""

    dataset_version_id: UUID
    data_contract: DataContract = Field(default_factory=DataContract)
    prediction_contract: PredictionContract | None
    plan_revision_id: None = None
    budget: Budget
    baseline_run_id: None = None
    skills: None = None
    request_key: UUID | None


class IdeasState(Strict):
    status: Literal["not_started", "working", "done", "failed"]
    message: str | None = Field(None, description="Why it failed")
    ideas: ModelIdeas | None = None


def request_ideas(conn: Any, tenant: str, version_id: UUID | str) -> None:
    """Queue the job that works out the ideas, unless it is running or finished."""
    row = conn.execute(
        """INSERT INTO model_ideas (dataset_version_id, tenant_id) VALUES (%s, %s)
           ON CONFLICT (dataset_version_id) DO UPDATE SET status = 'working', attempt = model_ideas.attempt + 1, error_message = NULL,
             requested_at = now(), finished_at = NULL WHERE model_ideas.status = 'failed' RETURNING attempt""", (version_id, tenant)).fetchone()
    if row:
        enqueue(conn, tenant, TOPIC, f"{version_id}:{row['attempt']}")


def ideas_state(conn: Any, tenant: str, version_id: UUID) -> IdeasState:
    version = dataset_version(conn, tenant, version_id)
    row = conn.execute("SELECT status, result, error_message FROM model_ideas WHERE dataset_version_id = %s AND tenant_id = %s", (version_id, tenant)).fetchone()
    if row is None or version["status"] != "ready":
        return IdeasState(status="not_started")
    return IdeasState(status=row["status"], message=row["error_message"], ideas=ModelIdeas.model_validate(row["result"]) if row["result"] else None)


def suggest_models(conn: Any, tenant: str, version_id: UUID) -> IdeasState:
    """What this dataset supports. Starts working it out if nobody has yet; ask again while it says "working"."""
    version = dataset_version(conn, tenant, version_id)
    if version["status"] != "ready":
        raise LunaError(ErrorCode.CONFLICT, "This dataset is not ready yet.")
    if not tenant_policy(conn, tenant).allow_profiling:
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow data analysis.")
    conn.execute("SELECT 1 FROM dataset_versions WHERE id = %s FOR SHARE", (version_id,))  # waits for a deletion
    request_ideas(conn, tenant, version_id)
    return ideas_state(conn, tenant, version_id)


def contract_for(idea: ModelIdea, body: TrainingRequest) -> PredictionContract:
    """The idea's own setup with the person's answers filled in."""
    changes: dict[str, Any] = {}
    contract = idea.contract

    def refuse(field: str, message: str) -> LunaError:
        return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": field, "message": message}]})

    if idea.readiness == "not_ready":
        raise LunaError(ErrorCode.CONFLICT, "This data cannot support that goal yet: " + " ".join(idea.concerns))
    unsuitable = [a for a in body.algorithms if a not in idea.algorithms]
    if unsuitable:
        raise refuse("algorithms", "Some chosen models do not suit this goal or this amount of data.")
    if contract.task is TaskType.BINARY:
        if body.look_for is not None:
            match = next((a for a in idea.answers if label_key(a) == label_key(body.look_for)), None)
            if match is None:
                raise refuse("look_for", "Choose one of the answers in the data.")
            changes["positive_label"] = match
            if contract.negative_labels:
                changes["negative_labels"] = [a for a in idea.answers if a != match]
        changes |= {"cost_false_negative": WORSE if body.worse_mistake == "missed" else 1.0, "cost_false_positive": WORSE if body.worse_mistake == "false_alarm" else 1.0}
    if contract.task is TaskType.FORECAST:
        changes["periods_ahead"] = body.periods_ahead or contract.periods_ahead
    elif body.leave_out:
        used = [f for f in contract.feature_columns if f not in set(body.leave_out)]
        if not used:
            raise refuse("leave_out", "Keep at least one field for the models to learn from.")
        changes["feature_columns"] = used  # a date left out here still decides which records are held out
    return PredictionContract.model_validate(contract.model_dump() | changes)


def studio_graph(contract: PredictionContract, algorithms: list[str], policy: Policy) -> Graph:
    """Clean, train and package: every stage a chosen-model run needs, and nothing else."""
    split = "time" if contract.prediction_time_column else "group" if contract.group_column else "random"
    smallest = max(10, policy.min_group_size)
    params: dict[str, dict[str, Any]] = {
        "missing": {"max_missing_fraction": policy.max_missing_fraction}, "explore": {"min_group_size": smallest},
        "train": {"candidates": algorithms, "split": split}, "publish": {"include_cleaned_dataset": policy.allow_cleaned_export},
    }
    kinds = ["inspect", "profile", "standardize", "deduplicate", "missing", "explore", "train", *(["export"] if policy.allow_model_export else []), "publish"]
    links = [
        ("inspect", "table", "profile", "table"), ("inspect", "table", "standardize", "table"), ("standardize", "table", "deduplicate", "table"),
        ("deduplicate", "table", "missing", "table"), ("deduplicate", "table", "explore", "table"), ("missing", "table", "train", "table"),
        ("train", "model", "export", "model"), ("profile", "profile", "publish", "evidence"), ("missing", "table", "publish", "evidence"),
        ("explore", "insights", "publish", "evidence"), ("export", "bundle", "publish", "evidence"),
    ]
    if not policy.allow_model_export:
        links = [x for x in links if "export" not in (x[0], x[2])] + [("train", "model", "publish", "evidence")]
    return Graph(nodes=[GraphNode(id=k, kind=k, params=params.get(k, {})) for k in kinds],
                 edges=[GraphEdge(source=a, source_port=b, target=c, target_port=d) for a, b, c, d in links])


def repeated_graph(conn: Any, run: Row, contract: PredictionContract) -> Graph:
    """The workflow of an earlier run with chosen models, made again so that it follows today's policy."""
    graph = conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s", (run["plan_revision_id"], run["tenant_id"])).fetchone()["graph"]
    chosen = next(n for n in Graph.model_validate(graph).nodes if n.kind == "train").params["candidates"]
    return studio_graph(contract, chosen, tenant_policy(conn, run["tenant_id"]))


def chosen_goal(conn: Any, tenant: str, body: TrainingRequest) -> tuple[ModelIdea, PredictionContract]:
    """The goal a person picked, with their answers. Raises when the data or the answers cannot support it."""
    row = one(conn.execute("SELECT result FROM model_ideas WHERE dataset_version_id = %s AND tenant_id = %s AND status = 'done'",
                           (body.dataset_version_id, tenant)).fetchone(), "list of possible models")
    idea = next((i for i in ModelIdeas.model_validate(row["result"]).ideas if i.id == body.idea_id), None)
    if idea is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This goal was not found for the dataset.")
    return idea, contract_for(idea, body)


def start_training(conn: Any, tenant: str, user_id: str, body: TrainingRequest) -> Row:
    """Train the chosen models in one run. Returns its id and status."""
    idea, contract = chosen_goal(conn, tenant, body)
    policy = tenant_policy(conn, tenant)
    chosen = list(dict.fromkeys(body.algorithms))
    budget = policy.max_budget.model_copy(update={"max_seconds": min(STUDIO_SECONDS, policy.max_budget.max_seconds)})
    run = start_run(conn, tenant, user_id, _Run(dataset_version_id=body.dataset_version_id, prediction_contract=contract, budget=budget, request_key=body.request_key),
                    built=studio_graph(contract, chosen, policy))
    if run["status"] == "pending":
        audit(conn, tenant, user_id, "models.train", "run", run["id"], {"idea": idea.id, "task": contract.task, "algorithms": chosen})
    return run
