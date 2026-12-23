"""What a trigger decides each time it fires. The API, the file check and the schedules all come here.

A firing is recorded whether or not a run follows. The lock on the trigger row makes decisions one at a time.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from luna_domain.contracts import Budget, DataContract, PredictionContract, Role
from luna_domain.errors import ErrorCode, LunaError

from .db import ENDED, Row, audit, enqueue
from .runs import start_run
from .studio import repeated_graph

MOST_FAILURES = 3
OWNERS = (Role.ANALYST, Role.REVIEWER, Role.DEVELOPER, Role.ADMIN)  # who may start runs
OPEN = ("queued", "running")


def lock(conn: Any, tenant_id: str, trigger_id: UUID | str) -> Row | None:
    return conn.execute("SELECT * FROM triggers WHERE id = %s AND tenant_id = %s FOR UPDATE", (trigger_id, tenant_id)).fetchone()


def owner_problem(conn: Any, trigger: Row) -> str | None:
    """Runs start with the owner's permissions, so they are read again each time."""
    row = conn.execute("SELECT role FROM memberships WHERE tenant_id = %s AND user_id = %s AND disabled_at IS NULL", (trigger["tenant_id"], trigger["owner_id"])).fetchone()
    if row is None:
        return "Its owner no longer has access."
    return None if row["role"] in OWNERS else "Its owner may no longer start runs."


def set_status(conn: Any, trigger: Row, status: str, reason: str | None, actor: str | None = None) -> None:
    """Pause or resume. The new revision tells the dispatcher to bring the schedule in line."""
    conn.execute("UPDATE triggers SET status = %s, pause_reason = %s, failures = 0, revision = revision + 1 WHERE id = %s", (status, reason, trigger["id"]))
    sync(conn, trigger["tenant_id"], trigger["id"], trigger["revision"] + 1)
    trigger |= {"status": status, "pause_reason": reason, "failures": 0, "revision": trigger["revision"] + 1}
    audit(conn, trigger["tenant_id"], actor, f"trigger.{'pause' if status == 'paused' else 'resume'}", "trigger", trigger["id"], {"automatic": actor is None})


def sync(conn: Any, tenant_id: UUID | str, trigger_id: UUID | str, revision: int | str) -> None:
    enqueue(conn, tenant_id, "sync_schedule", f"{trigger_id}:{revision}")


def fire(conn: Any, trigger: Row, cause: str, key: str, version_id: UUID | None = None) -> Row:
    """Record that a locked trigger fired, and queue the work unless something rules it out."""
    seen = conn.execute("SELECT * FROM trigger_firings WHERE trigger_id = %s AND idempotency_key = %s", (trigger["id"], key)).fetchone()
    if seen:
        return seen
    code = reason = None
    if trigger["status"] == "paused":
        code, reason = "paused", "It is paused."
    elif problem := owner_problem(conn, trigger):
        code, reason = "owner", problem
        set_status(conn, trigger, "paused", problem)
    elif conn.execute("SELECT 1 FROM trigger_firings WHERE trigger_id = %s AND status = ANY(%s)", (trigger["id"], list(OPEN))).fetchone():
        code, reason = "still_running", "The previous automatic run was still going."
    firing = conn.execute(
        "INSERT INTO trigger_firings (tenant_id, trigger_id, cause, idempotency_key, dataset_version_id, status, reason_code, reason, finished_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING *",
        (trigger["tenant_id"], trigger["id"], cause, key, version_id, "skipped" if code else "queued", code, reason, code is not None)).fetchone()
    if code is None:
        enqueue(conn, trigger["tenant_id"], "fire_trigger", str(firing["id"]))
    return firing


def fire_arrivals(conn: Any, tenant_id: str, version_id: str) -> None:
    """A new version of a dataset passed its checks: tell the triggers that wait for it."""
    rows = conn.execute(
        "SELECT t.* FROM triggers t JOIN dataset_versions v ON v.dataset_id = t.dataset_id AND v.tenant_id = t.tenant_id"
        " WHERE v.id = %s AND v.tenant_id = %s AND t.kind = 'arrival' AND t.status = 'active' ORDER BY t.id FOR UPDATE OF t", (version_id, tenant_id)).fetchall()
    for trigger in rows:
        fire(conn, trigger, "arrival", f"version:{version_id}", UUID(str(version_id)))


