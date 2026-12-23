"""Connects to one approved address and nothing else.

The name is looked up once, every address it gives is checked, and the connection goes to the checked
address. A second lookup by a library could answer differently, so no library is given a name to resolve.
"""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import struct
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import httpx2

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.addresses import IP, REFUSED, Address, Network, forbidden, own_hosts, plain

RECHECK_SECONDS = 30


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


@lru_cache
def own_networks() -> frozenset[Network]:
    """The addresses of this stack's services, and the whole network they share with this service."""
    addresses: set[IP] = set()
    for host in own_hosts():
        with contextlib.suppress(OSError):
            addresses.update(_lookup(host, 0))
    shared = {n for n in _attached() if any(a in n for a in addresses if a.version == 4)}
    return frozenset(shared | {ipaddress.ip_network(a) for a in addresses})


def check(address: Address, *, allow_public: bool, allow_private: bool) -> str:
    """Look the name up and return one address that is safe to use, or say why not."""
    try:
        found = _lookup(address.host, address.port)
    except (OSError, UnicodeError):
        raise LunaError(ErrorCode.NOT_FOUND, "This server's name could not be found.") from None
    if not found or any(forbidden(ip, own_networks()) for ip in found):
        raise LunaError(ErrorCode.POLICY_DENIED, REFUSED)
    if any(plain(ip).is_global for ip in found):
        if not allow_public:
            raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's rules do not allow sending anything to an outside model provider. An admin can change this under Rules.")
        if not address.secure:
            raise LunaError(ErrorCode.POLICY_DENIED, "A server on the internet must be reached with https://.")
    if any(not plain(ip).is_global for ip in found) and not allow_private:
        raise LunaError(ErrorCode.POLICY_DENIED, "This server is on a private network. An admin has to approve it first.")
    return str(min(found, key=lambda ip: ip.version))


class _Pinned:
    """Sends a request to the checked address while TLS and the Host header keep the server's name."""

    def __init__(self, address: Address, allow_public: bool, allow_private: bool, **options: Any):
        super().__init__(**options)
        self._address, self._allow = address, {"allow_public": allow_public, "allow_private": allow_private}
        self._ip, self._checked = "", 0.0

    async def handle_async_request(self, request: Any) -> Any:
        import asyncio

        if (request.url.host.lower().rstrip("."), request.url.scheme) != (self._address.host, "https" if self._address.secure else "http") or (request.url.port or (443 if self._address.secure else 80)) != self._address.port:
            raise LunaError(ErrorCode.POLICY_DENIED, "The model connection may only reach its own address.")
        if time.monotonic() - self._checked > RECHECK_SECONDS:
            self._ip = await asyncio.to_thread(check, self._address, **self._allow)
            self._checked = time.monotonic()
        request.url = request.url.copy_with(host=self._ip)
        request.extensions = {**request.extensions, "sni_hostname": self._address.host}
        return await super().handle_async_request(request)  # type: ignore[misc]


class PinnedTransport(_Pinned, httpx.AsyncHTTPTransport):
    pass


class PinnedTransport2(_Pinned, httpx2.AsyncHTTPTransport):
    pass


def client(library: Any, address: Address, *, allow_public: bool, allow_private: bool) -> Any:
    """An HTTP client for `library`, httpx or httpx2. It follows no redirect and reads no proxy setting."""
    transport = PinnedTransport if library is httpx else PinnedTransport2
    return library.AsyncClient(
        transport=transport(address, allow_public, allow_private, trust_env=False), trust_env=False, follow_redirects=False,
        timeout=library.Timeout(30, connect=10, read=300))  # a local model can take minutes to read a long question
