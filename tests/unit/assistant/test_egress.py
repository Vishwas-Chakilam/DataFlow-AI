"""Where the agent service may connect."""

from __future__ import annotations

import ipaddress

import httpx
import pytest

from luna_assistant import egress
from luna_domain.assistant import unverified_figures
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.addresses import Address, parse

OUTSIDE, INSIDE = "93.184.215.14", "192.168.1.20"


@pytest.fixture
def names(monkeypatch):
    known: dict[str, list[str]] = {}

    def lookup(host: str, _port: int) -> list[egress.IP]:
        if host not in known:
            raise OSError
        return [ipaddress.ip_address(a) for a in known[host]]

    monkeypatch.setattr(egress, "_lookup", lookup)
    monkeypatch.setattr(egress, "_attached", lambda: [ipaddress.ip_network("172.20.0.0/16"), ipaddress.ip_network("172.21.0.0/16")])
    known["postgres"] = ["172.20.0.5"]
    egress.own_networks.cache_clear()
    yield known
    egress.own_networks.cache_clear()


def at(host: str, secure: bool = True) -> Address:
    return Address(f"https://{host}/v1", host, 443, secure)


@pytest.mark.parametrize("found", [["127.0.0.1"], ["169.254.169.254"], ["100.100.100.200"], ["168.63.129.16"], ["172.20.0.9"], ["::1"], ["::ffff:127.0.0.1"], ["64:ff9b::7f00:1"], ["fd00:ec2::254"], ["0.0.0.0"],
                                   [OUTSIDE, "127.0.0.1"], ["fe80::1"]])
def test_protected_addresses_are_refused_even_with_every_approval(names, found):
    names["model.example"] = found
    with pytest.raises(LunaError) as refused:
        egress.check(at("model.example"), allow_public=True, allow_private=True)
    assert refused.value.code is ErrorCode.POLICY_DENIED


def test_outside_needs_the_rule_and_inside_needs_the_admin(names):
    names |= {"out.example": [OUTSIDE], "in.example": [INSIDE], "both.example": [OUTSIDE, INSIDE], "host.docker.internal": ["172.21.0.1"]}
    assert egress.check(at("out.example"), allow_public=True, allow_private=False) == OUTSIDE
    assert egress.check(at("in.example", False), allow_public=False, allow_private=True) == INSIDE
    assert egress.check(at("host.docker.internal", False), allow_public=False, allow_private=True) == "172.21.0.1"
    for host, public, private, secure in (("out.example", False, True, True), ("in.example", True, False, True), ("both.example", True, False, True), ("both.example", False, True, True), ("out.example", True, True, False)):
        with pytest.raises(LunaError):
            egress.check(at(host, secure), allow_public=public, allow_private=private)


async def test_a_client_only_reaches_its_own_address(names):
    names["out.example"] = [OUTSIDE]
    async with egress.client(httpx, at("out.example"), allow_public=True, allow_private=False) as http:
        for url in ("https://elsewhere.example/v1", "http://out.example/v1", "https://out.example:8443/v1"):
            with pytest.raises(LunaError):
                await http.get(url)


async def test_a_name_that_changes_its_answer_is_checked_again(names, monkeypatch):
    names["out.example"] = [OUTSIDE]
    reached = []

    async def send(_self, request):
        reached.append(request.url.host)
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with egress.client(httpx, at("out.example"), allow_public=True, allow_private=False) as http:
        await http.get("https://out.example/v1")
        names["out.example"] = ["127.0.0.1"]
        await http.get("https://out.example/v1")  # still the address that was checked
        monkeypatch.setattr(egress, "RECHECK_SECONDS", -1)
        with pytest.raises(LunaError):
            await http.get("https://out.example/v1")
    assert reached == [OUTSIDE, OUTSIDE]


@pytest.mark.parametrize(("given", "url"), [("http://host.docker.internal:11434", "http://host.docker.internal:11434/v1"), ("http://192.168.1.20:8000/v1/", "http://192.168.1.20:8000/v1"), ("https://Models.Example/api", "https://models.example/api")])
def test_addresses_have_one_spelling(given, url):
    assert parse("compatible", given).url == url


def test_a_figure_must_come_from_somewhere():
    evidence = ['{"share": 0.4237, "rows": 12034, "total": 1523400.5}', "We usually see 88 late invoices."]
    good = "42% of 12,034 rows, about 1.5 million in total, against your 88. See data:12345678 and value_77. 1. First, 10 of them."
    assert unverified_figures(good, evidence) == []
    assert unverified_figures("That is 43% of 12,100 rows.", evidence) == ["43", "12,100"]
