"""Carry deletions and changes of access across a restore, so restored backups do not revive deleted data or access.

    python -m luna_platform.deletions export            writes the ledger to stdout
    python -m luna_platform.deletions reapply < ledger  applies each one again, ends every session and cancels open one-time links
"""

from __future__ import annotations

import json
import sys
from typing import Any
from uuid import UUID

from luna_domain.contracts import Role

from .db import Row, audit, enqueue, tx
from .memory import forget_datasets
from .triggers import detach, sync

# What people took away by other means than deleting a dataset. The audit log is append-only, so it remembers all of it.
WITHDRAWN = ("connection.delete", "connection_host.remove", "import_source.delete", "trigger.delete", "trigger.token_replace", "trigger.token_revoke")
ACCOUNTS = ("member.change", "password.change", "password.reset")
SETUP = ("model.change", "model.remove", "memory.store_key_changed", "memory.store_stopped", "memory.store_in_use", "memory.store_emptied", "memory.store_abandoned",
         "plugin.removed", "skill.deleted")
# Only the last switch counts. What was switched on since the backup stays as the backup has it, because its contents may have changed in between.
OFF = ("model.disable", "memory.switched_off", "plugin.disabled", "skill.disabled")
ON = ("model.enable", "memory.switched_on", "plugin.enabled", "skill.enabled")
AGAIN = "access.withdrawn_again"  # carried on too, so that restoring the same backup twice does not lose them


def export() -> list[Row]:
    with tx() as conn:
        rows = conn.execute("SELECT tenant_id, dataset_version_id, requested_by FROM deletions ORDER BY requested_at").fetchall()
        withdrawn = conn.execute(
            "SELECT id AS event, tenant_id, CASE WHEN action = %s THEN detail->>'action' ELSE action END AS action, object_id, detail - 'action' AS detail"
            " FROM audit_events WHERE action = ANY(%s) ORDER BY id", (AGAIN, [*WITHDRAWN, *ACCOUNTS, *SETUP, *OFF, *ON, AGAIN])).fetchall()
    return [{k: v if k == "detail" else str(v) for k, v in row.items()} for row in [*rows, *withdrawn]]


def _change_member(conn: Any, item: Row) -> int:
    """Repeat what an admin decided about one person. Whatever cannot be repeated exactly turns the account off."""
    detail, person = item.get("detail") or {}, (item["tenant_id"], item["object_id"])
    known = {"role": lambda v: v in set(Role), "can_access_raw": lambda v: isinstance(v, bool), "can_download_models": lambda v: isinstance(v, bool), "disabled": lambda v: isinstance(v, bool)}
    if not detail or not all(k in known and known[k](v) for k, v in detail.items()):
        detail = {"disabled": True}
        print(f"The account {item['object_id']} is turned off, because a change to it cannot be repeated exactly. An admin can check it and turn it on.", file=sys.stderr)
    off = detail.get("disabled")
    return conn.execute(
        """UPDATE memberships SET role = coalesce(%s, role), can_access_raw = coalesce(%s, can_access_raw), can_download_models = coalesce(%s, can_download_models),
                  disabled_at = CASE WHEN %s::boolean IS NULL THEN disabled_at WHEN %s::boolean THEN coalesce(disabled_at, now()) END
            WHERE tenant_id = %s AND user_id = %s""",
        (detail.get("role"), detail.get("can_access_raw"), detail.get("can_download_models"), off, off, *person)).rowcount


def _change_model(conn: Any, item: Row) -> int:
    """Repeat a change of the model connection, without a key that was replaced. A connection that needs a new test stays off."""
    now, new = conn.execute("SELECT * FROM model_connections WHERE tenant_id = %s", (item["tenant_id"],)).fetchone(), item.get("detail") or {}
    if now is None:
        return 0
    place, tested = ("provider", "address"), ("model", "effort", "private_approved")
    choices = ("share_categories", "use_for_planning", "daily_questions", "monthly_tokens")
    if not {*place, *tested, *choices, "key_entered"} <= set(new):
        return conn.execute("DELETE FROM model_connections WHERE tenant_id = %s", (item["tenant_id"],)).rowcount
    same_key = not new["key_entered"] and all(now[k] == new[k] for k in place)
    if not same_key:
        conn.execute("UPDATE model_connections SET secret = NULL, key_id = NULL WHERE tenant_id = %s", (item["tenant_id"],))
    if not same_key or any(now[k] != new[k] for k in tested):
        conn.execute("UPDATE model_connections SET enabled = false, tested_revision = NULL, test_result = NULL, tested_at = NULL WHERE tenant_id = %s", (item["tenant_id"],))
    return conn.execute(
        """UPDATE model_connections SET provider = %s, address = %s, model = %s, effort = %s, private_approved = %s, share_categories = %s, use_for_planning = %s,
                  daily_questions = %s, monthly_tokens = %s, updated_at = now() WHERE tenant_id = %s""", (*(new[k] for k in (*place, *tested, *choices)), item["tenant_id"])).rowcount


