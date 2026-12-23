"""Alert rules an admin turns on, and the alerts they raise.

Rules about shared parts (disk, scanner, components) belong to the organization that runs the installation,
the first one created. Other organizations can only watch their own work.

Alerts are shown in the app. Another channel, such as email or a webhook, adds itself to CHANNELS; it is called
inside the transaction that records the change, so it should put its message in the outbox rather than send it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from psycopg.types.json import Jsonb

from .db import Row, tx

log = logging.getLogger("luna.alerts")
KEEP = timedelta(days=90)
MOST = 50  # findings of one rule at a time


@dataclass(frozen=True)
class Rule:
    unit: Literal["minutes", "days", "percent", "times"]
    default: int
    least: int
    most: int
    shared: bool = False


RULES = {
    "stuck_work": Rule("minutes", 30, 5, 1440),
    "repeated_failures": Rule("times", 3, 2, 100),
    "component_down": Rule("minutes", 5, 1, 120, shared=True),
    "disk_low": Rule("percent", 10, 1, 50, shared=True),
    "old_signatures": Rule("days", 7, 1, 90, shared=True),
}


@dataclass(frozen=True)
class Finding:
    kind: str
    subject: str
    detail: dict[str, Any] = field(default_factory=dict)


class Channel(Protocol):
    def __call__(self, conn: Any, event: Literal["opened", "resolved"], alert: Row) -> None: ...


CHANNELS: list[Channel] = []


def owner(conn: Any) -> str | None:
    """The organization that runs this installation: the first one created."""
    row = conn.execute("SELECT id FROM tenants ORDER BY created_at, id LIMIT 1").fetchone()
    return str(row["id"]) if row else None


# --- the rules --------------------------------------------------------------------------------

def _stuck_work(conn: Any, tenant: str, minutes: int) -> Iterable[Finding]:
    """Work that should be moving but has recorded nothing for this long. Paused runs and open reviews wait for people."""
    params = {"t": tenant, "m": minutes, "most": MOST}
    for r in conn.execute(
        "SELECT r.id, coalesce((SELECT max(e.created_at) FROM run_events e WHERE e.run_id = r.id), r.created_at) AS moved FROM runs r"
        " WHERE r.tenant_id = %(t)s AND r.status IN ('pending','running','pausing','cancelling') AND r.created_at < now() - make_interval(mins => %(m)s)"
        " AND NOT EXISTS (SELECT 1 FROM run_events e WHERE e.run_id = r.id AND e.created_at > now() - make_interval(mins => %(m)s)) LIMIT %(most)s", params).fetchall():
        yield Finding("stuck_work", str(r["id"]), {"what": "run", "since": r["moved"].isoformat()})
    file = conn.execute("SELECT count(*) AS n, min(created_at) AS since FROM dataset_versions WHERE tenant_id = %(t)s AND status = 'inspecting'"
                        " AND created_at < now() - make_interval(mins => %(m)s)", params).fetchone()
    if file["n"]:
        yield Finding("stuck_work", "files", {"what": "files", "count": file["n"], "since": file["since"].isoformat()})
    fetched = conn.execute("SELECT count(*) AS n, min(created_at) AS since FROM imports WHERE tenant_id = %(t)s AND status IN ('queued','running')"
                           " AND created_at < now() - make_interval(mins => %(m)s)", params).fetchone()
    if fetched["n"]:
        yield Finding("stuck_work", "imports", {"what": "imports", "count": fetched["n"], "since": fetched["since"].isoformat()})
    item = conn.execute("SELECT count(*) AS n, min(created_at) AS since FROM outbox WHERE tenant_id = %(t)s AND done_at IS NULL"
                        " AND created_at < now() - make_interval(mins => %(m)s)", params).fetchone()
    if item["n"]:
        yield Finding("stuck_work", "deliveries", {"what": "deliveries", "count": item["n"], "since": item["since"].isoformat()})


def _repeated_failures(conn: Any, tenant: str, times: int) -> Iterable[Finding]:
    for r in conn.execute("SELECT code, count(*) AS n, max(at) AS last FROM failed_attempts WHERE tenant_id = %(t)s AND at > now() - interval '1 day' GROUP BY code HAVING count(*) >= %(n)s"
                          " ORDER BY n DESC LIMIT %(most)s", {"t": tenant, "n": times, "most": MOST}).fetchall():
        yield Finding("repeated_failures", r["code"], {"count": r["n"], "last": r["last"].isoformat()})


def _component_down(conn: Any, _tenant: str, minutes: int) -> Iterable[Finding]:
    for r in conn.execute("SELECT component, reason, since FROM component_checks WHERE state = 'down' AND since < now() - make_interval(mins => %s) ORDER BY component", (minutes,)).fetchall():
        yield Finding("component_down", r["component"], {"since": r["since"].isoformat(), "reason": r["reason"]})


def _component(conn: Any, name: str) -> dict[str, Any]:
    row = conn.execute("SELECT detail FROM component_checks WHERE component = %s AND state = 'ok'", (name,)).fetchone()
    return row["detail"] if row else {}


def _disk_low(conn: Any, _tenant: str, percent: int) -> Iterable[Finding]:
    disk = _component(conn, "storage")
    if disk.get("disk_total") and disk["disk_free"] / disk["disk_total"] * 100 < percent:
        yield Finding("disk_low", "storage", {"free": disk["disk_free"], "total": disk["disk_total"]})


def _old_signatures(conn: Any, _tenant: str, days: int) -> Iterable[Finding]:
    published = _component(conn, "scanner").get("signatures_at")
    if published and datetime.now(UTC) - datetime.fromisoformat(published) > timedelta(days=days):
        yield Finding("old_signatures", "scanner", {"published": published})


FINDERS = {"stuck_work": _stuck_work, "repeated_failures": _repeated_failures, "component_down": _component_down, "disk_low": _disk_low, "old_signatures": _old_signatures}


# --- opening and closing ----------------------------------------------------------------------

def _tell(conn: Any, event: Literal["opened", "resolved"], alert: Row) -> None:
    log.info(f"alert_{event}", extra={"luna": {"kind": alert["kind"], "alert_id": str(alert["id"])}})
    for channel in CHANNELS:
        channel(conn, event, alert)


def settle(conn: Any, tenant: str, findings: Iterable[Finding]) -> None:
    """Open what is new, refresh what still holds, and close what no longer does."""
    seen = set()
    for f in findings:
        seen.add((f.kind, f.subject))
        row = conn.execute(
            "INSERT INTO alerts (tenant_id, kind, subject, detail) VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, kind, subject) WHERE resolved_at IS NULL"
            " DO UPDATE SET last_seen_at = now(), detail = excluded.detail RETURNING *, xmax = 0 AS fresh", (tenant, f.kind, f.subject, Jsonb(f.detail))).fetchone()
        if row["fresh"]:
            _tell(conn, "opened", row)
    for row in conn.execute("SELECT * FROM alerts WHERE tenant_id = %s AND resolved_at IS NULL", (tenant,)).fetchall():
        if (row["kind"], row["subject"]) not in seen:
            _tell(conn, "resolved", conn.execute("UPDATE alerts SET resolved_at = now() WHERE id = %s RETURNING *", (row["id"],)).fetchone())


def evaluate() -> None:
    with tx() as conn:
        if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtext('luna-alerts')) AS mine").fetchone()["mine"]:
            return  # another dispatcher is doing it
        runs_it = owner(conn)
        rules: dict[str, list[Row]] = {}
        for rule in conn.execute("SELECT * FROM alert_rules").fetchall():
            rules.setdefault(str(rule["tenant_id"]), []).append(rule)
        for tenant, chosen in rules.items():
            active = [r for r in chosen if r["enabled"] and r["kind"] in RULES and (tenant == runs_it or not RULES[r["kind"]].shared)]
            settle(conn, tenant, [f for r in active for f in FINDERS[r["kind"]](conn, tenant, r["threshold"])])
        conn.execute("DELETE FROM alerts WHERE resolved_at < now() - %s", (KEEP,))
