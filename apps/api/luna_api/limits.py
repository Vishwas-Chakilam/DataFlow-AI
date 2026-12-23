"""Bounds on what one request may make this process hold, applied before anything is parsed."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from luna_domain.errors import ErrorCode, LunaError
from luna_platform.logs import current_id

MAX_JSON_BYTES = 1024 * 1024
UPLOAD_PATH = re.compile(r"^/api/v1/uploads/[0-9a-f-]+/content$")
MAX_TRANSFERS, PER_TENANT, PER_UPLOAD = 12, 6, 2


class BodyLimit:
    """Refuse large or unusable JSON bodies before routing. Runs ahead of authentication, so it must stay cheap."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD") or UPLOAD_PATH.match(scope["path"]):
            return await self.app(scope, receive, send)
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return None
            body, more = body + message.get("body", b""), message.get("more_body", False)
            if len(body) > MAX_JSON_BYTES:
                return await _refuse(send, 413, ErrorCode.LIMIT_EXCEEDED, "This request is too large.")
        if b"\\u0000" in body:  # PostgreSQL cannot store it
            return await _refuse(send, 422, ErrorCode.VALIDATION_FAILED, "Text cannot contain a null character.")
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return await self.app(scope, replay, send)


async def _refuse(send, status: int, code: ErrorCode, message: str) -> None:
    body = json.dumps({"code": code, "message": message, "retryable": False, "correlation_id": current_id("request_id") or "", "details": {}}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class Transfers:
    """Uploads run on their own threads, so slow senders cannot hold up event streams or other people's requests."""

    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(MAX_TRANSFERS, thread_name_prefix="upload")
        self.active: Counter[str] = Counter()

    @contextmanager
    def slot(self, tenant_id: str, upload_id: str):
        keys = ("all", f"tenant:{tenant_id}", f"upload:{upload_id}")
        for key, limit in zip(keys, (MAX_TRANSFERS, PER_TENANT, PER_UPLOAD), strict=True):
            if self.active[key] >= limit:
                raise LunaError(ErrorCode.QUOTA_EXCEEDED, "Too many files are uploading at once. Try again when one finishes.")
        self.active.update(keys)
        try:
            yield
        finally:
            self.active.subtract(keys)
            for key in keys:
                if not self.active[key]:
                    del self.active[key]

    async def run(self, work, *args):
        return await asyncio.get_running_loop().run_in_executor(self.pool, work, *args)


transfers = Transfers()
