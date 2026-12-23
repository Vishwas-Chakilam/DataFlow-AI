"""What people see of how the service runs: run timelines, the System page, alerts and the way into Temporal's dashboard."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from luna_domain.errors import ErrorCode, LunaError
from luna_platform import alerts, health
from luna_platform.db import Row, audit, tx
from luna_platform.models import connection_row, model_name
from luna_platform.settings import settings

from . import schemas as s
from .auth import ADMINISTER, OPERATE, Current, Principal, require
from .queries import one, usage

router = APIRouter(prefix="/api/v1")
TEMPORAL = "/temporal"
LATE = timedelta(seconds=health.EVERY * 3 + health.TIMEOUT)


def temporal_state(conn: Any, principal: Principal) -> Literal["open", "off", "not_owner", "role"]:
    """Temporal lists the workflows of every organization, so only the one that runs this installation may look."""
    if principal.role not in OPERATE:
        return "role"
    if not settings().temporal_ui:
        return "off"
    return "open" if alerts.owner(conn) == principal.tenant_id else "not_owner"


@router.get("/system/temporal-access", status_code=204)
def temporal_access(principal: Current) -> None:
    """The web server asks this before it passes anything on to Temporal's dashboard."""
    with tx() as conn:
        if temporal_state(conn, principal) != "open":
            raise LunaError(ErrorCode.FORBIDDEN, "You cannot open Temporal's dashboard.")


# --- run timeline -----------------------------------------------------------------------------

@router.get("/runs/{run_id}/timeline")
def timeline(run_id: uuid.UUID, principal: Current) -> s.TimelineView:
    """From our own records, which last as long as the run. Temporal forgets its histories much sooner."""
    with tx() as conn:
        run = one(conn.execute("SELECT id, created_at, started_at, finished_at, status, now() AS server_time FROM runs WHERE id = %s AND tenant_id = %s",
                               (run_id, principal.tenant_id)).fetchone(), "run")
        attempts = conn.execute(
            "SELECT id, 'stage' AS source, node_id AS step, attempt, worker, outcome, error_code, queue_seconds, started_at, finished_at FROM node_attempts WHERE run_id = %(r)s AND tenant_id = %(t)s"
            " UNION ALL SELECT id, 'work', work, attempt, worker, outcome, error_code, queue_seconds, started_at, finished_at FROM work_attempts WHERE run_id = %(r)s AND tenant_id = %(t)s"
            " ORDER BY started_at, step, attempt, id", {"r": run_id, "t": principal.tenant_id}).fetchall()
        reviews = conn.execute("SELECT node_id, status, created_at, decided_at FROM reviews WHERE run_id = %s AND tenant_id = %s ORDER BY created_at", (run_id, principal.tenant_id)).fetchall()
        pauses = conn.execute("SELECT action, settled_at FROM run_commands WHERE run_id = %s AND tenant_id = %s AND action IN ('pause','resume') AND status = 'applied' ORDER BY settled_at",
                              (run_id, principal.tenant_id)).fetchall()
        may_open = temporal_state(conn, principal) == "open"
    return s.TimelineView(
        **run, attempts=[s.TimelineAttempt(**a) for a in attempts],
        reviews=[s.TimelineReview(node_id=r["node_id"], status=r["status"], opened_at=r["created_at"], decided_at=r["decided_at"]) for r in reviews],
        pauses=_pauses(pauses),
        workflow_url=f"{TEMPORAL}/namespaces/{settings().temporal_namespace}/workflows/run-{run_id}" if may_open else None,
    )


def _pauses(commands: list[Row]) -> list[s.TimelinePause]:
    found: list[s.TimelinePause] = []
    for c in commands:
        still_open = bool(found) and found[-1].resumed_at is None
        if c["action"] == "pause" and not still_open:
            found.append(s.TimelinePause(paused_at=c["settled_at"]))
        elif c["action"] == "resume" and still_open:
            found[-1].resumed_at = c["settled_at"]
    return found


# --- system -----------------------------------------------------------------------------------