def _change_store(conn: Any, item: Row) -> int:
    """Leave an outside memory store in the state it had reached. One that is still being emptied is emptied by the memory service."""
    found, emptying = (item["object_id"], item["tenant_id"]), "UPDATE memory_stores SET status = 'removing', stopped_at = now(), next_at = now(), attempts = 0"
    match item["action"]:
        case "memory.store_in_use":  # it replaced the one that was in use before
            return conn.execute(f"{emptying} WHERE id <> %s AND tenant_id = %s AND status = 'active'", found).rowcount  # noqa: S608  fixed text
        case "memory.store_stopped":
            return conn.execute(f"{emptying} WHERE id = %s AND tenant_id = %s AND status IN ('indexing', 'active')", found).rowcount  # noqa: S608  fixed text
        case "memory.store_key_changed":  # an admin enters the new key again
            return conn.execute("UPDATE memory_stores SET secret = NULL, key_id = NULL WHERE id = %s AND tenant_id = %s AND secret IS NOT NULL", found).rowcount
    ended = "removed" if item["action"] == "memory.store_emptied" else "abandoned"
    done = conn.execute("UPDATE memory_stores SET status = %s, secret = NULL, key_id = NULL, stopped_at = coalesce(stopped_at, now()), ended_at = now()"
                        " WHERE id = %s AND tenant_id = %s AND status IN ('indexing', 'active', 'removing')", (ended, *found)).rowcount
    if done:
        conn.execute("DELETE FROM memory_sync WHERE store_id = %s", (item["object_id"],))
    return done


def _switch_off(conn: Any, item: Row) -> int:
    found = (item["object_id"], item["tenant_id"])
    match item["action"]:
        case "model.disable":
            return conn.execute("UPDATE model_connections SET enabled = false WHERE tenant_id = %s AND enabled", (item["tenant_id"],)).rowcount
        case "plugin.disabled":
            return conn.execute("UPDATE plugins SET enabled = false, revision = revision + 1, updated_at = now() WHERE id = %s AND tenant_id = %s AND enabled", found).rowcount
        case "skill.disabled":
            return conn.execute("UPDATE skills SET enabled = false, revision = revision + 1, updated_at = now() WHERE id = %s AND tenant_id = %s AND enabled", found).rowcount
    # Memory is on while it has no settings. Somebody has to be named, and whoever switched it off may be newer than the backup.
    return conn.execute(
        """INSERT INTO memory_settings (tenant_id, enabled, updated_by)
             SELECT tenant_id, false, user_id FROM memberships WHERE tenant_id = %s ORDER BY role = 'admin' DESC, user_id LIMIT 1
           ON CONFLICT (tenant_id) DO UPDATE SET enabled = false, updated_at = now(), revision = memory_settings.revision + 1 WHERE memory_settings.enabled""", (item["tenant_id"],)).rowcount