def close(conn: Any, firing: Row, status: str, code: str | None = None, reason: str | None = None) -> None:
    """End a firing and count failures in a row. Skipped, stopped and empty ones neither count nor reset the count."""
    changed = conn.execute(
        "UPDATE trigger_firings SET status = %s, reason_code = %s, reason = %s, finished_at = now() WHERE id = %s AND status = ANY(%s)",
        (status, code, reason, firing["id"], list(OPEN))).rowcount
    if not changed:
        return
    if status == "succeeded":
        conn.execute("UPDATE triggers SET failures = 0 WHERE id = %s", (firing["trigger_id"],))
    elif status == "failed":
        trigger = conn.execute("UPDATE triggers SET failures = failures + 1 WHERE id = %s RETURNING *", (firing["trigger_id"],)).fetchone()
        audit(conn, trigger["tenant_id"], None, "trigger.failed", "trigger", trigger["id"], {"error_code": code})
        if trigger["failures"] >= MOST_FAILURES and trigger["status"] == "active":
            set_status(conn, trigger, "paused", f"It failed {MOST_FAILURES} times in a row. Fix the cause, then resume it.")
    elif status == "no_new_data":
        # A check every few minutes would bury the history, so checks in a row that found nothing share one entry.
        before = conn.execute("SELECT id, status, cause, repeats, created_at FROM trigger_firings WHERE trigger_id = %s AND id <> %s ORDER BY seq DESC LIMIT 1",
                              (firing["trigger_id"], firing["id"])).fetchone()
        if before and before["status"] == "no_new_data" and before["cause"] == firing["cause"] and firing["cause"] in ("schedule", "arrival"):
            conn.execute("UPDATE trigger_firings SET repeats = %s, created_at = %s WHERE id = %s", (before["repeats"] + 1, before["created_at"], firing["id"]))
            conn.execute("DELETE FROM trigger_firings WHERE id = %s", (before["id"],))


def settle(conn: Any, run_id: UUID | str, run_status: str) -> None:
    """Called when any run ends, in the same transaction."""
    firing = conn.execute("SELECT * FROM trigger_firings WHERE run_id = %s", (run_id,)).fetchone()
    if firing:
        failed = run_status == "failed"
        close(conn, firing, ENDED[run_status], "run_failed" if failed else None, "The run failed." if failed else None)


# --- starting the run -------------------------------------------------------------------------

def begin(conn: Any, tenant_id: str, firing_id: str) -> None:
    """First step of a firing: ask for fresh data when the trigger reads from a connection."""
    found = _open(conn, tenant_id, firing_id)
    if found is None:
        return
    trigger, firing = found
    if trigger["source_id"] is None or firing["import_id"]:
        return
    import_id = request_import(conn, tenant_id, trigger["source_id"], trigger["owner_id"])
    conn.execute("UPDATE trigger_firings SET import_id = %s WHERE id = %s", (import_id, firing_id))


def request_import(conn: Any, tenant_id: str, source_id: UUID | str, user_id: UUID | str) -> UUID:
    """Queue an import, or join the one already under way for this source."""
    conn.execute("SELECT 1 FROM import_sources WHERE id = %s FOR UPDATE", (source_id,))
    current = conn.execute("SELECT id FROM imports WHERE source_id = %s AND status IN ('queued','running')", (source_id,)).fetchone()
    if current:
        return current["id"]
    import_id = conn.execute("INSERT INTO imports (tenant_id, source_id, requested_by) VALUES (%s, %s, %s) RETURNING id",
                             (tenant_id, source_id, user_id)).fetchone()["id"]
    enqueue(conn, tenant_id, "start_import", str(import_id))
    audit(conn, tenant_id, user_id, "import.start", "import_source", source_id)
    return import_id


def _open(conn: Any, tenant_id: str, firing_id: str) -> tuple[Row, Row] | None:
    firing = conn.execute("SELECT * FROM trigger_firings WHERE id = %s AND tenant_id = %s", (firing_id, tenant_id)).fetchone()
    trigger = lock(conn, tenant_id, firing["trigger_id"]) if firing else None
    if firing is None or trigger is None:  # deleted while it waited
        return None
    firing = conn.execute("SELECT * FROM trigger_firings WHERE id = %s", (firing_id,)).fetchone()
    return (trigger, firing) if firing and firing["status"] == "queued" else None


