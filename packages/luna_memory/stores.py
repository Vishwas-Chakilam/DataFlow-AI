"""Outside vector stores behind one small interface: check, upsert, search, delete and count.

A store is sent a vector, a memory ID and a random reference for the organization. It never gets a text, a name or a
column. What it answers is only a list of IDs, which PostgreSQL then checks. Requests go to one checked address, without
redirects, and neither they nor the answers are logged.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

from luna_connect.egress import Target
from luna_domain.errors import ErrorCode, LunaError

ANSWER_BYTES = 4 * 1024 * 1024
BATCH = 100
PINECONE_VERSION = "2026-10"
Vector = Sequence[float]


@dataclass(frozen=True)
class Address:
    target: Target
    tls: bool
    key: str | None
    tenant: str  # the random reference
    collection: str = ""

    def __repr__(self) -> str:
        return "Address(...)"


class Store(Protocol):
    dimensions: int

    def check(self) -> None:
        """Whether it answers, accepts the key and fits our vectors. Sets up what it needs."""

    def upsert(self, items: Sequence[tuple[str, Vector]]) -> None: ...

    def search(self, vector: Vector, limit: int) -> list[str]: ...

    def delete(self, ids: Sequence[str] | None) -> None:
        """Without IDs: everything of this organization."""

    def count(self) -> int: ...


def refused(code: ErrorCode, message: str) -> LunaError:
    return LunaError(code, message)


class _Http:
    def __init__(self, address: Address, headers: dict[str, str], seconds: float) -> None:
        self.address, self.headers, self.seconds = address, headers, seconds
        if not address.tls and ipaddress.ip_address(address.target.address).is_global:
            raise refused(ErrorCode.SOURCE_TLS_FAILED, "Use an https address. Without encryption, only a server on a private network is accepted.")

    def call(self, method: str, path: str, body: Any = None, *, missing: bool = False) -> dict[str, Any] | None:
        """The answer as JSON. With `missing`, 404 gives None instead of an error."""
        target = self.address.target
        conn = http.client.HTTPConnection(target.host, target.port, timeout=self.seconds)
        try:
            conn.sock = socket.create_connection((target.address, target.port), self.seconds)
            if self.address.tls:
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=target.host)
            data = None if body is None else json.dumps(body, separators=(",", ":"))
            conn.request(method, path, data, {"Content-Type": "application/json", "User-Agent": "dataflowai-memory", **self.headers})
            answer = conn.getresponse()
            raw = answer.read(ANSWER_BYTES + 1)
        except ssl.SSLError:
            raise refused(ErrorCode.SOURCE_TLS_FAILED, "The store's certificate could not be verified.") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise refused(ErrorCode.SOURCE_UNREACHABLE, "The store does not answer.") from None
        finally:
            conn.close()
        if answer.status in (401, 403):
            raise refused(ErrorCode.SOURCE_LOGIN_FAILED, "The store does not accept this API key.")
        if answer.status == 404 and missing:
            return None
        if answer.status == 404:
            raise refused(ErrorCode.SOURCE_NOT_FOUND, "The store has no such index or collection.")
        if answer.status == 429 or answer.status >= 500:
            raise refused(ErrorCode.SOURCE_UNREACHABLE, "The store is busy or has a problem.")
        if answer.status != 200 or len(raw) > ANSWER_BYTES:
            raise refused(ErrorCode.SOURCE_FAILED, "The store did not accept the request.")
        try:
            found = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, dict):
            raise _odd()
        return found


def _odd() -> LunaError:
    return refused(ErrorCode.SOURCE_FAILED, "The store's answer could not be read.")


def _unfit(what: str) -> LunaError:
    return refused(ErrorCode.SOURCE_FAILED, what)


def _ids(rows: Any, limit: int) -> list[str]:
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise _odd()
    return [r["id"] for r in rows if isinstance(r.get("id"), str)][:limit]


class Qdrant:
    """https://api.qdrant.tech. One collection may serve several organizations; every request names its own."""

    def __init__(self, address: Address, dimensions: int, seconds: float = 10) -> None:
        self.dimensions, self.tenant = dimensions, {"key": "tenant", "match": {"value": address.tenant}}
        self.ref, self.path = address.tenant, f"/collections/{quote(address.collection, safe='')}"
        self.http = _Http(address, {"api-key": address.key} if address.key else {}, seconds)

    def _changed(self, method: str, path: str, body: Any) -> None:
        answer = self.http.call(method, f"{self.path}{path}?wait=true", body)
        if ((answer or {}).get("result") or {}).get("status") != "completed":  # acknowledged or wait_timeout is not done yet
            raise refused(ErrorCode.SOURCE_UNREACHABLE, "The store has not finished yet.")

    def check(self) -> None:
        found = self.http.call("GET", self.path, missing=True)
        if found is None:
            self.http.call("PUT", self.path, {"vectors": {"size": self.dimensions, "distance": "Cosine"}})
        else:
            try:
                vectors = found["result"]["config"]["params"]["vectors"]
                fits = vectors["size"] == self.dimensions and vectors["distance"] == "Cosine"
            except (KeyError, TypeError):
                fits = False
            if not fits:
                raise _unfit(f"This collection is made for other vectors. Luna needs {self.dimensions} dimensions and cosine distance. Choose another name and Luna creates it.")
        self._changed("PUT", "/index", {"field_name": "tenant", "field_schema": {"type": "keyword", "is_tenant": True}})

    def upsert(self, items: Sequence[tuple[str, Vector]]) -> None:
        if items:
            self._changed("PUT", "/points", {"points": [{"id": i, "vector": list(v), "payload": {"tenant": self.ref}} for i, v in items]})

    def search(self, vector: Vector, limit: int) -> list[str]:
        answer = self.http.call("POST", f"{self.path}/points/query", {"query": list(vector), "filter": {"must": [self.tenant]}, "limit": limit, "with_payload": False})
        return _ids(((answer or {}).get("result") or {}).get("points"), limit)

    def delete(self, ids: Sequence[str] | None) -> None:
        if ids is None and self.http.call("GET", self.path, missing=True) is None:
            return  # somebody removed the whole collection
        if ids is None or ids:
            self._changed("POST", "/points/delete", {"filter": {"must": [self.tenant, *([{"has_id": list(ids)}] if ids is not None else [])]}})

    def count(self) -> int:
        answer = self.http.call("POST", f"{self.path}/points/count", {"filter": {"must": [self.tenant]}, "exact": True})
        found = ((answer or {}).get("result") or {}).get("count")
        if not isinstance(found, int):
            raise _odd()
        return found