def _withdraw(conn: Any, item: Row) -> bool:
    """Take away again what a restore brought back. False if the backup already knew."""
    tenant, action, found = item["tenant_id"], item["action"], (item["object_id"], item["tenant_id"])
    if conn.execute("SELECT 1 FROM audit_events WHERE id = %s AND tenant_id = %s AND object_id = %s", (item["event"], tenant, item["object_id"])).fetchone():
        return False
    match action:
        case "connection.delete":
            detach(conn, tenant, [r["id"] for r in conn.execute("SELECT id FROM import_sources WHERE connection_id = %s AND tenant_id = %s", found).fetchall()])
            done = conn.execute("DELETE FROM connections WHERE id = %s AND tenant_id = %s", found).rowcount
        case "import_source.delete":
            detach(conn, tenant, [UUID(item["object_id"])])
            done = conn.execute("DELETE FROM import_sources WHERE id = %s AND tenant_id = %s", found).rowcount
        case "connection_host.remove":
            done = conn.execute("DELETE FROM approved_hosts WHERE id = %s AND tenant_id = %s", found).rowcount
        case "trigger.delete":
            done = conn.execute("DELETE FROM triggers WHERE id = %s AND tenant_id = %s", found).rowcount
            if done:
                sync(conn, tenant, item["object_id"], "deleted")  # the restored schedule goes as well
        case "member.change":
            done = _change_member(conn, item)
        case "password.change" | "password.reset":  # the earlier password must not work again; the person needs a new link
            done = conn.execute("DELETE FROM credentials c USING memberships m WHERE c.user_id = m.user_id AND m.user_id = %s AND m.tenant_id = %s", found).rowcount
        case "trigger.token_replace" | "trigger.token_revoke":  # an earlier token must not work again; a new one is a click away
            done = conn.execute("UPDATE triggers SET token_hash = NULL WHERE id = %s AND tenant_id = %s AND token_hash IS NOT NULL", found).rowcount
        case "model.change":
            done = _change_model(conn, item)
        case "model.remove":
            done = conn.execute("DELETE FROM model_connections WHERE tenant_id = %s", (tenant,)).rowcount
        case "plugin.removed":  # its skill goes with it
            done = conn.execute("DELETE FROM plugins WHERE id = %s AND tenant_id = %s", found).rowcount
        case "skill.deleted":
            done = conn.execute("DELETE FROM skills WHERE id = %s AND tenant_id = %s", found).rowcount
        case _ if action.startswith("memory.store_"):
            done = _change_store(conn, item)
        case _ if action in OFF:
            done = _switch_off(conn, item)
        case _:
            raise ValueError(f"The list of deletions holds {action!r}, which this version does not know. Use the version that wrote it.")
    if done:
        audit(conn, tenant, None, AGAIN, action.partition(".")[0], item["object_id"], {**(item.get("detail") or {}), "action": action})
    return bool(done)


def reapply(ledger: list[Row]) -> int:
    count = 0
    last_switch = {(i["tenant_id"], i["object_id"], i["action"].partition(".")[0]): i["event"] for i in ledger if i.get("action") in (*OFF, *ON)}
    with tx() as conn:
        conn.execute("DELETE FROM sessions")  # some of them ended after the backup, and no record says which
        conn.execute("DELETE FROM invitations WHERE used_at IS NULL")  # the same for links that were used, replaced or withdrawn
        for item in ledger:
            if item.get("action") in ON or item.get("action") in OFF and last_switch[item["tenant_id"], item["object_id"], item["action"].partition(".")[0]] != item["event"]:
                continue
            if "action" in item:
                count += _withdraw(conn, item)
                continue
            tenant, version = item["tenant_id"], item["dataset_version_id"]
            restored = conn.execute(
                "UPDATE dataset_versions SET status = 'deleted', deleted_at = coalesce(deleted_at, now()), inspection = NULL"
                " WHERE id = %s AND tenant_id = %s", (version, tenant),
            ).rowcount
            if not restored:  # the backup is older than this dataset
                continue
            forget_datasets(conn, tenant, [version])  # in the same transaction, so a restored memory is never recalled
            conn.execute("INSERT INTO deletions (tenant_id, dataset_version_id, requested_by) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                         (tenant, version, item["requested_by"]))
            enqueue(conn, tenant, "delete_dataset", version)
            # Files may have come back even when the record already said deleted, so always run it again.
            conn.execute("UPDATE outbox SET done_at = NULL, available_at = now() WHERE topic = 'delete_dataset' AND key = %s", (version,))
            audit(conn, tenant, None, "dataset.delete_reapplied", "dataset_version", version)
            count += 1
    return count


def without_admin() -> list[str]:
    """Organizations that nobody can administer any more, for example because the only admin joined after the backup."""
    with tx() as conn:
        rows = conn.execute("""SELECT slug FROM tenants t WHERE EXISTS (SELECT 1 FROM memberships WHERE tenant_id = t.id)
                                AND NOT EXISTS (SELECT 1 FROM memberships WHERE tenant_id = t.id AND role = 'admin' AND disabled_at IS NULL) ORDER BY slug""").fetchall()
    return [r["slug"] for r in rows]


if __name__ == "__main__":
    if sys.argv[1:] == ["export"]:
        json.dump(export(), sys.stdout)
    elif sys.argv[1:] == ["reapply"]:
        print({"reapplied": reapply(json.load(sys.stdin)), "organizations_without_an_admin": without_admin()})
    else:
        sys.exit(__doc__)
