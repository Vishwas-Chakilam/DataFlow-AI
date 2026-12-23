"""Reader for MongoDB: the fields of each document become columns, and what is nested stays JSON text.

MongoDB has no read-only session, so the account's `read` role is what keeps it read-only. Nothing here
sends anything but finds.
"""

from __future__ import annotations

import contextlib
import json
import math
import socket
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from luna_domain.errors import ErrorCode, LunaError

from .databases import CELL, STATEMENT_SECONDS, Login, Pull, ca_file, failure
from .egress import CONNECT_SECONDS, Target
from .table import Bounds, Written, write_records

MOST_COLLECTIONS, SAMPLE = 200, 20
POSITIONS = ("whole number", "date", "object ID")
_PINS: dict[tuple[str, int], str] = {}


class _PinnedLookups:
    """The socket module for the driver, except that names answer with the address that was checked, or not at all."""

    def __getattr__(self, name: str) -> Any:
        return getattr(socket, name)

    def getaddrinfo(self, host: str, port: int, *args: Any, **kw: Any) -> Any:
        address = _PINS.get((host, port))
        if address is None:
            raise socket.gaierror("only the checked server is used")
        return socket.getaddrinfo(address, port, *args, **kw)


def kind_of(value: Any) -> str:
    from bson import Binary, Decimal128, ObjectId

    if isinstance(value, bool):
        return "true or false"
    for types, name in ((int, "whole number"), ((float, Decimal128), "number"), (datetime, "date"), (ObjectId, "object ID"), ((dict, list), "nested")):
        if isinstance(value, types):
            return name
    return "binary" if isinstance(value, bytes | Binary) else "text"


def text_of(value: Any) -> str | None:
    from bson import json_util

    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json_util.dumps(value, json_options=json_util.RELAXED_JSON_OPTIONS, ensure_ascii=False)[:CELL]
    return (value.isoformat() if isinstance(value, datetime) else repr(value) if isinstance(value, float) else str(value))[:CELL]


def _position(text: str) -> Any:
    """A stored position, or the number or date a person typed to start from."""
    from bson import json_util

    if text.startswith("{"):
        return json_util.loads(text)["p"]
    try:
        return int(text) if text.lstrip("-").isdecimal() else datetime.fromisoformat(text)
    except ValueError:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Start from a whole number or a date.") from None