def _newest(conn: Any, trigger: Row) -> Row | None:
    """The newest version that is ready or still being checked, from the trigger's own source or dataset."""
    if trigger["source_id"]:
        only, value = "v.id IN (SELECT dataset_version_id FROM imports WHERE source_id = %s)", trigger["source_id"]
    else:
        only, value = "v.dataset_id = %s", trigger["dataset_id"]
    return conn.execute(f"SELECT v.id, v.status, v.inspection FROM dataset_versions v WHERE v.tenant_id = %s AND v.status IN ('ready','inspecting') AND {only}"  # noqa: S608  fixed text
                        " ORDER BY v.created_at DESC, v.number DESC LIMIT 1", (trigger["tenant_id"], value)).fetchone()


def _setup(conn: Any, trigger: Row) -> SimpleNamespace | str:
    """The saved setup as a run request, or why it can no longer be used."""
    if trigger["plan_revision_id"]:
        return SimpleNamespace(data_contract=DataContract(), prediction_contract=None, budget=Budget(), plan_revision_id=trigger["plan_revision_id"], skills=None, built=None)
    run = conn.execute("SELECT * FROM runs WHERE id = %s AND tenant_id = %s", (trigger["setup_run_id"], trigger["tenant_id"])).fetchone()
    if run is None or run["purged_at"]:
        return "The run it repeats was deleted with its dataset."
    contract = PredictionContract.model_validate(run["prediction_contract"]) if run["prediction_contract"] else None
    return SimpleNamespace(
        data_contract=DataContract.model_validate(run["data_contract"]), prediction_contract=contract,
        budget=Budget.model_validate(run["budget"]), plan_revision_id=run["plan_revision_id"] if run["mode"] == "template" else None,
        skills=run["skills"], built=repeated_graph(conn, run, contract) if run["mode"] == "models" and contract else None)


def _needed(setup: SimpleNamespace) -> set[str]:
    data, p = setup.data_contract, setup.prediction_contract
    names = {data.event_id_column, data.order_column, *data.date_order, *data.units}
    if p:
        names |= {p.target_column, p.prediction_time_column, p.group_column, *p.feature_columns}
    return {n for n in names if n}


