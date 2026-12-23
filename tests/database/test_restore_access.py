"""A restored backup must not give anyone access that was taken away after it was made."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from types import SimpleNamespace

import psycopg
import pytest

from luna_api import accounts as api
from luna_api import assistant, assistant_schemas, plugins, skills
from luna_api import memory as memory_api
from luna_api import schemas as s
from luna_domain import plugin_format
from luna_domain.contracts import Role
from luna_domain.errors import LunaError
from luna_memory.main import Service
from luna_platform import accounts, deletions, stores
from luna_platform.db import tx
from luna_platform.identity import Principal

PASSWORD, NEW = "amber tractor violin 42", "copper lantern meadow 77"
TABLES = ("memberships", "credentials", "invitations", "sessions", "model_connections", "memory_settings", "memory_stores", "plugins", "skills", "skill_versions")


@pytest.fixture
def org(database):
    """An organization with an admin and one person for each test, and a way to go back to an earlier moment."""
    name = uuid.uuid4().hex[:8]

    def join(token, email, organization=None):
        return accounts.accept(token, PASSWORD, "Test person", email, organization)

    with tx() as conn:
        _, token = accounts.issue(conn, "organization", accounts.SETUP)
    boss = join(token, f"boss-{name}@first.example", f"Org {name}")
    admin = Principal(boss.tenant_id, "Org", boss.user_id, "Boss", Role.ADMIN, True, True, "", b"")

    def invite(who, role="analyst"):
        return api.invite(s.InvitationCreate(email=f"{who}-{name}@first.example", role=role, can_access_raw=True, can_download_models=True), admin)

    def change(user_id, **values):
        return api.change_person(uuid.UUID(user_id), s.PersonChange(**values), admin)

    def back_up():
        with tx() as conn:
            rows = {t: [r["row"] for r in conn.execute(f"SELECT to_jsonb(x)::text AS row FROM {t} x").fetchall()] for t in TABLES}
            return rows, conn.execute("SELECT max(id) AS id FROM audit_events").fetchone()["id"]

    def restore(copy):
        rows, last = copy
        with psycopg.connect(database) as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute("DELETE FROM audit_events WHERE id > %s", (last,))
            for table in TABLES:
                conn.execute(f"DELETE FROM {table}")
                for row in rows[table]:
                    conn.execute(f"INSERT INTO {table} SELECT * FROM jsonb_populate_record(NULL::{table}, %s::jsonb)", (row,))

    def member(user_id):
        with tx() as conn:
            return conn.execute("SELECT role, can_access_raw, can_download_models, disabled_at IS NOT NULL AS off FROM memberships WHERE user_id = %s", (user_id,)).fetchone()

    def ledger():
        return [i for i in json.loads(json.dumps(deletions.export())) if i["tenant_id"] == boss.tenant_id]

    pat = join(invite("pat").token, None)
    return SimpleNamespace(admin=admin, boss=boss, pat=pat, email=lambda who: f"{who}-{name}@first.example", invite=invite, change=change, join=join,
                           back_up=back_up, restore=restore, member=member, ledger=ledger)


def signs_in(email, password):
    try:
        return bool(accounts.sign_in(email, password))
    except LunaError:
        return False


def test_an_account_turned_off_stays_off_even_when_the_backup_is_restored_twice(org):
    copy = org.back_up()
    org.change(org.pat.user_id, disabled=True)
    first = org.ledger()
    org.restore(copy)
    assert signs_in(org.email("pat"), PASSWORD)  # what a restore alone would do
    assert deletions.reapply(first) == 1 and org.member(org.pat.user_id)["off"] and not signs_in(org.email("pat"), PASSWORD)
    second = org.ledger()  # written by the restored copy, which knows this only from the first list
    org.restore(copy)
    assert deletions.reapply(second) == 1 and org.member(org.pat.user_id)["off"]


def test_roles_and_permissions_end_as_the_admin_last_left_them(org):
    org.change(org.pat.user_id, role="admin")
    copy = org.back_up()
    org.change(org.pat.user_id, role="developer", can_download_models=False)
    org.change(org.pat.user_id, role="viewer")
    org.change(org.pat.user_id, disabled=True)
    org.change(org.pat.user_id, disabled=False)
    ledger = org.ledger()
    org.restore(copy)
    assert org.member(org.pat.user_id)["role"] == "admin"
    assert deletions.reapply(ledger) == 4  # the change before the backup is not repeated
    assert org.member(org.pat.user_id) == {"role": "viewer", "can_access_raw": True, "can_download_models": False, "off": False}


@pytest.mark.parametrize("detail", [{}, {"role": "operator"}, {"role": "viewer", "new_permission": True}, {"disabled": "no"}])
def test_a_change_that_cannot_be_repeated_turns_the_account_off(org, detail, capsys):
    item = {"event": "999999999", "tenant_id": org.boss.tenant_id, "action": "member.change", "object_id": org.pat.user_id, "detail": detail}
    assert deletions.reapply([item]) == 1
    assert org.member(org.pat.user_id)["off"] and "is turned off" in capsys.readouterr().err


@pytest.mark.parametrize("how", ["change", "reset"])
def test_an_earlier_password_does_not_work_again(org, how):
    copy = org.back_up()
    with tx() as conn:
        if how == "change":  # what the account page does after it has checked the current password
            accounts.set_password(conn, org.pat.user_id, NEW)
            deletions.audit(conn, org.pat.tenant_id, org.pat.user_id, "password.change", "user", org.pat.user_id)
    if how == "reset":
        accounts.accept(api.reset_password(uuid.UUID(org.pat.user_id), org.admin).token, NEW, "", None, None)
    ledger = org.ledger()
    org.restore(copy)
    assert signs_in(org.email("pat"), PASSWORD)
    assert deletions.reapply(ledger) == 1 and not signs_in(org.email("pat"), PASSWORD) and not signs_in(org.email("pat"), NEW)
    assert signs_in(org.email("boss"), PASSWORD)  # nobody else is affected
    accounts.accept(api.reset_password(uuid.UUID(org.pat.user_id), org.admin).token, NEW, "", None, None)
    assert signs_in(org.email("pat"), NEW)


def test_one_time_links_and_sessions_do_not_come_back(org):
    joined, replaced, reset = org.invite("lee"), org.invite("kim"), api.reset_password(uuid.UUID(org.pat.user_id), org.admin)
    with tx() as conn:
        conn.execute("INSERT INTO sessions (token_hash, tenant_id, user_id, csrf_token, expires_at) VALUES (%s, %s, %s, 'x', now() + interval '1 hour')", (uuid.uuid4().bytes, org.pat.tenant_id, org.pat.user_id))
    copy = org.back_up()
    lee = org.join(joined.token, None)
    org.change(lee.user_id, disabled=True)
    org.invite("kim")
    ledger = org.ledger()
    org.restore(copy)
    with tx() as conn:  # the person joined after the backup, so the restored copy does not know them
        conn.execute("DELETE FROM users WHERE id = %s AND NOT EXISTS (SELECT 1 FROM audit_events WHERE actor_id = %s)", (lee.user_id, lee.user_id))
    deletions.reapply(ledger)
    for token in (joined.token, replaced.token, reset.token):
        with pytest.raises(LunaError, match="used or has expired"):
            org.join(token, None)
    with tx() as conn:
        assert conn.execute("SELECT count(*) AS n FROM sessions").fetchone()["n"] == 0


def test_an_organization_left_without_an_admin_is_named(org):
    copy = org.back_up()
    org.change(org.pat.user_id, role="admin")
    ledger = [{"event": "999999999", "tenant_id": org.boss.tenant_id, "action": "member.change", "object_id": org.boss.user_id, "detail": {"disabled": True}}]
    org.restore(copy)
    with tx() as conn:
        slug = conn.execute("SELECT slug FROM tenants WHERE id = %s", (org.boss.tenant_id,)).fetchone()["slug"]
    assert slug not in deletions.without_admin()
    done = subprocess.run([sys.executable, "-m", "luna_platform.deletions", "reapply"], input=json.dumps(ledger), capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": "packages"})
    assert done.returncode == 0 and slug in done.stdout, done.stderr


def test_an_unknown_entry_stops_the_restore(org):
    with pytest.raises(ValueError, match="does not know"):
        deletions.reapply([{"event": "999999999", "tenant_id": org.boss.tenant_id, "action": "something.new", "object_id": org.pat.user_id}])


# --- what an admin set up for everyone ------------------------------------------------------------

KEY = "sk-first-secret"


def rows(table, org):
    with tx() as conn:
        return conn.execute(f"SELECT * FROM {table} WHERE tenant_id = %s", (org.boss.tenant_id,)).fetchall()


@pytest.fixture
def model(org, monkeypatch):
    """A connected, tested and enabled model, with functions that do what its page does."""
    monkeypatch.setenv("LUNA_SEAL_KEY", "cd" * 32)

    def save(**values):
        now = rows("model_connections", org)
        fields = {"provider": "anthropic", "model": "model-one", "share_categories": True, "use_for_planning": True, "daily_questions": 50, "monthly_tokens": 50_000}
        assistant.change_model(assistant_schemas.ModelConnectionChange(expected_revision=now[0]["revision"] if now else None, **fields | values), org.admin)

    def switch(on):
        with tx() as conn:  # the test needs the provider
            conn.execute("UPDATE model_connections SET tested_revision = revision WHERE tenant_id = %s", (org.boss.tenant_id,))
        assistant.switch_model(assistant_schemas.ModelSwitch(enabled=on), org.admin)

    save(key=KEY)
    switch(True)
    return SimpleNamespace(save=save, switch=switch, row=lambda: next(iter(rows("model_connections", org)), None))


def replay(org, copy):
    ledger = org.ledger()
    org.restore(copy)
    return deletions.reapply(ledger)


def test_a_removed_model_and_its_key_stay_removed(org, model):
    copy = org.back_up()
    assistant.remove_model(org.admin)
    ledger = org.ledger()
    org.restore(copy)
    assert model.row()["enabled"] and model.row()["secret"]
    assert deletions.reapply(ledger) == 1 and model.row() is None
    second = org.ledger()
    org.restore(copy)
    assert deletions.reapply(second) == 1 and model.row() is None


def test_a_model_that_was_switched_off_stays_off(org, model):
    copy = org.back_up()
    model.switch(True)
    model.switch(False)
    assert replay(org, copy) == 1 and not model.row()["enabled"] and model.row()["secret"]


def test_a_model_that_was_switched_off_and_on_again_stays_on(org, model):
    copy = org.back_up()
    model.switch(False)
    model.switch(True)
    assert replay(org, copy) == 0 and model.row()["enabled"]


def test_a_model_that_was_off_in_the_backup_is_not_switched_on(org, model):
    model.switch(False)
    copy = org.back_up()
    model.switch(True)
    assert replay(org, copy) == 0 and not model.row()["enabled"]


def test_fewer_things_are_sent_to_the_model_after_a_restore_too(org, model):
    copy = org.back_up()
    model.save(share_categories=False, use_for_planning=False, daily_questions=5)
    assert replay(org, copy) == 1
    row = model.row()
    assert (row["share_categories"], row["use_for_planning"], row["daily_questions"], row["enabled"], bool(row["secret"])) == (False, False, 5, True, True)


@pytest.mark.parametrize(("change", "keeps_key"), [({"key": "sk-second-secret"}, False), ({"provider": "openai", "key": "sk-other"}, False), ({"model": "model-two"}, True)])
def test_a_replaced_key_or_model_is_not_used_again(org, model, change, keeps_key):
    copy = org.back_up()
    model.save(**change)
    model.switch(True)
    assert replay(org, copy) == 1
    row = model.row()
    assert not row["enabled"] and row["tested_revision"] is None and bool(row["secret"]) == keeps_key
    assert row["provider"] == change.get("provider", "anthropic") and row["model"] == change.get("model", "model-one")


def test_a_model_change_that_cannot_be_repeated_removes_the_connection(org, model):
    item = {"event": "999999999", "tenant_id": org.boss.tenant_id, "action": "model.change", "object_id": org.boss.tenant_id, "detail": {"provider": "openai"}}
    assert deletions.reapply([item]) == 1 and model.row() is None


def outside_store(org, host="one.example", active=True):
    with tx() as conn:
        id_ = stores.add(conn, org.boss.tenant_id, org.boss.user_id, kind="qdrant", address=(host, 6333, True), key=KEY, collection="c", agreed=stores.statement("qdrant", host))
        if active:
            conn.execute("UPDATE memory_stores SET status = 'active' WHERE id = %s", (id_,))
    return id_


def test_a_stopped_memory_store_is_emptied_and_one_that_is_empty_is_not_contacted(org):
    id_ = outside_store(org)
    copy = org.back_up()
    with tx() as conn:
        stores.stop(conn, org.boss.tenant_id, org.boss.user_id, id_)
    assert replay(org, copy) == 1
    row = rows("memory_stores", org)[0]
    assert row["status"] == "removing" and row["stopped_at"] and row["secret"]  # the key is needed to delete what is there
    Service._emptied(row)
    assert replay(org, copy) == 2
    row = rows("memory_stores", org)[0]
    assert row["status"] == "removed" and row["secret"] is None and row["ended_at"]


def test_a_given_up_memory_store_keeps_no_key(org):
    id_ = outside_store(org)
    copy = org.back_up()
    with tx() as conn:
        stores.stop(conn, org.boss.tenant_id, org.boss.user_id, id_)
        stores.abandon(conn, org.boss.tenant_id, org.boss.user_id, id_)
    assert replay(org, copy) == 2
    assert [(r["status"], r["secret"]) for r in rows("memory_stores", org)] == [("abandoned", None)]


def test_a_replaced_memory_store_or_key_does_not_come_back(org):
    first = outside_store(org)
    copy = org.back_up()
    with tx() as conn:
        stores.renew_key(conn, org.boss.tenant_id, org.boss.user_id, first, "another")
    assert replay(org, copy) == 1 and [(r["status"], r["secret"]) for r in rows("memory_stores", org)] == [("active", None)]
    org.restore(copy)
    second = outside_store(org, "two.example", active=False)
    with tx() as conn:
        Service._switch(conn, conn.execute("SELECT * FROM memory_stores WHERE id = %s", (second,)).fetchone())
    assert replay(org, copy) == 1  # the new store is newer than the backup, so the built-in search is used
    assert [(r["id"], r["status"]) for r in rows("memory_stores", org)] == [(first, "removing")]


def test_memory_that_was_switched_off_stays_off(org):
    def switch(on):
        now = rows("memory_settings", org)
        memory_api.switch_memory(memory_api.MemorySwitch(enabled=on, expected_revision=now[0]["revision"] if now else 0), org.admin)

    copy = org.back_up()
    switch(False)
    assert replay(org, copy) == 1 and [r["enabled"] for r in rows("memory_settings", org)] == [False]
    switch(True)
    copy = org.back_up()
    switch(False)
    assert replay(org, copy) == 1 and [r["enabled"] for r in rows("memory_settings", org)] == [False]


def test_removed_and_switched_off_skills_and_plugins_stay_that_way(org):
    def skill(name):
        return skills.create_skill(skills.SkillCreate(name=name, description="Use it for tests.", instructions="Count by month."), org.admin)

    gone, off, back_on, kept = skill("gone"), skill("off"), skill("back-on"), skill("kept")
    plugin = plugins.install_plugin(plugins.PluginInstall(manifest=plugin_format.STARTER), org.admin)
    before = {r["id"] for r in rows("skills", org)}
    copy = org.back_up()
    skills.delete_skill(gone.id, org.admin, gone.revision)
    skills.switch_skill(off.id, skills.Switch(enabled=False, expected_revision=off.revision), org.admin)
    again = skills.switch_skill(back_on.id, skills.Switch(enabled=False, expected_revision=back_on.revision), org.admin)
    skills.switch_skill(back_on.id, skills.Switch(enabled=True, expected_revision=again.revision), org.admin)
    plugins.switch_plugin(plugin.id, plugins.Switch(enabled=False, expected_revision=plugin.revision), org.admin)
    assert replay(org, copy) == 3
    assert {r["name"]: r["enabled"] for r in rows("skills", org) if r["plugin_id"] is None} == {"off": False, "back-on": True, "kept": True} and kept.id in before
    row = rows("plugins", org)[0]
    assert not row["enabled"]
    plugins.remove_plugin(plugin.id, org.admin, row["revision"])
    assert replay(org, copy) == 4
    assert rows("plugins", org) == [] and all(r["plugin_id"] is None for r in rows("skills", org))


def test_nothing_reaches_another_organization(org, model):
    item = {"event": "999999999", "tenant_id": str(uuid.uuid4()), "object_id": org.boss.tenant_id}
    assert deletions.reapply([item | {"action": a} for a in ("model.remove", "model.disable", "memory.switched_off", "plugin.removed", "skill.deleted", "memory.store_in_use")]) == 0
    assert model.row()["enabled"]
