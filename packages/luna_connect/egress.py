"""Where the connector may connect to: what the installation permits and an admin approved, never the stack itself.

A name is resolved once, every address it gives is checked, and drivers receive the checked address.
A second lookup by a driver could answer differently, so no driver is ever given a name to resolve.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.settings import connector_settings, settings

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
CONNECT_SECONDS = 10
OFF = "Connections are switched off. Whoever runs DataFlowAI can turn them on with LUNA_CONNECTOR_ALLOW."
REFUSED = "This address belongs to DataFlowAI itself or to a protected range, so it cannot be used."
SERVICES = frozenset({
    "agent", "api", "api-image", "connector", "dispatcher", "localhost", "memory", "migrate", "orchestrator", "postgres", "scanner", "storage", "temporal", "tools", "trainer", "web", "worker",
})
# Cloud metadata and platform services that are not link-local, so the general checks miss them.
METADATA = tuple(ipaddress.ip_network(n) for n in ("100.100.100.200/32", "168.63.129.16/32", "192.0.0.0/24", "fd00:ec2::/32"))
EMBEDS_IPV4 = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True)
class Target:
    """A server that passed the checks: `host` names it for TLS, `address` is where to connect."""

    host: str
    port: int
    address: str

    def dial(self) -> socket.socket:
        return socket.create_connection((self.address, self.port), CONNECT_SECONDS)


def _plain(ip: IP) -> IP:
    """The IPv4 address that an IPv6 form stands for, so writing one the long way does not hide it."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in EMBEDS_IPV4:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def forbidden(ip: IP, own: frozenset[Network]) -> bool:
    ip = _plain(ip)
    return (
        ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or (ip.version == 4 and ip.is_reserved)
        or any(ip in n for n in (*METADATA, *own) if n.version == ip.version)
    )


def _lookup(host: str, port: int) -> list[IP]:
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [ipaddress.ip_address(str(item[4][0]).split("%")[0]) for item in found]


def _attached() -> list[ipaddress.IPv4Network]:
    """Networks this container is directly on, from the kernel's route table."""
    networks = []
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            destination, gateway, mask = (int(line.split()[i], 16) for i in (1, 2, 7))
            if gateway == 0 and mask:
                networks.append(ipaddress.IPv4Network((struct.pack("<L", destination), socket.inet_ntoa(struct.pack("<L", mask)))))
    return networks


def _own_hosts() -> set[str]:
    s = settings()
    named = {urlsplit(s.database_url).hostname, urlsplit(s.s3_endpoint).hostname, s.temporal_address.rpartition(":")[0]}
    return {h.lower() for h in named if h}


@lru_cache
def own_networks() -> frozenset[Network]:
    """The addresses of this stack's services, and the whole network they share with the connector."""
    addresses: set[IP] = set()
    for host in (SERVICES - {"connector", "memory", "agent"}) | _own_hosts():  # these names also lead to the network they go out by
        with contextlib.suppress(OSError):
            addresses.update(_lookup(host, 0))
    shared = {n for n in _attached() if any(a in n for a in addresses if a.version == 4)}
    return frozenset(shared | {ipaddress.ip_network(a) for a in addresses})


def permitted(host: str, port: int) -> str:
    """The host in one spelling, if approving it could ever help. Looks nothing up, so the API uses it as well."""
    limits, host = connector_settings(), host.lower().rstrip(".")
    if not limits.allow:
        raise LunaError(ErrorCode.CONNECTOR_OFF, OFF)
    if host == "localhost":
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, "Here, localhost is DataFlowAI's own container. For a database on the computer that runs DataFlowAI, use host.docker.internal.")
    with contextlib.suppress(ValueError):
        if forbidden(ipaddress.ip_address(host), frozenset()):
            raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, REFUSED)
    if host in SERVICES | _own_hosts():
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, REFUSED)
    if not limits.permits(host, port):
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, "This installation does not permit this server and port. Whoever runs it can change LUNA_CONNECTOR_ALLOW.")
    return host


def resolve(host: str, port: int) -> Target:
    """Look the name up once and return an address that is safe to use, or refuse."""
    host = permitted(host, port)
    try:
        addresses = _lookup(host, port)
    except (OSError, UnicodeError):
        raise LunaError(ErrorCode.SOURCE_UNREACHABLE, "This server's name could not be found.") from None
    own = own_networks()
    if not addresses or any(forbidden(a, own) for a in addresses):
        raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, REFUSED)
    return Target(host, port, str(min(addresses, key=lambda a: a.version)))
