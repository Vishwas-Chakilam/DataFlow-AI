"""First questions worth asking, made from the columns and results that are really there."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from luna_domain.assistant import Focus
from luna_domain.contracts import PredictionContract, Strict
from luna_domain.views import ProfileView

from .db import Row, tx
from .identity import Principal
from .reads import RUN_LIST, read_view

MOST = 5


class Suggestion(Strict):
    text: str
    focus: Focus


def _from_run(principal: Principal, run: Row) -> list[str]:
    profile = read_view(principal, run["id"], "profile", ProfileView)
    if profile is None:
        return []
    usable = [c for c in profile.columns if c.sensitivity == "none" and c.null_count < profile.row_count]
    amounts = [c.name for c in usable if c.logical_type in ("number", "integer") and c.distinct_count > 10]
    dates = [c.name for c in usable if c.logical_type in ("date", "datetime")]
    groups = [c.name for c in sorted(usable, key=lambda c: c.distinct_count) if c.logical_type == "category" and 2 <= c.distinct_count <= 30]
    contract = PredictionContract.model_validate(run["prediction_contract"]) if run["prediction_contract"] else None
    # A declared unit marks the amount people care about; the outcome is asked about in its own question.
    amounts.sort(key=lambda c: c not in run["data_contract"].get("units", {}))
    groups = [g for g in groups if contract is None or g != contract.target_column]
    file, asked = run["dataset_name"], []
    if amounts and dates:
        asked.append(f"How did {amounts[0]} change from month to month in {file}?")
    if amounts and groups:
        asked.append(f"Which {groups[0]} has the highest average {amounts[0]}?")
    elif groups:
        asked.append(f"How are the rows of {file} spread over {groups[0]}?")
    if contract and contract.target_column:
        asked.append(f"How well can {contract.target_column} be predicted, and what is that based on?")
    if any(c.null_count for c in profile.columns):
        gaps = max(profile.columns, key=lambda c: c.null_count)
        asked.append(f"Is it a problem that {gaps.name} has missing values?")
    asked.append(f"What did you clean up in {file}, and why?")
    if run["baseline_run_id"]:
        asked.insert(0, f"What changed in {file} since the earlier run?")
    return asked


def suggestions(principal: Principal, project_id: UUID | str, focus: Focus | None = None) -> list[Suggestion]:
    focus = focus or Focus()
    with tx() as conn:
        def runs(where: str, *values: Any) -> list[Row]:
            return conn.execute(RUN_LIST + f" WHERE r.tenant_id = %s AND r.project_id = %s AND r.purged_at IS NULL AND r.status IN ('completed','completed_partial') {where}"
                                " ORDER BY r.created_at DESC LIMIT 2", (principal.tenant_id, project_id, *values)).fetchall()

        finished = runs("AND r.id = %s", focus.run_id) if focus.run_id else runs("AND r.dataset_version_id = %s", focus.dataset_version_id) if focus.dataset_version_id else runs("")
        fresh = conn.execute(
            """SELECT v.id, d.name FROM dataset_versions v JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id
                WHERE v.tenant_id = %s AND d.project_id = %s AND v.status = 'ready' AND (%s::uuid IS NULL OR v.id = %s)
                  AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.dataset_version_id = v.id) ORDER BY v.created_at DESC LIMIT 2""",
            (principal.tenant_id, project_id, focus.dataset_version_id, focus.dataset_version_id)).fetchall() if not focus.run_id else []
    found: list[Suggestion] = []
    for version in fresh:
        about = Focus(dataset_version_id=version["id"])
        found += [Suggestion(text=f"What is in {version['name']}?", focus=about), Suggestion(text=f"Set up a first analysis of {version['name']}.", focus=about)]
    for run in finished:
        found += [Suggestion(text=text, focus=Focus(run_id=run["id"])) for text in _from_run(principal, run)]
    return found[:MOST]
