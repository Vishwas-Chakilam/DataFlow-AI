"""Reader for web addresses: a file, or a service that answers with JSON, on one approved server.

Only GET is sent, only to the checked address. Redirects and links to other servers are refused, so the
stored header value reaches no one else.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

from luna_domain.contracts import FileFormat
from luna_domain.errors import ErrorCode, LunaError

from .databases import CELL, Login, failure, tls_context
from .documents import json_text
from .egress import Target
from .files import format_of
from .table import Bounds, write_records

SAFE = "/?&=%:+,;@!$'()*~[]"
PAGE_BYTES, MOST_PAGES = 32 * 1024 * 1024, 2_000
TYPES = {
    "text/csv": FileFormat.CSV, "application/x-ndjson": FileFormat.JSONL, "application/jsonl": FileFormat.JSONL, "application/vnd.apache.parquet": FileFormat.PARQUET,
}


@dataclass(frozen=True)
class Address:
    path: str
    records_at: str | None = None  # where the records are inside an answer, such as data.items
    paging: str = "none"  # none | next_link | page_number
    page_param: str = "page"


@dataclass(frozen=True)
class Fetched:
    file_format: FileFormat
    fingerprint: str
    rows: int | None


class Web:
    def __init__(self, target: Target, login: Login):
        self.target, self.login = target, login
        self.scheme = "http" if login.tls == "off" else "https"
        host = f"[{target.host}]" if ":" in target.host else target.host
        self.origin = f"{self.scheme}://{host}:{target.port}"
        self._tls = None if login.tls == "off" else tls_context(login)  # made once: reading the authorities takes longer than a page
        self.base = "/" + login.database.strip("/")

    def __enter__(self) -> Web:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def _ask(self, path: str) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        conn = http.client.HTTPConnection(self.target.host, self.target.port, timeout=60)
        standard = self.target.port == (80 if self.scheme == "http" else 443)
        try:
            conn.sock = self.target.dial()
            conn.sock.settimeout(60)
            if self._tls:
                conn.sock = self._tls.wrap_socket(conn.sock, server_hostname=self.target.host)
            headers = {"Host": self.origin.partition("://")[2].removesuffix(f":{self.target.port}") if standard else self.origin.partition("://")[2],
                       "Accept-Encoding": "identity", "User-Agent": "dataflowai-import"}
            conn.request("GET", path, headers=headers | ({self.login.username: self.login.password} if self.login.password else {}))
            answer = conn.getresponse()
        except ssl.SSLError:
            conn.close()
            raise failure(ErrorCode.SOURCE_TLS_FAILED) from None
        except (OSError, http.client.HTTPException, ValueError):
            conn.close()
            raise failure(ErrorCode.SOURCE_UNREACHABLE) from None
        return conn, answer

    def _get(self, path: str) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        conn, answer = self._ask(path)
        if answer.status == 200:
            return conn, answer
        conn.close()
        if answer.status in (301, 302, 303, 307, 308):
            raise LunaError(ErrorCode.SOURCE_FAILED, "This address sends visitors on to another one. Use the final address, and have its server approved.")
        if answer.status in (404, 410):
            raise LunaError(ErrorCode.SOURCE_NOT_FOUND, "The server has nothing at this address.")
        if answer.status == 429 or answer.status >= 500:
            raise LunaError(ErrorCode.SOURCE_UNREACHABLE, "The server is busy or has a problem. Try again later.")
        raise failure(ErrorCode.SOURCE_LOGIN_FAILED if answer.status in (401, 403) else ErrorCode.SOURCE_FAILED)

    def catalog(self) -> list[dict]:
        """Any answer will do, as many services have nothing to show at their start, except that the header was not accepted."""
        conn, answer = self._ask(quote(self.base, safe=SAFE))
        conn.close()
        if answer.status == 401:
            raise failure(ErrorCode.SOURCE_LOGIN_FAILED)
        return []

    def fetch(self, source: Address, path: Path, bounds: Bounds) -> Fetched:
        address = quote(self.base.rstrip("/") + "/" + source.path.lstrip("/"), safe=SAFE)
        conn, answer = self._get(address)
        kind = format_of(urlsplit(address).path) or TYPES.get(answer.headers.get_content_type())
        if kind is FileFormat.JSON or (kind is None and "json" in answer.headers.get_content_type()):
            conn.close()
            written = write_records(path, self._records(address, source, bounds), bounds)
            return Fetched(FileFormat.PARQUET, written.fingerprint, written.rows)
        if kind is None:
            conn.close()
            raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, "This address gives neither JSON nor a file type that can be read.")
        digest, size = hashlib.sha256(), 0
        with path.open("wb") as handle:
            for chunk in _chunks(conn, answer, bounds):
                size += len(chunk)
                bounds.check_file(size)
                digest.update(chunk)
                handle.write(chunk)
        return Fetched(kind, digest.hexdigest(), None)

    def _records(self, address: str, source: Address, bounds: Bounds) -> Iterator[dict[str, str | None]]:
        seen: set[str] = set()
        last = None
        for _ in range(MOST_PAGES):
            bounds.check_time()
            if address in seen:
                return
            seen.add(address)
            conn, answer = self._get(address)
            raw = bytearray()
            for chunk in _chunks(conn, answer, bounds):
                raw += chunk
                if len(raw) > PAGE_BYTES:
                    raise LunaError(ErrorCode.LIMIT_EXCEEDED, "One answer is larger than 32 MB. Ask the service for smaller pages.")
            try:
                body = json.loads(raw, parse_float=Decimal)
            except (ValueError, RecursionError):
                raise LunaError(ErrorCode.SOURCE_FAILED, "The server's answer is not valid JSON.") from None
            records = _find(body, source.records_at)
            if source.paging == "page_number" and (not records or records == last):  # a service that ignores the page repeats itself
                return
            last = records
            yield from map(_flat, records)
            following = _next(answer, body) if source.paging == "next_link" else _numbered(address, source.page_param) if source.paging == "page_number" else None
            if not following:
                return
            target = urlsplit(urljoin(self.origin + address, following))
            if (target.scheme, target.hostname, target.port or (443 if target.scheme == "https" else 80)) != (self.scheme, self.target.host, self.target.port):
                raise LunaError(ErrorCode.ADDRESS_NOT_ALLOWED, "The next page is on another server, so nothing was imported.")
            address = urlunsplit(("", "", target.path, target.query, ""))
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"There are more than {MOST_PAGES:,} pages, so nothing was imported.")


def _chunks(conn: http.client.HTTPConnection, answer: http.client.HTTPResponse, bounds: Bounds) -> Iterator[bytes]:
    """The whole answer in small pieces, so a server that sends slowly cannot outlast the time limit."""
    try:
        while chunk := answer.read1(256 * 1024):
            bounds.check_time()
            yield chunk
    except (OSError, http.client.HTTPException):
        raise failure(ErrorCode.SOURCE_UNREACHABLE) from None
    finally:
        conn.close()
    if answer.length:  # the connection ended before the announced length
        raise failure(ErrorCode.SOURCE_UNREACHABLE)


def _find(body: Any, at: str | None) -> list:
    where = LunaError(ErrorCode.SOURCE_FAILED, "The records were not found in the answer. Say where they are, for example data.items.")
    if at:
        for step in at.split("."):
            if not isinstance(body, dict) or step not in body:
                raise where
            body = body[step]
    elif isinstance(body, dict):
        lists = [v for v in body.values() if isinstance(v, list)]
        if len(lists) != 1:
            raise where
        body = lists[0]
    if not isinstance(body, list):
        raise where
    return body


def _flat(record: Any) -> dict[str, str | None]:
    if not isinstance(record, dict):
        record = {"value": record}
    return {k: v[:CELL] if isinstance(v, str) else None if v is None else json_text(v)[:CELL] for k, v in record.items()}


def _next(answer: http.client.HTTPResponse, body: Any) -> str | None:
    """A Link header, or the usual places in the answer."""
    for link in (answer.headers.get("Link") or "").split(","):
        address, _, rest = link.partition(";")
        if 'rel="next"' in rest or "rel=next" in rest:
            return address.strip(" <>")
    if isinstance(body, dict):
        links = body["links"] if isinstance(body.get("links"), dict) else {}
        found = body.get("next") or body.get("next_url") or body.get("@odata.nextLink") or links.get("next")
        return found if isinstance(found, str) else None
    return None


def _numbered(address: str, name: str) -> str:
    parts = urlsplit(address)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    page = query.get(name, "1")
    return urlunsplit(("", "", parts.path, urlencode(query | {name: str(int(page) + 1 if page.isdecimal() else 2)}), ""))