def _component(row: Row, uptime: float | None) -> s.ComponentView:
    detail = row["detail"]
    return s.ComponentView(
        component=row["component"], state=row["state"], reason=row["reason"], since=row["since"], response_seconds=row["seconds"],
        answered_share=uptime, version=detail.get("version"),
    )


def _measured(kind: type, detail: dict[str, Any], *needed: str) -> Any:
    """A figure that could not be read is absent, never zero."""
    return kind(**detail) if all(detail.get(n) is not None for n in needed) else None


@router.get("/system")
def system(principal: Current) -> s.SystemView:
    require(principal, *OPERATE)
    tenant = principal.tenant_id
    with tx() as conn:
        rows = {r["component"]: r for r in conn.execute("SELECT * FROM component_checks").fetchall()}
        uptime = {r["component"]: r["share"] for r in conn.execute(
            "SELECT component, avg(ok::int)::float AS share FROM component_samples WHERE at > now() - interval '1 day' GROUP BY 1").fetchall()}
        running = {"ingest": 0, "train": 0, "connect": 0, "explore": 0} | {r["queue"]: r["n"] for r in conn.execute(
            "SELECT 'connect' AS queue, count(*) AS n FROM imports WHERE tenant_id = %(t)s AND status = 'running' UNION ALL SELECT 'explore', count(*) FROM explorations WHERE tenant_id = %(t)s AND status = 'running' UNION ALL SELECT CASE WHEN kind IN ('train','export') THEN 'train' ELSE 'ingest' END AS queue, count(*) AS n FROM node_states"
            " WHERE tenant_id = %(t)s AND state = 'active' GROUP BY 1", {"t": tenant}).fetchall()}
        work = conn.execute(
            """SELECT (SELECT count(*) FROM runs WHERE tenant_id = %(t)s AND status IN ('pending','running','pausing','cancelling')) AS runs_working,
                      (SELECT count(*) FROM runs WHERE tenant_id = %(t)s AND status IN ('paused','waiting_review')) AS runs_waiting_for_people,
                      (SELECT count(*) FROM node_states n JOIN runs r ON r.id = n.run_id WHERE n.tenant_id = %(t)s AND n.state = 'active') AS stages_running,
                      (SELECT count(*) FROM dataset_versions WHERE tenant_id = %(t)s AND status = 'inspecting') AS files_checking,
                      (SELECT count(*) FROM imports WHERE tenant_id = %(t)s AND status IN ('queued','running')) AS imports_working,
                      (SELECT count(*) FROM outbox WHERE tenant_id = %(t)s AND done_at IS NULL) AS deliveries_waiting,
                      (SELECT extract(epoch FROM now() - min(created_at))::float FROM outbox WHERE tenant_id = %(t)s AND done_at IS NULL) AS oldest_delivery_seconds,
                      (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM done_at - created_at))::float FROM outbox
                        WHERE tenant_id = %(t)s AND done_at > now() - interval '1 day') AS delivery_seconds_p95""", {"t": tenant}).fetchone()
        workers = conn.execute("SELECT worker, queues, seen_at, seen_at > now() - interval '30 seconds' AS healthy FROM worker_heartbeats"
                               " WHERE seen_at > now() - interval '1 hour' ORDER BY seen_at DESC").fetchall()
        totals, door = usage(conn, tenant), temporal_state(conn, principal)
        now = conn.execute("SELECT now() AS now").fetchone()["now"]
    checked = max((r["checked_at"] for r in rows.values()), default=None)
    detail = {name: r["detail"] if r["state"] == "ok" else {} for name, r in rows.items()}
    queues = [s.QueueView(queue=role, state=r["state"], workers=r["detail"].get("workers"), last_poll=r["detail"].get("last_poll"),
                          waiting=r["detail"].get("waiting"), oldest_seconds=r["detail"].get("oldest_seconds"), running=running.get(role))
              for role in (*health.WORK_QUEUES, *health.ROW_QUEUES) if (r := rows.get(f"queue.{role}"))]
    return s.SystemView(
        server_time=now, checked_at=checked, late=checked is None or now - checked > LATE,
        components=[_component(rows[n], uptime.get(n)) for n in ("database", "storage", "temporal", "scanner") if n in rows], queues=queues,
        disk=_measured(s.DiskView, detail.get("storage", {}), "disk_total", "disk_free"),
        database=_measured(s.DatabaseView, detail.get("database", {}), "bytes"),
        signatures_at=detail.get("scanner", {}).get("signatures_at"), temporal_history_seconds=detail.get("temporal", {}).get("history_seconds"),
        work=s.WorkView(**work), stored_bytes=totals["used_bytes"], quota_bytes=totals["quota_bytes"],
        workers=[s.WorkerView(**w) for w in workers], temporal=door, temporal_url=f"{TEMPORAL}/" if door == "open" else None,
    )


