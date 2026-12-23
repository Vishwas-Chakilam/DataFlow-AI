"""Looking at what is already there: datasets, runs and their results."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from luna_domain.assistant import Source, reference
from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.views import MissingnessView, ModelView, ProfileView, SegmentsView, SummaryView
from luna_platform.db import Row, tx
from luna_platform.reads import RUN_LIST, read_cleaning, read_comparison, read_insights, read_view, run_view
from luna_platform.runs import dataset_version, tenant_policy

from . import project, work
from .registry import Ability, Context, register

Part = Literal["overview", "columns", "cleaning", "missing_values", "patterns", "model", "segments", "changes"]
SPOKEN = {"overview": "summary", "columns": "column report", "cleaning": "cleaning report", "missing_values": "quality report", "patterns": "charts", "model": "model report",
          "segments": "groups", "changes": "comparison with the earlier run"}


class Nothing(Strict):
    pass


class Item(Strict):
    item: str = Field(max_length=40, description="A data: or run: name from list_data")


class Results(Strict):
    run: str = Field(max_length=40, description="A run: name from list_data")
    part: Part


class Explain(Strict):
    run: str = Field(max_length=40, description="A run: name from list_data")
    about: str | None = Field(None, max_length=300, description="A stage, column or rule. Leave out for the whole plan")


def run_row(conn: Any, context: Context, name: str) -> Row:
    _, run_id = context.find(conn, name, "run")
    return conn.execute(RUN_LIST + " WHERE r.id = %s AND r.tenant_id = %s", (run_id, context.tenant_id)).fetchone()


def label(row: Row) -> str:
    return f"{row['dataset_name']}, version {row['dataset_version'] if 'dataset_version' in row else row['number']}"


def name_of(context: Context, item: str) -> str:
    """For the step a person sees. A wrong name is reported when the ability runs."""
    try:
        with tx() as conn:
            kind, found = context.find(conn, item, "data", "run")
            return run_row(conn, context, item)["dataset_name"] if kind == "run" else dataset_version(conn, context.tenant_id, found)["dataset_name"]
    except LunaError:
        return "a dataset"


def cite_run(context: Context, row: Row, detail: str | None = None) -> None:
    context.used(Source(kind="run", id=row["id"], run_id=row["id"], label=label(row), detail=detail), row["dataset_version_id"])


def list_data(context: Context, _form: Nothing) -> dict[str, Any]:
    with tx() as conn:
        data = conn.execute("SELECT v.id, v.number, v.status, v.created_at, d.name AS dataset_name, v.inspection FROM dataset_versions v JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id"
                            " WHERE v.tenant_id = %s AND d.project_id = %s AND v.status <> 'deleted' ORDER BY v.created_at DESC LIMIT 30", (context.tenant_id, context.project_id)).fetchall()
        runs = conn.execute(RUN_LIST + " WHERE r.tenant_id = %s AND r.project_id = %s AND r.purged_at IS NULL ORDER BY r.created_at DESC LIMIT 30", (context.tenant_id, context.project_id)).fetchall()
    return {
        "datasets": [{"name": reference("data", r["id"]), "file": r["dataset_name"], "version": r["number"], "status": r["status"], "columns": len((r["inspection"] or {}).get("columns", []))} for r in data],
        "runs": [{"name": reference("run", r["id"]), "file": r["dataset_name"], "of": reference("data", r["dataset_version_id"]), "status": r["status"], "started": f"{r['created_at']:%Y-%m-%d}",
                  "goal": "predict" if r["has_prediction_contract"] else "describe"} for r in runs],
    }


def describe_data(context: Context, form: Item) -> dict[str, Any]:
    with tx() as conn:
        kind, found = context.find(conn, form.item, "data", "run")
        smallest = tenant_policy(conn, context.tenant_id).min_group_size
        run = run_row(conn, context, form.item) if kind == "run" else None
        version = dataset_version(conn, context.tenant_id, run["dataset_version_id"] if run else found)
    if run and (view := read_view(context.principal, run["id"], "profile", ProfileView)):
        cite_run(context, run, "Columns")
        return project.profile(context, view, str(run["dataset_version_id"]), smallest)
    described = work.on_table(context, version, run, None)
    context.used(Source(kind="dataset", id=version["id"], label=label(version)), version["id"])
    return described


def read_results(context: Context, form: Results) -> dict[str, Any]:
    with tx() as conn:
        run = run_row(conn, context, form.run)
        smallest = tenant_policy(conn, context.tenant_id).min_group_size
    who, run_id, dataset = context.principal, run["id"], str(run["dataset_version_id"])
    found: Any = None
    if form.part == "overview" and (view := read_view(who, run_id, "summary", SummaryView)):
        found = project.summary(view, smallest)
    elif form.part == "columns" and (columns := read_view(who, run_id, "profile", ProfileView)):
        found = project.profile(context, columns, dataset, smallest)
    elif form.part == "cleaning" and (cleaned := read_cleaning(who, run_id)):
        found = {"stages": project.cleaning(cleaned, smallest)}
    elif form.part == "missing_values" and (gaps := read_view(who, run_id, "missingness", MissingnessView)):
        found = project.missingness(context, gaps, dataset, smallest)
    elif form.part == "patterns" and (charts := read_insights(who, run_id)):
        found = project.insights(context, charts, dataset, smallest)
    elif form.part == "model" and (report := read_view(who, run_id, "model_report", ModelView)):
        found = project.model(context, report, dataset, smallest)
    elif form.part == "segments" and (groups := read_view(who, run_id, "segments", SegmentsView)):
        found = project.segments(context, groups, dataset, smallest)
    elif form.part == "changes" and (changes := read_comparison(who, run_id)):
        found = project.comparison(changes, read_view(who, run["baseline_run_id"], "missingness", MissingnessView), read_view(who, run_id, "missingness", MissingnessView), smallest)
    if found is None:
        return {"status": run["status"], "nothing": f"This run has no {SPOKEN[form.part]}. It may still be running, or this step was not part of it."}
    cite_run(context, run, SPOKEN[form.part].capitalize())
    return {"status": run["status"]} | found


def explain_decision(context: Context, form: Explain) -> dict[str, Any]:
    with tx() as conn:
        run = run_row(conn, context, form.run)
        full = run_view(conn, context.principal, run["id"])
        version = dataset_version(conn, context.tenant_id, run["dataset_version_id"])
        smallest = tenant_policy(conn, context.tenant_id).min_group_size
    if version["status"] != "ready":
        raise LunaError(ErrorCode.NOT_FOUND, "The dataset of this run is no longer available.")
    cite_run(context, run, "Plan and decisions")
    return project.plan(full, version["inspection"]["columns"], smallest, form.about)


register(Ability("list_data", "List the datasets and runs in this project with their short names. Start here when you do not know a name.", Nothing, list_data,
                 lambda _c, _f: "Looked at what is in this project"))
register(Ability("describe_data", "Column names and types of a dataset or run, with gaps and common values when a run has measured them. Use it before ask_data.", Item, describe_data,
                 lambda c, f: f"Read the columns of {name_of(c, f.item)}"))
register(Ability("read_results", "Read one part of a finished run.", Results, read_results, lambda c, f: f"Read the {SPOKEN[f.part]} of {name_of(c, f.run)}"))
register(Ability("explain_decision", "Why a run did something: its stages, decisions and the rule behind each.", Explain, explain_decision,
                 lambda c, f: f"Read why Luna planned {name_of(c, f.run)} this way" if not f.about else f"Read the decisions about {f.about[:60]}"))