def advance(conn: Any, tenant_id: str, firing_id: str) -> str:
    """Start the run if its data is ready. Returns "wait" while an import or a file check is under way, else "done"."""
    found = _open(conn, tenant_id, firing_id)
    if found is None:
        return "done"
    trigger, firing = found
    # Time has passed since it fired, so what allowed it is checked again.
    if trigger["status"] == "paused":
        close(conn, firing, "skipped", "paused", "It was paused before the run started.")
        return "done"
    if problem := owner_problem(conn, trigger):
        set_status(conn, trigger, "paused", problem)
        close(conn, firing, "skipped", "owner", problem)
        return "done"
    if trigger["source_id"] is None and trigger["dataset_id"] is None:
        close(conn, firing, "skipped", "source_deleted", trigger["pause_reason"] or "Its data source was deleted.")
        return "done"
    if firing["import_id"]:
        job = conn.execute("SELECT i.*, v.status AS file_status, v.error_code AS file_code FROM imports i"
                           " LEFT JOIN dataset_versions v ON v.id = i.dataset_version_id WHERE i.id = %s", (firing["import_id"],)).fetchone()
        if job["status"] in ("queued", "running") or job["file_status"] == "inspecting":
            return "wait"
        if job["status"] == "failed":
            close(conn, firing, "failed", job["error_code"], job["error_message"])
            return "done"
        if job["file_status"] == "rejected":
            close(conn, firing, "failed", job["file_code"], "The imported data did not pass its checks. See the file in the project.")
            return "done"
    version = _newest(conn, trigger)
    if version is not None and version["status"] == "inspecting":
        return "wait"
    used = version and conn.execute("SELECT 1 FROM trigger_firings WHERE trigger_id = %s AND dataset_version_id = %s AND status IN ('succeeded','stopped')",
                                    (trigger["id"], version["id"])).fetchone()
    if version is None or used:
        close(conn, firing, "no_new_data", "no_new_data", "There was no new data." if version else "There is no data yet.")
        return "done"
    if trigger["setup_run_id"] is None and trigger["plan_revision_id"] is None:  # it only brings in data
        conn.execute("UPDATE trigger_firings SET dataset_version_id = %s WHERE id = %s", (version["id"], firing_id))
        close(conn, firing, "succeeded")
        return "done"
    setup = _setup(conn, trigger)
    if isinstance(setup, str):
        set_status(conn, trigger, "paused", setup)
        close(conn, firing, "skipped", "setup_deleted", setup)
        return "done"
    conn.execute("UPDATE trigger_firings SET dataset_version_id = %s WHERE id = %s", (version["id"], firing_id))
    missing = sorted(_needed(setup) - set(version["inspection"]["columns"]))
    if missing:
        close(conn, firing, "failed", "columns_missing", f"The new file lacks columns this setup needs: {', '.join(missing)}.")
        return "done"
    baseline = conn.execute("SELECT r.id FROM trigger_firings f JOIN runs r ON r.id = f.run_id WHERE f.trigger_id = %s AND f.status = 'succeeded' AND r.purged_at IS NULL"
                            " ORDER BY f.seq DESC LIMIT 1", (trigger["id"],)).fetchone()
    setup.dataset_version_id, setup.baseline_run_id, setup.request_key = version["id"], baseline and baseline["id"], uuid.UUID(str(firing_id))
    try:
        with conn.transaction():
            run = start_run(conn, tenant_id, str(trigger["owner_id"]), setup, setup.built)
    except LunaError as exc:
        full = exc.code is ErrorCode.QUOTA_EXCEEDED and "fields" not in exc.details  # room may be free next time
        close(conn, firing, "skipped" if full else "failed", str(exc.code), exc.message)
        return "done"
    conn.execute("UPDATE trigger_firings SET status = 'running', run_id = %s WHERE id = %s", (run["id"], firing_id))
    audit(conn, tenant_id, trigger["owner_id"], "trigger.run", "trigger", trigger["id"], {"run_id": str(run["id"]), "cause": firing["cause"]})
    return "done"


def fail(conn: Any, tenant_id: str, firing_id: str, code: str) -> None:
    if found := _open(conn, tenant_id, firing_id):
        close(conn, found[1], "failed", code, "It could not be started. Ask an admin to check the service if this happens again.")


# --- deletions --------------------------------------------------------------------------------

def detach(conn: Any, tenant_id: str, source_ids: list[UUID]) -> None:
    """Pause the triggers that read from sources about to be deleted."""
    for trigger in conn.execute("SELECT * FROM triggers WHERE tenant_id = %s AND source_id = ANY(%s) ORDER BY id FOR UPDATE", (tenant_id, source_ids)).fetchall():
        set_status(conn, trigger, "paused", "Its data source was deleted. Delete it, or set up a new one.")


def forget_dataset(conn: Any, version_id: str, run_ids: list[UUID]) -> None:
    """Part of deleting a dataset: remove what names its columns or origin, and pause triggers that can no longer work."""
    conn.execute("UPDATE dataset_versions SET origin = NULL WHERE id = %s", (version_id,))
    conn.execute("UPDATE imports SET error_message = NULL WHERE dataset_version_id = %s", (version_id,))
    conn.execute("UPDATE trigger_firings SET reason = NULL WHERE dataset_version_id = %s", (version_id,))
    gone = conn.execute(
        "SELECT t.*, t.setup_run_id = ANY(%s) AS lost_setup FROM triggers t WHERE t.status = 'active' AND (t.setup_run_id = ANY(%s) OR t.dataset_id ="
        " (SELECT v.dataset_id FROM dataset_versions v WHERE v.id = %s AND NOT EXISTS"
        " (SELECT 1 FROM dataset_versions o WHERE o.dataset_id = v.dataset_id AND o.deleted_at IS NULL))) ORDER BY t.id FOR UPDATE", (run_ids, run_ids, version_id)).fetchall()
    for trigger in gone:
        set_status(conn, trigger, "paused", "The run it repeats was deleted with its dataset." if trigger["lost_setup"] else "The dataset it uses was deleted.")
