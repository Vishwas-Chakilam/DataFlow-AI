"""Replay saved histories against the current workflow code.

A failure means running workflows would break on upgrade. Use `workflow.patched` for the change;
do not recapture the history to make the test pass.
"""

from pathlib import Path

import pytest
from temporalio.client import WorkflowHistory
from temporalio.worker import Replayer

from luna_workflows.analysis_run import AnalysisRun, DatasetIntake
from luna_workflows.models import SuggestModels

HISTORIES = sorted((Path(__file__).parent / "histories").glob("*.json"))


def test_histories_are_present():
    assert {p.stem for p in HISTORIES} >= {"luna_model", "descriptive", "template", "review_approved", "review_cancelled", "worker_lost", "intake"}


@pytest.mark.parametrize("path", HISTORIES, ids=lambda p: p.stem)
async def test_replay(path):
    history = WorkflowHistory.from_json("replay", path.read_text(encoding="utf-8"))
    await Replayer(workflows=[AnalysisRun, DatasetIntake, SuggestModels]).replay_workflow(history)
