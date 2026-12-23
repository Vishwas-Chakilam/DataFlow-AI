"""Model studio routes: what a dataset supports, and training the models a person chose."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from luna_domain.algorithms import CATALOG
from luna_domain.views import ModelView
from luna_platform import studio
from luna_platform.db import tx
from luna_platform.reads import explain_model

from . import schemas as s
from .auth import EDIT, Current, require

router = APIRouter(prefix="/api/v1")


@router.get("/algorithms")
def list_algorithms(_: Current) -> list[s.AlgorithmView]:
    """Every kind of model on offer, simplest first."""
    ranked = sorted(CATALOG.values(), key=lambda a: a.rank)
    return [s.AlgorithmView(key=a.key, name=a.name, technical_names=a.technical, how_it_works=a.how, good_for=a.good, limits=a.limits, deep_learning=a.deep) for a in ranked]


@router.get("/dataset-versions/{version_id}/model-ideas")
def get_model_ideas(version_id: UUID, principal: Current) -> studio.IdeasState:
    with tx() as conn:
        return studio.ideas_state(conn, principal.tenant_id, version_id)


@router.post("/dataset-versions/{version_id}/model-ideas", status_code=202)
def find_model_ideas(version_id: UUID, principal: Current) -> studio.IdeasState:
    """Start working out what the dataset supports, or try again after a failure."""
    require(principal, *EDIT)
    with tx() as conn:
        return studio.suggest_models(conn, principal.tenant_id, version_id)


@router.post("/model-runs", status_code=202)
def train_models(body: studio.TrainingRequest, principal: Current) -> s.RunAccepted:
    require(principal, *EDIT)
    with tx() as conn:
        return s.RunAccepted(**studio.start_training(conn, principal.tenant_id, principal.user_id, body))


@router.get("/runs/{run_id}/model")
def get_model(run_id: UUID, principal: Current, recipe: Annotated[str | None, Query(max_length=40)] = None) -> ModelView | None:
    return explain_model(principal, run_id, recipe)
