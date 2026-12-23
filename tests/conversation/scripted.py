"""A model that plays fixed steps, in the place of the one an admin connects. Test code only."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types
from pydantic import PrivateAttr

from luna_assistant import service, setup, turn
from luna_platform import conversations
from luna_platform.db import tx

from .world import World, message, rows


def use(name: str, **arguments: Any) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=name, args=arguments))


class Scripted(BaseLlm):
    """A step is words, tool calls, an exception, or a function of the request that returns one of these. The last step repeats."""

    model: str = "scripted"
    script: list[Any]
    _requests: list[str] = PrivateAttr(default_factory=list)

    @property
    def requests(self) -> list[str]:
        """Everything that was sent to the model, as text."""
        return self._requests

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        self._requests.append(llm_request.model_dump_json(exclude_none=True, include={"contents", "config"}, fallback=str))
        step = self.script[min(len(self._requests), len(self.script)) - 1]
        if callable(step):
            step = step(llm_request)
        if asyncio.iscoroutine(step):
            step = await step
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            for start in range(0, len(step), 7):
                yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=step[start:start + 7])]), partial=True)
                await asyncio.sleep(0)
        parts = [types.Part(text=step)] if isinstance(step, str) else step if isinstance(step, list) else [step]
        yield LlmResponse(content=types.Content(role="model", parts=parts), partial=False, finish_reason=types.FinishReason.STOP,
                          usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=100, candidates_token_count=20, total_token_count=120))


class Link:
    def __init__(self, llm: BaseLlm):
        self.llm, self.closed = llm, False

    def model(self) -> BaseLlm:
        return self.llm

    def config(self, limit: int) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(max_output_tokens=limit)

    async def close(self) -> None:
        self.closed = True


class Luna:
    """The agent service with a scripted model, driven one request at a time."""

    def __init__(self, world: World, patch: Any):
        self.world, self.patch, self.llm = world, patch, Scripted(script=["Hello."])

    def plays(self, *script: Any) -> Scripted:
        self.llm = Scripted(script=list(script))
        for module in (turn, setup):
            self.patch.setattr(module, "connect", lambda *_: Link(self.llm))
        return self.llm

    async def work(self) -> dict[str, Any]:
        request = await asyncio.to_thread(conversations.claim, list(service.KINDS))
        assert request, "nothing was queued"
        await service.handle(request)
        return request

    async def switch_on(self, tenant: str = "acme", **changes: Any) -> dict[str, Any]:
        """Connect, test and enable a model the way an admin does."""
        browser = self.world.browser(self.world.person("admin", tenant))
        page = (await asyncio.to_thread(browser.get, "/api/v1/model-connection")).json()
        body = {"provider": "compatible", "address": "http://host.docker.internal:11434/v1", "model": "scripted", "private_approved": True,
                "expected_revision": page["connection"]["revision"] if page["connection"] else None} | changes
        saved = await asyncio.to_thread(lambda: browser.put("/api/v1/model-connection", json=body))
        assert saved.status_code == 200, saved.text
        self.plays(use("look_up_code", word="river"), lambda r: "The code is " + json.dumps(r.model_dump(mode="json")["contents"][-1]).split('"code": "')[1][:4])
        asyncio_test = await asyncio.to_thread(lambda: browser.post("/api/v1/model-connection/test"))
        assert asyncio_test.status_code == 202, asyncio_test.text
        await self.work()
        enabled = await asyncio.to_thread(lambda: browser.put("/api/v1/model-connection/enabled", json={"enabled": True}))
        assert enabled.status_code == 200, enabled.text
        return enabled.json()

    async def ask(self, browser: Any, text: str, focus: dict[str, str] | None = None, chat: str | None = None) -> str:
        """Send a question and return the ID of the empty answer."""
        path = f"/api/v1/conversations/{chat}/messages" if chat else f"/api/v1/projects/{self.world.projects['acme']}/conversations"
        reply = await asyncio.to_thread(lambda: browser.post(path, json={"text": text, "focus": focus or {}}))
        assert reply.status_code in (201, 202), reply.text
        return reply.json()["messages"][-1]["id"]

    async def answer(self, browser: Any, text: str, **options: Any) -> dict[str, Any]:
        answer_id = await self.ask(browser, text, **options)
        await self.work()
        return (await asyncio.to_thread(browser.get, f"/api/v1/messages/{answer_id}")).json()


def forget_requests() -> None:
    with tx() as conn, contextlib.suppress(Exception):
        conn.execute("DELETE FROM luna_requests")


__all__ = ["Luna", "Scripted", "forget_requests", "message", "rows", "use"]