@router.get("/system/activity")
def activity(principal: Current, days: Annotated[int, Query(ge=1, le=30)] = 7) -> s.ActivityView:
    """This organization's failures, durations and model use, all over the same period."""
    require(principal, *OPERATE)
    p = {"t": principal.tenant_id, "d": days, "step": "hour" if days == 1 else "day"}
    with tx() as conn:
        failures = conn.execute("SELECT date_trunc(%(step)s, at, 'UTC') AS at, code, count(*) AS count FROM failed_attempts"
                                " WHERE tenant_id = %(t)s AND at >= date_trunc(%(step)s, now(), 'UTC') - (%(d)s - 1) * interval '1 day' - CASE WHEN %(d)s = 1 THEN interval '23 hours' ELSE interval '0' END"
                                " GROUP BY 1, 2 ORDER BY 1, 3 DESC", p).fetchall()
        durations = conn.execute(
            """SELECT kind, count(*) AS count, percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds)::float AS median_seconds,
                      percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds)::float AS p95_seconds, percentile_cont(0.95) WITHIN GROUP (ORDER BY waited)::float AS p95_wait_seconds
                 FROM (SELECT n.kind, extract(epoch FROM a.finished_at - a.started_at) AS seconds, a.queue_seconds AS waited
                         FROM node_attempts a JOIN node_states n ON n.run_id = a.run_id AND n.node_id = a.node_id
                        WHERE a.tenant_id = %(t)s AND a.outcome = 'committed' AND a.started_at > now() - make_interval(days => %(d)s)
                       UNION ALL SELECT work, extract(epoch FROM finished_at - started_at), queue_seconds FROM work_attempts
                        WHERE tenant_id = %(t)s AND outcome = 'committed' AND started_at > now() - make_interval(days => %(d)s)) x
                GROUP BY kind ORDER BY median_seconds DESC""", p).fetchall()
        runs = conn.execute(
            """SELECT count(*) AS finished, count(*) FILTER (WHERE status = 'failed') AS failed,
                      percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - started_at))::float AS median_seconds
                 FROM runs WHERE tenant_id = %(t)s AND finished_at > now() - make_interval(days => %(d)s)""", p).fetchone()
        models = conn.execute(
            """SELECT model, purpose, count(*) AS calls, count(*) FILTER (WHERE outcome = 'failed') AS failed, percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds)::float AS median_seconds,
                      percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds)::float AS p95_seconds, sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
                      (array_agg(error_code ORDER BY created_at DESC) FILTER (WHERE error_code IS NOT NULL))[1] AS last_error, max(created_at) AS last_call
                 FROM model_calls WHERE tenant_id = %(t)s AND created_at > now() - make_interval(days => %(d)s) GROUP BY 1, 2 ORDER BY calls DESC""", p).fetchall()
        connected = connection_row(conn, principal.tenant_id)
    planner = model_name(connected) if connected and connected["enabled"] and connected["use_for_planning"] else settings().planner_model
    return s.ActivityView(
        days=days, step=p["step"], until=datetime.now(UTC), failures=[s.FailureCount(**f) for f in failures], durations=[s.DurationView(**d) for d in durations],
        runs=s.RunTotals(**runs), planner_model=planner, models=[s.ModelUse(**m) for m in models],
    )


