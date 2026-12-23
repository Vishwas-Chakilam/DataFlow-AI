"""Answering a new question about data, with a table and chart for the person."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb
from pydantic import Field

from luna_domain.assistant import Source
from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.questions import Answer, Filter, Group, Measure, Question
from luna_platform.conversations import emit
from luna_platform.db import tx
from luna_platform.runs import dataset_version

from . import work
from .read import label, name_of, run_row
from .registry import Ability, Context, register

MODEL_ROWS = 40


class AskData(Strict):
    item: str = Field(max_length=40, description="A data: or run: name. Prefer a finished run, because its data is cleaned")
    measures: list[Measure] = Field(min_length=1, max_length=4)
    group_by: list[Group] = Field(default_factory=list, max_length=2)
    filters: list[Filter] = Field(default_factory=list, max_length=8)
    order: str = Field("largest", pattern="^(largest|smallest|group)$")
    limit: int = Field(20, ge=1, le=200)


def for_model(context: Context, answer: Answer, question: Question, dataset: str, columns: dict[str, bool]) -> dict[str, Any]:
    """Figures and stand-ins. Labels are rebuilt from the form, because ours can name a category."""
    k = sum(c.kind != "measure" for c in answer.columns)
    names: list[dict[Any, str]] = []
    for i, column in enumerate(answer.columns[:k]):
        values = [row[i] for row in answer.rows[:MODEL_ROWS]]
        private = columns.get(column.source or "", True)
        names.append(context.categories(values, dataset, private=private, restricted=private) if column.kind == "group" else {})
    heads = [f"{c.source} ({c.kind})" if c.kind != "group" else str(c.source) for c in answer.columns[:k]]
    heads += [m.operation if m.column is None else f"{m.operation} of {m.column}" + (" in percent" if m.operation == "rate" else "") for m in question.measures]
    found: dict[str, Any] = {
        "columns": [*heads, "rows"], "lines": [[*(names[i].get(v, v) if i < k else v for i, v in enumerate(row)), n] for row, n in zip(answer.rows[:MODEL_ROWS], answer.counts, strict=False)],
        "matching_rows": answer.matched, "rows_in_table": answer.total, "small_groups_hidden": answer.hidden_groups, "more_groups": answer.more_groups + max(0, len(answer.rows) - MODEL_ROWS),
        "shown_to_the_person": "table and chart" if answer.chart else "table"}
    if any(v is None for row in answer.rows for v in row[k:]):
        found["empty_figures"] = "They rest on too few rows to show."
    if answer.matched == 0:
        found["nothing_matched"] = "No row passed the filters."
        if answer.suggestions:
            found["did_you_mean"] = list(context.categories(answer.suggestions, dataset, private=False).values())
    return found


def ask_data(context: Context, form: AskData) -> dict[str, Any]:
    question = Question(
        measures=[m.model_copy(update={"value": context.words(m.value)}) for m in form.measures], group_by=form.group_by,
        filters=[f.model_copy(update={"values": [context.words(v) for v in f.values]}) for f in form.filters], order=form.order, limit=form.limit)  # type: ignore[arg-type]
    with tx() as conn:
        kind, found = context.find(conn, form.item, "data", "run")
        run = run_row(conn, context, form.item) if kind == "run" else None
        version = dataset_version(conn, context.tenant_id, run["dataset_version_id"] if run else found)
    if run and run["status"] not in ("completed", "completed_partial"):
        raise LunaError(ErrorCode.CONFLICT, "This run has not finished. Ask about the dataset itself, or wait for the run.")
    scope = f"The cleaned rows of {label(version)}" if run else f"All readable rows of {label(version)}, as uploaded"
    answer = Answer.model_validate(work.on_table(context, version, run, question, scope))
    with tx() as conn:
        if dataset_version(conn, context.tenant_id, version["id"])["status"] != "ready":  # deleted while we were counting
            raise LunaError(ErrorCode.NOT_FOUND, "This dataset was deleted.")
        row = conn.execute("INSERT INTO answers (tenant_id, conversation_id, message_id, dataset_version_id, run_id, question, result) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                           (context.tenant_id, context.conversation_id, context.message_id, version["id"], run["id"] if run else None, Jsonb(question.model_dump(mode="json")),
                            Jsonb(answer.model_dump(mode="json")))).fetchone()
        emit(conn, context.message_id, "answer", {"id": str(row["id"])})
    context.used(Source(kind="question", id=row["id"], run_id=run["id"] if run else None, label=answer.described[:300], detail=answer.scope), version["id"])
    told = for_model(context, answer, question, str(version["id"]), {c.source: c.private for c in answer.columns if c.source})
    if answer.matched:
        context.asked([*(m.value for m in question.measures), *(v for f in question.filters for v in f.values)], version["id"])
    return told


register(Ability("ask_data", "Work out new figures from a dataset or run: counts, totals, averages, shares, by group or period, with filters. The person sees the result as a table and chart. "
                 "Use exact column names from describe_data.", AskData, ask_data, lambda c, f: f"Worked out figures from {name_of(c, f.item)}"))


