"""Answers one explorer question, or works out all findings again, from a run's cleaned table."""

from __future__ import annotations

from typing import Any

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.jobs import JobContext
from luna_domain.questions import Question
from luna_domain.views import ChartSpec

from .common import Table, job
from .drawing import Drawing
from .explore import findings_of
from .measure import Board


def drawn(board: Board, drawing: Drawing) -> ChartSpec:
    answer = board.answer(drawing)
    if answer is None:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Too few records are usable to answer this. Choose other columns, a longer period or fewer filters.")
    return answer.chart


@job
def run(ctx: JobContext) -> dict[str, Any]:
    table = Table(ctx)
    if ctx.context.get("question") is None:
        view, _ = findings_of(ctx, table)
        return view.model_dump(mode="json")
    board = Board(ctx, table)
    chart = drawn(board, board.read(Question.model_validate(ctx.context["question"])))
    ctx.progress(1.0, "done")
    return chart.model_dump(mode="json")
