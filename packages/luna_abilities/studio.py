"""Models: which ones a dataset supports, and suggesting to train some of them."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import Field

from luna_domain.algorithms import CATALOG, Algorithm
from luna_domain.assistant import Source
from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.views import ModelIdea
from luna_platform import studio
from luna_platform.db import tx
from luna_platform.identity import EDIT
from luna_platform.runs import dataset_version

from .propose import propose
from .read import label, name_of
from .registry import Ability, Context, register

_QUOTED = re.compile("“([^”]*)”")
_COUNT = re.compile(r"appears only [\d,]+ times")


class SuggestModels(Strict):
    data: str = Field(max_length=40, description="A data: name from list_data")


class ProposeTraining(Strict):
    data: str = Field(max_length=40, description="A data: name from list_data")
    goal: str = Field(max_length=40, description="The goal's name from suggest_models")
    models: list[Algorithm] = Field(min_length=1, max_length=len(CATALOG), description="One or several model keys that suggest_models lists for this goal")
    look_for: str | None = Field(None, max_length=120, description="yes/no goals: the answer to look for, as suggest_models wrote it")
    worse_mistake: Literal["missed", "false_alarm", "same"] = Field("same", description="yes/no goals: which mistake is worse for the person. Ask them if it matters")
    periods_ahead: int | None = Field(None, ge=1, le=366, description="Forecasts: how far to look ahead")
    leave_out: list[str] = Field(default_factory=list, max_length=200, description="Columns the person does not want used, or that are only known afterwards")


def _goal(context: Context, idea: ModelIdea, data_id: str) -> dict[str, Any]:
    """Sentences about a goal may quote answers from the data, so those are replaced. Ranges and averages of a column are not sent."""
    quoted = [word for text in (idea.title, *idea.concerns) for word in _QUOTED.findall(text)]
    names = context.categories([*idea.answers, *quoted], data_id)

    def safe(text: str) -> str:
        return _COUNT.sub("appears too few times", _QUOTED.sub(lambda m: names[m.group(1)], text))

    return {
        "goal": idea.id, "is": safe(idea.title), "kind": idea.task, "predicts": idea.target, "ready": idea.readiness, "risks": [safe(c) for c in idea.concerns],
        "answers": [names[a] for a in idea.answers], "columns_used": idea.fields_used[:40],
        "models": [{"key": a, "name": CATALOG[a].name, "good_for": CATALOG[a].good, "deep_learning": CATALOG[a].deep} for a in idea.algorithms],
    }


def suggest_models(context: Context, form: SuggestModels) -> dict[str, Any]:
    with tx() as conn:
        _, data_id = context.find(conn, form.data, "data")
        version = dataset_version(conn, context.tenant_id, data_id)
        may_start = context.principal.role in EDIT
        state = studio.suggest_models(conn, context.tenant_id, version["id"]) if may_start else studio.ideas_state(conn, context.tenant_id, version["id"])
    context.used(Source(kind="dataset", id=version["id"], label=label(version), detail="Possible models"), version["id"])
    if state.ideas is None:
        waiting = {"working": "The columns are being measured now. Ask again in a moment.", "not_started": "Nobody has checked this data yet. Someone who may start analyses can open the Models page."}
        return {"status": state.status, "nothing": waiting.get(state.status) or state.message or "This could not be worked out."}
    return {"goals": [_goal(context, idea, data_id) for idea in state.ideas.ideas], "nothing_fits": state.ideas.nothing_fits}


def propose_training(context: Context, form: ProposeTraining) -> dict[str, Any]:
    with tx() as conn:
        _, data_id = context.find(conn, form.data, "data")
        version = dataset_version(conn, context.tenant_id, data_id)
    context.used(Source(kind="dataset", id=version["id"], label=label(version), detail="Possible models"), version["id"])  # so the card goes when the data is deleted
    columns = (version["inspection"] or {}).get("columns", [])
    unknown = sorted(set(form.leave_out) - set(columns))
    if unknown:
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"These are not columns of this dataset: {', '.join(unknown)[:300]}. Use the exact names from suggest_models.")
    return propose(context, "train_models", studio.TrainingRequest(
        dataset_version_id=data_id, idea_id=form.goal, algorithms=form.models, look_for=context.words(form.look_for), worse_mistake=form.worse_mistake,  # type: ignore[arg-type]
        periods_ahead=form.periods_ahead, leave_out=form.leave_out))


register(Ability("suggest_models", "Which machine learning models a dataset supports, worked out from its columns: what each could predict, which models suit it, and what is risky. "
                 "Use it when the person asks what can be predicted, forecast or grouped.", SuggestModels, suggest_models, lambda c, f: f"Checked which models fit {name_of(c, f.data)}"))
register(Ability("propose_training", "Suggest training one or several models for a goal from suggest_models. The person confirms it with a button. "
                 "Use suggest_models first, and let the person choose the goal when there are several.", ProposeTraining, propose_training,
                 lambda c, f: f"Prepared training for {name_of(c, f.data)}", EDIT))
