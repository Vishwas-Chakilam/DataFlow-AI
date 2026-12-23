"""Password storage and the rules for choosing one."""

import pytest
from pydantic import ValidationError

from luna_domain.errors import LunaError
from luna_platform import accounts
from luna_platform.settings import AccessRule

GOOD = "amber tractor violin 42"


def test_a_password_is_stored_as_a_salted_hash():
    first, second = accounts.hash_password(GOOD), accounts.hash_password(GOOD)
    assert first != second and GOOD not in first
    assert accounts.verify_password(GOOD, first) and accounts.verify_password(GOOD, second)
    assert not accounts.verify_password(GOOD + " ", first) and not accounts.verify_password("anything", accounts.NOBODY)


@pytest.mark.parametrize("password", ["short", "aaaaaaaaaaaaaaaa", "password1234", "Password123456", "qwerty123456", "ana.example.2026", "x" * 201])
def test_easy_passwords_are_refused(password):
    with pytest.raises(LunaError):
        accounts.check_password(password, "ana.example@first.example")


def test_a_long_phrase_is_accepted():
    accounts.check_password(GOOD, "ana@first.example")


@pytest.mark.parametrize(("typed", "stored"), [(" Ana@First.Example ", "ana@first.example"), ("a+b@sub.first.example", "a+b@sub.first.example")])
def test_emails_are_compared_without_case(typed, stored):
    assert accounts.clean_email(typed) == stored


@pytest.mark.parametrize("bad", ["", "ana", "ana@first", "ana @first.example", "<ana@first.example>", "a@b@first.example"])
def test_broken_emails_are_refused(bad):
    with pytest.raises(LunaError):
        accounts.clean_email(bad)


def test_an_old_sign_in_rule_does_not_make_anyone_an_admin():
    with pytest.raises(ValidationError, match="operator no longer exists. Choose admin .* or developer"):
        AccessRule(value="g", tenant="t", role="operator")
