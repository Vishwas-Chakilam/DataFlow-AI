"""Records of questions asked about a run, shared by the API, the dispatcher and the activities.

A request stores intent in the outbox, the worker answers it, and the answer is a row. The same
question about the same run under the same column meanings is one row, however often it is asked.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from luna_domain.asked import digest as name_of
from luna_domain.contracts import DataContract
from luna_domain.errors import RETRYABLE, ErrorCode, LunaError
from luna_domain.questions import Question

from .db import Row, enqueue

MAX_OPEN = 20
MEANING_FIELDS = ("row_meaning", "meanings", "units")
FINISHED = ("completed", "completed_partial")
RETRY = sorted({*RETRYABLE, ErrorCode.INTERNAL, ErrorCode.JOB_TIMEOUT, ErrorCode.RESOURCE_EXHAUSTED})


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def meanings_of(conn: Any, tenant: str, dataset_id: UUID | str) -> dict[str, Any]:
    row = conn.execute("SELECT meanings FROM dataset_meanings WHERE tenant_id = %s AND dataset_id = %s", (tenant, dataset_id)).fetchone()
    return row["meanings"] if row else {}


def with_meanings(contract: DataContract, said: dict[str, Any], columns: list[str], *, newer: bool) -> DataContract:
    """The contract with what people said about the dataset. `newer`: what they said replaces the
    contract's own words; otherwise it only fills what the contract leaves open."""
    known = set(columns)
    body = contract.model_dump(mode="json")
    for field in ("meanings", "units"):
        kept = {c: v for c, v in (said.get(field) or {}).items() if c in known}
        body[field] = body[field] | kept if newer else kept | body[field]
    if said.get("row_meaning") and (newer or not body["row_meaning"]):
        body["row_meaning"] = said["row_meaning"]
    return DataContract.model_validate(body)


def request(conn: Any, tenant: str, run_id: UUID | str, question: Question | None, by: str | None) -> Row:
    """Find or create the answer to this question about this run. The caller has checked the run belongs to the tenant."""
    run = conn.execute(
        "SELECT r.status, r.purged_at, r.data_contract, v.dataset_id, v.status AS data, v.inspection FROM runs r"
        " JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id WHERE r.id = %s AND r.tenant_id = %s FOR SHARE OF v",  # waits for a deletion
        (run_id, tenant)).fetchone()
    if run is None or run["data"] != "ready" or run["purged_at"]:
        raise LunaError(ErrorCode.CONFLICT, "The data of this run was deleted, so nothing more can be worked out from it.")
    if run["status"] not in FINISHED:
        raise LunaError(ErrorCode.CONFLICT, "This run has not finished, so its data cannot be explored yet.")
    contract = with_meanings(DataContract.model_validate(run["data_contract"]), meanings_of(conn, tenant, run["dataset_id"]), run["inspection"]["columns"], newer=True)
    meanings = {k: v for k, v in contract.model_dump(mode="json").items() if k in MEANING_FIELDS}
    asked = name_of(question) if question else "findings"
    digest = _digest([asked, meanings])
    conn.execute("DELETE FROM explorations WHERE run_id = %s AND digest = %s AND status = 'failed' AND error_code = ANY(%s)", (run_id, digest, RETRY))
    seen = conn.execute("UPDATE explorations SET requested_at = now() WHERE run_id = %s AND digest = %s RETURNING *", (run_id, digest)).fetchone()
    if seen:
        return seen
    if by:  # a refresh after a run is already bounded by the number of tiles
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (tenant,))  # serialize the count
        waiting = conn.execute("SELECT count(*) AS n FROM explorations WHERE tenant_id = %s AND status IN ('queued','running') AND requested_by IS NOT NULL", (tenant,)).fetchone()["n"]
        if waiting >= MAX_OPEN:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Your organization has many questions waiting for an answer. Try again in a moment.")
    row = conn.execute(
        "INSERT INTO explorations (tenant_id, run_id, kind, question, question_digest, meanings, digest, requested_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (run_id, digest) DO UPDATE SET requested_at = now() RETURNING *",
        (tenant, run_id, "question" if question else "findings", Jsonb(question.model_dump(mode="json")) if question else None, asked, Jsonb(meanings), digest, by),
    ).fetchone()
    enqueue(conn, tenant, "start_exploration", str(row["id"]))
    return row


def latest_findings(conn: Any, tenant: str, run_id: UUID | str) -> Row | None:
    """Findings worked out again after a correction. None: the run's own file is still current."""
    row = conn.execute("SELECT result FROM explorations WHERE run_id = %s AND tenant_id = %s AND kind = 'findings' AND status = 'done' ORDER BY requested_at DESC LIMIT 1",
                       (run_id, tenant)).fetchone()
    return row["result"] if row else None


def newest_run(conn: Any, tenant: str, dataset_id: UUID | str) -> Row | None:
    """The run a dashboard shows for a dataset: the last one that finished and still has its data."""
    return conn.execute(
        "SELECT r.id FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id"
        " WHERE r.tenant_id = %s AND v.dataset_id = %s AND v.status = 'ready' AND r.status = ANY(%s) ORDER BY v.number DESC, r.created_at DESC LIMIT 1",
        (tenant, dataset_id, list(FINISHED))).fetchone()


def refresh_tiles(conn: Any, tenant: str, dataset_id: UUID | str) -> int:
    """Ask the questions of every dashboard tile of this dataset again, on its newest run."""
    run = newest_run(conn, tenant, dataset_id)
    if run is None:
        return 0
    rows = conn.execute("SELECT DISTINCT ON (question_digest) question FROM dashboard_tiles WHERE tenant_id = %s AND dataset_id = %s LIMIT 200", (tenant, dataset_id)).fetchall()
    for row in rows:
        request(conn, tenant, run["id"], Question.model_validate(row["question"]), None)
    return len(rows)


def forget(conn: Any, tenant: str, version_id: UUID | str) -> None:
    """Part of deleting a dataset version. Answers hold figures; meanings and tiles can name columns, so
    they go once no version of the dataset is left."""
    conn.execute("DELETE FROM explorations WHERE tenant_id = %s AND run_id IN (SELECT id FROM runs WHERE dataset_version_id = %s)", (tenant, version_id))
    for table in ("dataset_meanings", "dashboard_tiles"):
        conn.execute(
            f"DELETE FROM {table} WHERE tenant_id = %s AND dataset_id = (SELECT dataset_id FROM dataset_versions WHERE id = %s)"  # noqa: S608 - fixed names
            " AND NOT EXISTS (SELECT 1 FROM dataset_versions v WHERE v.dataset_id = " + table + ".dataset_id AND v.deleted_at IS NULL)", (tenant, version_id))
