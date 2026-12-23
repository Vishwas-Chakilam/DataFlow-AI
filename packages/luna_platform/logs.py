"""JSON logs with an allowlist: message, level, logger, the explicit `luna` fields and the current context.

Exception text is never logged, because driver and parser messages can quote data. The context says
which request or run a line belongs to; people see the same request id on an error message.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_context: ContextVar[dict[str, str] | None] = ContextVar("luna_log_context", default=None)


@contextmanager
def bound(**ids: str | None) -> Iterator[None]:
    """Add ids, such as request_id or run_id, to every line logged inside. Ids only, never names or text."""
    token = _context.set((_context.get() or {}) | {k: str(v) for k, v in ids.items() if v})
    try:
        yield
    finally:
        _context.reset(token)


def current_id(name: str) -> str | None:
    return (_context.get() or {}).get(name)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)), "level": record.levelname.lower(),
            "logger": record.name, "event": record.msg if record.name.startswith("luna") else record.name + " message",
        }
        body |= _context.get() or {}
        body |= getattr(record, "luna", {})
        if record.exc_info and record.exc_info[0]:
            body["exception"] = record.exc_info[0].__name__
        return json.dumps(body, default=str)


def configure() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    logging.getLogger("luna").setLevel(logging.INFO)