class MongoDB:
    def __init__(self, target: Target, login: Login):
        import pymongo.pool_shared
        from bson.binary import UuidRepresentation
        from bson.codec_options import CodecOptions, DatetimeConversion

        pymongo.pool_shared.socket = _PinnedLookups()  # type: ignore[attr-defined]
        _PINS[(target.host, target.port)] = target.address
        self.name, self._ca = login.database, ca_file(login)
        ca = self._ca.__enter__()
        secure = {} if login.tls == "off" else {"tls": True, "tlsCAFile": ca} if login.tls == "verify" else {"tls": True, "tlsAllowInvalidCertificates": True}
        self._codec: Any = CodecOptions(tz_aware=True, datetime_conversion=DatetimeConversion.DATETIME_AUTO, uuid_representation=UuidRepresentation.STANDARD)
        try:
            with self.guard():
                for number, holder in enumerate(dict.fromkeys(("admin", login.database))):  # accounts live in either
                    self.client: Any = pymongo.MongoClient(
                        target.host, target.port, username=login.username, password=login.password, authSource=holder, directConnection=True, appname="dataflowai-import",
                        serverSelectionTimeoutMS=CONNECT_SECONDS * 1000, connectTimeoutMS=CONNECT_SECONDS * 1000, socketTimeoutMS=120_000, maxPoolSize=1,
                        readPreference="secondaryPreferred", retryReads=False, **secure)
                    try:
                        self.client[holder].command("ping")
                        break
                    except pymongo.errors.OperationFailure as exc:
                        self.client.close()
                        if exc.code != 18 or number:
                            raise
        except BaseException:
            self._ca.__exit__(None, None, None)
            raise
        self.db = self.client.get_database(login.database, codec_options=self._codec)

    def __enter__(self) -> MongoDB:
        return self

    def __exit__(self, *_: object) -> None:
        with contextlib.suppress(Exception):
            self.client.close()
        with contextlib.suppress(Exception):
            self._ca.__exit__(None, None, None)

    @contextlib.contextmanager
    def guard(self) -> Iterator[None]:
        from pymongo import errors

        try:
            yield
        except errors.OperationFailure as exc:
            raise failure(ErrorCode.SOURCE_LOGIN_FAILED if exc.code in (13, 18, 8000) else ErrorCode.SOURCE_FAILED) from None
        except errors.ConnectionFailure as exc:
            raise failure(ErrorCode.SOURCE_TLS_FAILED if "SSL" in str(exc) or "certificate" in str(exc) else ErrorCode.SOURCE_UNREACHABLE) from None
        except errors.PyMongoError:
            raise failure(ErrorCode.SOURCE_FAILED) from None

    def catalog(self) -> list[dict]:
        """MongoDB keeps no list of fields, so this shows those of the first and last few documents."""
        with self.guard():
            names = sorted(n for n in self.db.list_collection_names(authorizedCollections=True) if not n.startswith("system."))[:MOST_COLLECTIONS]
            out = []
            for name in names:
                kinds: dict[str, set[str]] = {}
                for direction in (1, -1):
                    for document in self.db[name].find().sort("_id", direction).limit(SAMPLE).max_time_ms(10_000):
                        for field, value in document.items():
                            kinds.setdefault(field, set()).update([kind_of(value)] if value is not None else [])
                out.append({"schema": self.name, "table": name, "columns": [
                    {"name": f, "type": " or ".join(sorted(k)) or "empty", "readable": k != {"binary"}, "marks_new_rows": len(k) == 1 and k <= set(POSITIONS)} for f, k in kinds.items()]})
            return out

    def pull(self, source: Pull, path: Path, bounds: Bounds) -> tuple[Written, str | None] | None:
        from bson import json_util

        collection, only, upper = self.db[source.table], {}, None
        with self.guard():
            if source.position:
                # Only one type can be compared with itself; documents without it never count as new.
                typed: dict = {source.position: {"$type": ["int", "long", "date", "objectId"]}}
                ends = [next(iter(collection.find(typed).sort(source.position, way).limit(1).max_time_ms(STATEMENT_SECONDS * 1000)), None) for way in (1, -1)]
                if ends[1] is None:
                    if collection.find_one() is None:
                        return None
                    raise LunaError(ErrorCode.VALIDATION_FAILED, "The field that marks new rows must hold whole numbers, dates or object IDs.")
                low, high = (e[source.position] for e in ends)  # type: ignore[index]
                after = None if source.after is None else _position(source.after)
                if len({kind_of(v) for v in (low, high, *([] if after is None else [after]))}) > 1:
                    raise LunaError(ErrorCode.VALIDATION_FAILED, "The field that marks new rows holds more than one kind of value.")
                if after is not None and isinstance(after, datetime) and after.tzinfo is None:
                    after = after.replace(tzinfo=high.tzinfo)
                if after is not None and high <= after:
                    return None
                only = {source.position: ({} if after is None else {"$gt": after}) | {"$lte": high}}
                upper = json_util.dumps({"p": high}, json_options=json_util.CANONICAL_JSON_OPTIONS)

            def records() -> Iterator[dict[str, str | None]]:
                with collection.find(only, batch_size=500, max_time_ms=STATEMENT_SECONDS * 1000) as cursor:
                    for document in cursor:
                        yield {f: text_of(v) for f, v in document.items() if kind_of(v) != "binary"}

            return write_records(path, records(), bounds, source.columns or None), upper


def json_text(value: Any) -> str:
    """JSON with every number written as it was received."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k, ensure_ascii=False)}: {json_text(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(json_text, value)) + "]"
    return str(value) if isinstance(value, Decimal) else json.dumps(value, ensure_ascii=False)