# --- alerts -----------------------------------------------------------------------------------

ALERTS = "SELECT a.*, u.display_name AS acknowledged_by_name FROM alerts a LEFT JOIN users u ON u.id = a.acknowledged_by WHERE a.tenant_id = %s"


@router.get("/alerts")
def list_alerts(principal: Current) -> s.AlertsView:
    """Everything still open, and what was open during the last week."""
    require(principal, *OPERATE)
    with tx() as conn:
        rows = conn.execute(ALERTS + " AND (a.resolved_at IS NULL OR a.resolved_at > now() - interval '7 days') ORDER BY a.resolved_at IS NOT NULL, a.opened_at DESC LIMIT 100",
                            (principal.tenant_id,)).fetchall()
        return s.AlertsView(alerts=[_alert(r) for r in rows], rules=_rules(conn, principal.tenant_id))


def _alert(row: Row) -> s.AlertView:
    return s.AlertView(**row | {"acknowledged_by": row["acknowledged_by_name"]})


def _rules(conn: Any, tenant_id: str) -> list[s.AlertRuleView]:
    chosen = {r["kind"]: r for r in conn.execute("SELECT * FROM alert_rules WHERE tenant_id = %s", (tenant_id,)).fetchall()}
    owner = alerts.owner(conn) == tenant_id
    return [s.AlertRuleView(kind=kind, unit=rule.unit, least=rule.least, most=rule.most, available=owner or not rule.shared,
                            enabled=(owner or not rule.shared) and kind in chosen and chosen[kind]["enabled"],
                            threshold=chosen[kind]["threshold"] if kind in chosen else rule.default) for kind, rule in alerts.RULES.items()]


@router.put("/alerts/rules/{kind}")
def set_rule(kind: str, body: s.AlertRuleChange, principal: Current) -> list[s.AlertRuleView]:
    require(principal, *ADMINISTER)
    rule = alerts.RULES.get(kind)
    if rule is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This rule was not found.")
    if not rule.least <= body.threshold <= rule.most:
        raise LunaError(ErrorCode.VALIDATION_FAILED, f"Choose a number from {rule.least} to {rule.most}.",
                        details={"fields": [{"field": "threshold", "message": f"Choose a number from {rule.least} to {rule.most}."}]})
    with tx() as conn:
        if rule.shared and alerts.owner(conn) != principal.tenant_id:
            raise LunaError(ErrorCode.FORBIDDEN, "Only the organization that runs this installation can watch its shared parts.")
        conn.execute("INSERT INTO alert_rules (tenant_id, kind, enabled, threshold, updated_by) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, kind)"
                     " DO UPDATE SET enabled = excluded.enabled, threshold = excluded.threshold, updated_by = excluded.updated_by, updated_at = now()",
                     (principal.tenant_id, kind, body.enabled, body.threshold, principal.user_id))
        audit(conn, principal.tenant_id, principal.user_id, "alert_rule.set", "alert_rule", kind, {"enabled": body.enabled, "threshold": body.threshold})
        return _rules(conn, principal.tenant_id)


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge(alert_id: uuid.UUID, principal: Current) -> s.AlertView:
    """Tell colleagues that someone is looking at it. The alert closes by itself once its cause is gone."""
    require(principal, *OPERATE)
    with tx() as conn:
        changed = conn.execute("UPDATE alerts SET acknowledged_by = %s, acknowledged_at = now() WHERE id = %s AND tenant_id = %s AND acknowledged_at IS NULL AND resolved_at IS NULL",
                               (principal.user_id, alert_id, principal.tenant_id)).rowcount
        row = one(conn.execute(ALERTS + " AND a.id = %s", (principal.tenant_id, alert_id)).fetchone(), "alert")
        if changed:
            audit(conn, principal.tenant_id, principal.user_id, "alert.acknowledge", "alert", alert_id, {"kind": row["kind"]})
        return _alert(row)
