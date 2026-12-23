"""Addresses a language model may be reached at. No name is looked up here, so the API uses it as well."""

from __future__ import annotations

import contextlib
import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from luna_domain.assistant import ADDRESSES, Provider
from luna_domain.errors import ErrorCode, LunaError

from .settings import settings

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
REFUSED = "This address belongs to DataFlowAI itself or to a protected range, so it cannot be used."
SERVICES = frozenset({
    "agent", "api", "api-image", "connector", "dispatcher", "localhost", "memory", "migrate", "orchestrator", "postgres", "scanner", "storage", "temporal", "tools", "trainer", "web", "worker",
})
# Cloud metadata and platform services that are not link-local, so the general checks miss them.
METADATA = tuple(ipaddress.ip_network(n) for n in ("100.100.100.200/32", "168.63.129.16/32", "192.0.0.0/24", "fd00:ec2::/32"))
EMBEDS_IPV4 = ipaddress.ip_network("64:ff9b::/96")


def _refuse(message: str) -> LunaError:
    return LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": "address", "message": message}]})


def plain(ip: IP) -> IP:
    """The IPv4 address that an IPv6 form stands for, so writing one the long way does not hide it."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in EMBEDS_IPV4:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def forbidden(ip: IP, own: frozenset[Network] = frozenset()) -> bool:
    ip = plain(ip)
    return (
        ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or (ip.version == 4 and ip.is_reserved)
        or any(ip in n for n in (*METADATA, *own) if n.version == ip.version)
    )


def own_hosts() -> set[str]:
    s = settings()
    named = {urlsplit(s.database_url).hostname, urlsplit(s.s3_endpoint).hostname, s.temporal_address.rpartition(":")[0]}
    return {h.lower() for h in named if h} | SERVICES


@dataclass(frozen=True)
class Address:
    url: str
    host: str
    port: int
    secure: bool


def parse(provider: Provider | str, given: str | None) -> Address:
    """The address in one spelling. Refuses what no approval could ever allow."""
    provider = Provider(provider)
    if fixed := ADDRESSES.get(provider):
        given = fixed
    text = (given or "").strip()
    try:
        parts = urlsplit(text)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise _refuse("This is not a complete web address.") from None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("https", "http") or not host or len(text) > 500 or any(c.isspace() or ord(c) < 32 for c in text):
        raise _refuse("Enter a complete address that starts with https:// or http://.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise _refuse("Enter the address only. The key goes in its own field.")
    if host == "localhost" or host.endswith(".localhost"):
        raise _refuse("Here, localhost is DataFlowAI's own container. For a model on the computer that runs DataFlowAI, use host.docker.internal.")
    literal = None
    with contextlib.suppress(ValueError):
        literal = ipaddress.ip_address(host)
    if host in own_hosts() or (literal is not None and forbidden(literal)):
        raise _refuse(REFUSED)
    if literal is None and (host.replace(".", "").isdigit() or host.startswith("0x")):  # other spellings of an IP address
        raise _refuse(REFUSED)
    path = parts.path.rstrip("/")
    if provider is Provider.AZURE:
        if parts.scheme != "https":
            raise _refuse("An Azure address starts with https://.")
        path = path if path.endswith("/openai/v1") else "/openai/v1"
    elif provider is Provider.COMPATIBLE:
        path = path or "/v1"
    shown = f"[{host}]" if literal is not None and literal.version == 6 else host
    default = 443 if parts.scheme == "https" else 80
    return Address(f"{parts.scheme}://{shown}{'' if port == default else f':{port}'}{path}", host, port, parts.scheme == "https")
