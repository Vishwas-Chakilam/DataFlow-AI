"""Who may combine files, what a preview must have shown first, and the workflow around the job. The SQL itself is exercised end to end."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from luna_domain.contracts import Role
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.joins import JoinRecipe, JoinSuggestion, chain
from luna_platform import joins
from luna_workflows.join_files import JoinFiles
from luna_workflows.messages import ORCHESTRATION_QUEUE, QUEUES, JoinRef

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))
RECIPE = {"base": str(A), "steps": [{"dataset_version_id": str(B), "keys": [{"left": "k", "right": "k"}]}]}


@dataclass
class Person:
    role: Role = Role.ANALYST
    can_access_raw: bool = False
    tenant_id: str = "t"
    user_id: str = "u"


class Rows(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class Records:
    """Answers each read with the rows prepared for it, and remembers every write."""

    def __init__(self, **answers):
        self.answers, self.writes = answers, []

    def execute(self, sql, args=()):
        text = " ".join(sql.split())
        if not text.startswith("SELECT"):
            self.writes.append((text, args))
            return Rows([{"id": C}])
        for part, rows in self.answers.items():
            if part.replace("_", " ") in text.replace("_", " "):
                return Rows(rows)
        return Rows([{"n": 0}] if "count(*)" in text else [])


@pytest.fixture
def records(monkeypatch):
    def use(**answers) -> Records:
        fake = Records(**answers)

        @contextmanager
        def tx():
            yield fake

        monkeypatch.setattr(joins, "tx", tx)
        return fake
    return use


def preview(extra: int = 0, refusal: str | None = None, status: str = "done", target=None) -> dict:
    step = {"position": 1, "to": 0, "keys": [{"left": "k", "right": "k"}], "keep": "all", "compare": "exact", "rows_before": 2, "matched": 2, "unmatched": 0, "blank": 0,
            "added_rows": 2, "added_matched": 2, "added_unmatched": 0, "added_blank": 0, "extra_rows": extra, "dropped": 0, "rows_after": 2 + extra, "most_matches": 1,
            "repeats": "added" if extra else "none", "space_matches": 0}
    result = {"sources": [], "steps": [step], "columns": [], "left_out": [], "rows": 2 + extra, "expanded_bytes": 9, "refusal": refusal}
    return {"status": status, "result": result, "recipe": RECIPE, "project_id": C, "target_dataset_id": target}


FILES = [{"id": i, "status": "ready", "inspection": {"columns": ["k"]}} for i in (A, B)]


def test_viewers_cannot_combine_whoever_calls(records):
    fake = records()
    viewer = Person(Role.VIEWER)
    for ask in (lambda: joins.suggest_joins(viewer, C), lambda: joins.preview_join(viewer, C, JoinRecipe.model_validate(RECIPE)),
                lambda: joins.create_join(viewer, C, "x"), lambda: joins.refresh_join(viewer, C)):
        with pytest.raises(LunaError) as caught:
            ask()
        assert caught.value.code == ErrorCode.FORBIDDEN
    assert fake.writes == []


def test_sample_rows_need_raw_data_access(records):
    records()
    with pytest.raises(LunaError) as caught:
        joins.join_sample(Person(Role.ADMIN), C)
    assert caught.value.code == ErrorCode.FORBIDDEN


@pytest.mark.parametrize(("shown", "accept", "name", "code"), [
    (preview(status="queued"), False, "Joined", ErrorCode.CONFLICT), (preview(status="failed"), False, "Joined", ErrorCode.CONFLICT),
    (preview(refusal="Too many rows."), True, "Joined", ErrorCode.LIMIT_EXCEEDED), (preview(extra=3), False, "Joined", ErrorCode.VALIDATION_FAILED),
    (preview(), False, "joined.csv", ErrorCode.VALIDATION_FAILED), (preview(), False, " \n ", ErrorCode.VALIDATION_FAILED),
])
def test_nothing_is_made_without_a_good_preview_and_name(records, shown, accept, name, code):
    fake = records(**{"kind = 'preview'": [shown], "FROM dataset_versions": FILES})
    with pytest.raises(LunaError) as caught:
        joins.create_join(Person(), C, name, accept)
    assert caught.value.code == code and fake.writes == []


@pytest.mark.parametrize(("shown", "accept"), [(preview(), False), (preview(extra=3), True)])
def test_a_build_uses_the_recipe_that_was_previewed(records, shown, accept):
    fake = records(**{"kind = 'preview'": [shown], "FROM dataset_versions": FILES})
    assert joins.create_join(Person(), C, "  Orders with   names ", accept) == C
    job = next(args for sql, args in fake.writes if "INTO join_jobs" in sql)
    assert job[2] == "build" and job[3] == [A, B] and job[4].obj == RECIPE and "Orders with names" in job
    assert any("INTO outbox" in sql and args[1] == "start_join" for sql, args in fake.writes)


def test_asking_twice_returns_the_same_job(records):
    fake = records(**{"kind = 'preview'": [preview()], "kind = 'build'": [{"id": B}]})
    assert joins.create_join(Person(), C, "Joined") == B and fake.writes == []


def test_a_preview_checks_columns_and_only_people_with_raw_access_get_samples(records):
    recipe = JoinRecipe.model_validate(RECIPE)
    answers = {"FROM projects": [{"x": 1}], "FROM dataset_versions": FILES}
    for raw in (False, True):
        fake = records(**answers)
        joins.preview_join(Person(can_access_raw=raw), C, recipe)
        assert next(args for sql, args in fake.writes if "INTO join_jobs" in sql)[6] is raw
    records(**answers | {"FROM dataset_versions": [FILES[0], FILES[1] | {"inspection": {"columns": ["other"]}}]})
    with pytest.raises(LunaError) as caught:
        joins.preview_join(Person(), C, recipe)
    assert caught.value.details["fields"][0]["field"] == "recipe.steps.0.keys"


def test_deleting_a_source_asks_first_and_then_takes_the_combined_files_along(records):
    made = {"dataset_version_id": B, "name": "Joined", "number": 1}

    class Family(Records):
        def execute(self, sql, args=()):
            if "FROM dataset_sources" in sql:
                return Rows([made] if A in args[0] else [])
            return super().execute(sql, args)

    fake = Family()
    with pytest.raises(LunaError) as caught:
        joins.request_deletion(fake, Person(), A, with_combined=False)
    assert caught.value.code == ErrorCode.CONFLICT and "1 combined file" in caught.value.message and "Joined" not in caught.value.message and fake.writes == []
    joins.request_deletion(fake, Person(), A, with_combined=True)
    assert [args[2] for sql, args in fake.writes if "INTO outbox" in sql] == [str(A), str(B)]
    assert [args[1] for sql, args in fake.writes if "INTO deletions" in sql] == [A, B]


def test_a_chain_follows_links_outward_and_skips_repeating_ones():
    def link(left, right, repeats=False):
        return JoinSuggestion(left=left, right=right, keys=[{"left": "k", "right": "k"}], compare="exact", matched_share=1, repeats=repeats, reasons=[])

    recipe = chain([link(B, C), link(A, B)])
    assert recipe and recipe.base == A and [(s.dataset_version_id, s.to) for s in recipe.steps] == [(B, 0), (C, 1)]
    assert chain([link(A, B)]) is None and chain([link(A, B), link(B, C, repeats=True)]) is None


async def test_a_job_that_cannot_finish_is_recorded_as_failed():
    seen = []

    @activity.defn(name="run_join")
    async def run(ref: JoinRef) -> str:
        if ref.job_id == "bad":
            raise ApplicationError("job_timeout", type="job_timeout", non_retryable=True)
        return "done"

    @activity.defn(name="fail_join")
    async def fail(ref: JoinRef, code: str) -> None:
        seen.append((ref.job_id, code))

    async with await WorkflowEnvironment.start_time_skipping() as env, Worker(env.client, task_queue=ORCHESTRATION_QUEUE, workflows=[JoinFiles]), \
            Worker(env.client, task_queue=QUEUES["ingest"], activities=[run]), Worker(env.client, task_queue=QUEUES["control"], activities=[fail]):
        for job, outcome in (("good", "done"), ("bad", "failed")):
            assert await env.client.execute_workflow(JoinFiles.run, JoinRef("t", job), id=f"join-{job}", task_queue=ORCHESTRATION_QUEUE) == outcome
    assert seen == [("bad", "job_timeout")]
