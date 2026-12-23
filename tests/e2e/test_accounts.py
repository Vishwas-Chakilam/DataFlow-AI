"""Real accounts: setup, invitations, roles, permissions and lost passwords."""

from __future__ import annotations

import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest
from client import ApiError, Luna, one_time_token, organization
from conftest import sql


@pytest.fixture(scope="module")
def org():
    return organization("People")


def refused(call, *statuses) -> dict:
    with pytest.raises(ApiError) as caught:
        call()
    assert caught.value.status in statuses, caught.value
    return caught.value.body


def sign_in(email: str, password: str) -> Luna:
    client = Luna(None)
    client.adopt(client.post("/auth/local", {"email": email, "password": password}))
    return client


def person(org, email: str) -> dict:
    return next(p for p in org.admin.get("/people")["people"] if p["email"] == email)


def newcomer(org, role: str, **grants) -> tuple[Luna, str, str]:
    email, password = f"{role}-{secrets.token_hex(3)}@{org.slug}.example", secrets.token_urlsafe(18)
    made = org.admin.post("/people/invitations", {"email": email, "role": role} | grants)
    client = Luna(None)
    client.adopt(client.post("/auth/link/accept", {"token": made["token"], "name": "New person", "password": password}))
    return client, email, password


def test_no_account_exists_that_nobody_created(org):
    assert Luna(None).get("/auth/options") == {"mode": "local", "needs_setup": False, "login_url": None, "label": None}
    assert sql("SELECT count(*) FROM users WHERE issuer <> 'local'") == "0"
    assert one_time_token("setup-link") == ""  # only while nobody has joined
    refused(lambda: Luna(None).post("/auth/dev", {"subject": "x"}), 404, 405)


def test_a_link_works_once_even_when_used_twice_at_the_same_moment(org):
    made = org.admin.post("/people/invitations", {"email": f"race-{secrets.token_hex(3)}@{org.slug}.example", "role": "analyst"})
    assert Luna(None).post("/auth/link", {"token": made["token"]})["organization"] == org.name

    def use(_):
        try:
            Luna(None).post("/auth/link/accept", {"token": made["token"], "name": "Racer", "password": secrets.token_urlsafe(18)})
            return 200
        except ApiError as exc:
            return exc.status

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(use, range(4))) == [200, 410, 410, 410]
    assert made["token"] not in sql("SELECT string_agg(i::text, ' ') FROM invitations i")
    refused(lambda: Luna(None).post("/auth/link", {"token": made["token"]}), 410)


def test_a_bad_password_does_not_use_up_the_link(org):
    made = org.admin.post("/people/invitations", {"email": f"slow-{secrets.token_hex(3)}@{org.slug}.example", "role": "viewer"})
    body = refused(lambda: Luna(None).post("/auth/link/accept", {"token": made["token"], "name": "N", "password": "password1234"}), 422)
    assert body["details"]["fields"][0]["field"] == "password"
    Luna(None).post("/auth/link/accept", {"token": made["token"], "name": "N", "password": secrets.token_urlsafe(18)})


def test_wrong_passwords_and_unknown_people_get_the_same_answer_and_then_a_pause(org):
    _, email, password = newcomer(org, "analyst")
    known = refused(lambda: sign_in(email, "wrong wrong wrong"), 401)
    unknown = refused(lambda: sign_in("nobody@nowhere.example", "wrong wrong wrong"), 401)
    assert known["message"] == unknown["message"]
    for _ in range(4):
        refused(lambda: sign_in(email, "wrong wrong wrong"), 401)
    refused(lambda: sign_in(email, password), 401)  # right, but paused
    sql(f"UPDATE credentials SET locked_until = now() WHERE user_id = (SELECT id FROM users WHERE subject = '{email}')")
    assert sign_in(email.upper(), password).session["role"] == "analyst"


