"""Combining files: suggestions, preview, creation, and what a combined file was made from."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from luna_domain.contracts import Strict
from luna_domain.joins import JoinPreview, JoinRecipe, JoinSuggestions
from luna_platform import joins
from luna_platform.db import tx

from .auth import Current
from .queries import dataset_version, one

router = APIRouter(prefix="/api/v1")


class JoinPreviewCreate(Strict):
    recipe: JoinRecipe


class JoinCreate(Strict):
    preview_id: UUID = Field(description="A finished preview. Exactly what it showed is made; asking again returns the same job.")
    name: str | None = Field(None, max_length=200, description="Needed for a new combined file, ignored when rebuilding one")
    accept_repeats: bool = Field(False, description="Required when the preview says rows would be repeated")


class JoinJobView(BaseModel):
    id: UUID
    project_id: UUID
    kind: Literal["suggest", "preview", "build"]
    status: Literal["queued", "done", "failed"]
    recipe: JoinRecipe | None
    suggestions: JoinSuggestions | None = None
    preview: JoinPreview | None = Field(None, description="What was counted, for a preview and for a build")
    has_sample: bool = Field(description="Example rows can be read by people with raw-data access")
    rebuilds_dataset_id: UUID | None
    output_version_id: UUID | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class JoinSampleView(BaseModel):
    columns: list[str]
    rows: list[list[str]]


class CombinedSource(BaseModel):
    dataset_version_id: UUID
    name: str
    number: int
    newer_number: int | None = Field(description="The newest ready version of this file, if it is newer than the one used")


class CombinedFile(BaseModel):
    dataset_version_id: UUID
    newest: bool
    sources: list[CombinedSource]
    recipe: JoinRecipe
    result: JoinPreview


class CombineProgress(BaseModel):
    id: UUID
    status: Literal["queued", "failed"]
    name: str | None
    error_message: str | None
    created_at: datetime


class ProjectJoins(BaseModel):
    combined: list[CombinedFile]
    building: list[CombineProgress]


class DerivedVersion(BaseModel):
    dataset_version_id: UUID
    name: str
    number: int


def _job(principal: Any, job_id: UUID) -> JoinJobView:
    row = joins.join_job(principal, job_id)
    result = row.pop("result")
    return JoinJobView(**row, rebuilds_dataset_id=row["target_dataset_id"], **{"suggestions" if row["kind"] == "suggest" else "preview": result})


@router.post("/projects/{project_id}/joins/suggestions", status_code=202)
def suggest(project_id: UUID, principal: Current) -> JoinJobView:
    return _job(principal, joins.suggest_joins(principal, project_id))


@router.post("/projects/{project_id}/joins/preview", status_code=202)
def preview(project_id: UUID, body: JoinPreviewCreate, principal: Current) -> JoinJobView:
    return _job(principal, joins.preview_join(principal, project_id, body.recipe))


@router.post("/joins", status_code=202)
def create(body: JoinCreate, principal: Current) -> JoinJobView:
    return _job(principal, joins.create_join(principal, body.preview_id, body.name, body.accept_repeats))


@router.get("/joins/{job_id}")
def read(job_id: UUID, principal: Current) -> JoinJobView:
    return _job(principal, job_id)


@router.get("/joins/{job_id}/sample")
def sample(job_id: UUID, principal: Current) -> JoinSampleView:
    return JoinSampleView(**joins.join_sample(principal, job_id))


@router.get("/projects/{project_id}/joins")
def of_project(project_id: UUID, principal: Current) -> ProjectJoins:
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, principal.tenant_id)).fetchone(), "project")
    return ProjectJoins(**joins.project_joins(principal, project_id))


@router.post("/dataset-versions/{version_id}/rebuild-preview", status_code=202)
def rebuild_preview(version_id: UUID, principal: Current) -> JoinJobView:
    """Preview the recipe of a combined file on the newest versions of the files it was made from."""
    return _job(principal, joins.refresh_join(principal, version_id))


@router.get("/dataset-versions/{version_id}/combined")
def combined_from(version_id: UUID, principal: Current) -> list[DerivedVersion]:
    """The files that would be deleted together with this one."""
    with tx() as conn:
        dataset_version(conn, principal.tenant_id, version_id)
        return [DerivedVersion(**r) for r in joins.derived_versions(conn, principal.tenant_id, version_id)]