class Pinecone:
    """https://docs.pinecone.io/reference/api/latest/data-plane. The organization's reference is the namespace."""

    def __init__(self, address: Address, dimensions: int, seconds: float = 10) -> None:
        self.dimensions, self.namespace = dimensions, address.tenant
        self.http = _Http(address, {"Api-Key": address.key or "", "X-Pinecone-Api-Version": PINECONE_VERSION}, seconds)

    def _stats(self) -> dict[str, Any]:
        return self.http.call("POST", "/describe_index_stats", {}) or {}

    def check(self) -> None:
        stats = self._stats()
        if stats.get("dimension") != self.dimensions or stats.get("metric", "cosine") != "cosine":
            raise _unfit(f"This index is made for other vectors. Create a dense index with {self.dimensions} dimensions and the cosine metric.")

    def upsert(self, items: Sequence[tuple[str, Vector]]) -> None:
        if items:
            answer = self.http.call("POST", "/vectors/upsert", {"namespace": self.namespace, "vectors": [{"id": i, "values": list(v)} for i, v in items]}) or {}
            if answer.get("upsertedCount") != len(items):
                raise refused(ErrorCode.SOURCE_UNREACHABLE, "The store has not taken everything.")

    def search(self, vector: Vector, limit: int) -> list[str]:
        answer = self.http.call("POST", "/query", {"namespace": self.namespace, "vector": list(vector), "topK": limit}) or {}
        return _ids(answer.get("matches", []), limit)

    def delete(self, ids: Sequence[str] | None) -> None:
        if ids is None or ids:  # a namespace that was never written to, or is already empty, is not found
            self.http.call("POST", "/vectors/delete", {"namespace": self.namespace, **({"deleteAll": True} if ids is None else {"ids": list(ids)})}, missing=True)

    def count(self) -> int:
        """May run some seconds behind, so it is shown but nothing depends on it."""
        spaces = self._stats().get("namespaces") or {}
        found = (spaces.get(self.namespace) or {}).get("vectorCount", 0) if isinstance(spaces, dict) else None
        if not isinstance(found, int):
            raise _odd()
        return found


STORES: dict[str, type[Qdrant] | type[Pinecone]] = {"qdrant": Qdrant, "pinecone": Pinecone}