@pytest.mark.parametrize(("role", "allowed"), [
    ("viewer", set()), ("analyst", {"edit"}), ("reviewer", {"edit", "audit"}), ("developer", {"edit", "audit", "operate"}), ("admin", {"edit", "audit", "operate", "people"}),
])
def test_each_role_can_do_its_own_things_and_no_more(org, role, allowed):
    client = org.admin if role == "admin" else Luna(role, "People")
    actions = {
        "edit": lambda: client.project(), "audit": lambda: client.get("/audit"), "operate": lambda: client.get("/operations"), "people": lambda: client.get("/people"),
    }
    for name, action in actions.items():
        if name in allowed:
            action()
        else:
            refused(action, 403)
    if role != "admin":
        me = client.session["user_id"]
        refused(lambda: client.patch(f"/people/{me}", {"role": "admin"}), 403)
        refused(lambda: client.post("/people/invitations", {"email": "x@y.example", "role": "admin"}), 403)
        refused(lambda: client.patch("/organization", {"name": "Taken"}), 403)


def test_a_change_applies_to_an_open_session_and_turning_off_ends_it(org):
    client, email, password = newcomer(org, "viewer")
    refused(client.project, 403)
    who = person(org, email)["id"]
    org.admin.patch(f"/people/{who}", {"role": "developer", "can_access_raw": True})
    client.project()
    assert client.get("/session")["can_access_raw"] is True
    org.admin.patch(f"/people/{who}", {"disabled": True})
    refused(lambda: client.get("/session"), 401)
    refused(lambda: sign_in(email, password), 401)
    refused(lambda: org.admin.post(f"/people/{who}/reset", {}), 409)
    org.admin.patch(f"/people/{who}", {"disabled": False})
    assert sign_in(email, password)


def test_the_last_admin_cannot_be_removed(org):
    me = org.admin.session["user_id"]
    refused(lambda: org.admin.patch(f"/people/{me}", {"role": "viewer"}), 409)
    refused(lambda: org.admin.patch(f"/people/{me}", {"disabled": True}), 409)


def test_an_admin_of_one_organization_cannot_touch_another(org):
    other = organization("Second").admin
    who = org.admin.session["user_id"]
    refused(lambda: other.patch(f"/people/{who}", {"role": "viewer"}), 404)
    refused(lambda: other.post(f"/people/{who}/reset", {}), 404)
    assert who not in [p["id"] for p in other.get("/people")["people"]]


def test_a_new_password_ends_every_other_session(org):
    client, email, password = newcomer(org, "analyst")
    elsewhere = sign_in(email, password)
    refused(lambda: client.post("/account/password", {"current": "not the one I use", "new": secrets.token_urlsafe(18)}), 401)
    changed = secrets.token_urlsafe(18)
    client.adopt(client.post("/account/password", {"current": password, "new": changed}))
    assert client.get("/session")
    refused(lambda: elsewhere.get("/session"), 401)

    link = org.admin.post(f"/people/{person(org, email)['id']}/reset", {})
    assert Luna(None).post("/auth/link", {"token": link["token"]})["email"] == email
    after = secrets.token_urlsafe(18)
    Luna(None).post("/auth/link/accept", {"token": link["token"], "password": after})
    refused(lambda: client.get("/session"), 401)
    refused(lambda: sign_in(email, changed), 401)
    assert sign_in(email, after)


def test_an_admin_sets_the_rules_and_they_apply_to_the_next_run(org):
    policy = org.admin.get("/session")["policy"]
    changed = org.admin.patch("/organization", {"name": f"{org.name} Ltd", "policy": policy | {"allow_training": False, "min_group_size": 25}})
    assert changed["tenant_name"] == f"{org.name} Ltd" and changed["policy"]["min_group_size"] == 25
    assert Luna("analyst", "People").session["policy"]["allow_training"] is False
    refused(lambda: org.admin.patch("/organization", {"policy": policy | {"min_group_size": 1}}), 422)
    org.admin.patch("/organization", {"name": org.name, "policy": policy})


def test_passwords_and_tokens_are_never_recorded(org):
    _, email, password = newcomer(org, "analyst")
    for table in ("audit_events", "credentials", "users", "sessions"):
        assert password not in sql(f"SELECT string_agg(t::text, ' ') FROM {table} t")
    assert email not in sql("SELECT string_agg(t::text, ' ') FROM audit_events t")
