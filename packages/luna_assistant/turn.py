"""One answer, from the question to the last word.

The model works in a loop on Google ADK. It has no abilities of its own: each one is a request to the
tools service, which checks the person's access again. Before every call to the model we check that the
person is still signed in, that the connection is still the one that was tested, and that there is budget left.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from typing import Any

from google.adk.agents import LlmAgent, RunConfig
from google.adk.agents.run_config import StreamingMode
from google.adk.events import Event
from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from luna_agent.telemetry import metadata_only
from luna_domain.assistant import tokens_in, unverified_figures
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import conversations
from luna_platform.db import Row, tx
from luna_platform.identity import load_principal
from luna_platform.modelkey import unseal
from luna_platform.models import model_name, record_usage, usable
from luna_platform.runs import tenant_policy

from .instructions import history, instruction
from .providers import connect, explain

log = logging.getLogger("luna.agent")
APP, LIST = "luna", "__list__"
MODEL_CALLS, TOOL_CALLS, ANSWER_SECONDS, TOOL_SECONDS = 12, 20, 900, 180
OUTPUT_TOKENS, MOST_CHARS = 4_096, 24_000
FLUSH_SECONDS = 0.15


class Halt(Exception):
    """Ends the answer. Never carries text from the model or the data."""

    def __init__(self, status: str, error: LunaError | None = None):
        super().__init__(status)
        self.status, self.error = status, error


class Thoughts:
    """Leaves out a <think> passage that some servers send as part of the answer."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.held, self.inside = "", False

    def pass_on(self, text: str, *, last: bool = False) -> str:
        self.held += text
        out = ""
        while self.held:
            tag = self.CLOSE if self.inside else self.OPEN
            before, found, after = self.held.partition(tag)
            if found:
                out += "" if self.inside else before
                self.held, self.inside = after, not self.inside
                continue
            keep = 0 if last else next((n for n in range(min(len(tag) - 1, len(self.held)), 0, -1) if tag.startswith(self.held[-n:])), 0)
            out += "" if self.inside else self.held[: len(self.held) - keep]
            self.held = self.held[len(self.held) - keep:]
            break
        return out


@dataclass
class Writer:
    """Stores the answer as it is written, a few words at a time."""

    message_id: str
    text: str = ""
    waiting: str = ""
    flushed: float = 0.0

    async def add(self, text: str) -> None:
        self.waiting += text
        if time.monotonic() - self.flushed >= FLUSH_SECONDS:
            await self.flush()

    async def flush(self) -> None:
        text, self.waiting, self.flushed = self.waiting, "", time.monotonic()
        if not self.text:
            text = text.lstrip()
        if text:
            self.text += text
            if len(self.text) > MOST_CHARS:
                raise Halt("failed", LunaError(ErrorCode.LIMIT_EXCEEDED, "The answer became too long. Ask for something smaller."))
            await asyncio.to_thread(conversations.add_text, self.message_id, text)

    async def restart(self) -> None:
        """What a model says before it uses a tool is not the answer."""
        had, self.text, self.waiting = self.text, "", ""
        if had:
            await asyncio.to_thread(conversations.replace_text, self.message_id, "")


class Metered(BaseLlm):
    """The connected model, with a check before each call, its use recorded after it, and no error text let out to ADK."""

    inner: BaseLlm
    allowed: Callable[[], Awaitable[None]]
    record: Callable[[int, int, bool], Awaitable[None]]
    say: Callable[[str], Awaitable[None]] | None = None
    started: Callable[[], Awaitable[None]] | None = None
    halted: Callable[[Exception], None]

    @property
    def capabilities(self) -> LlmCapabilities:
        return self.inner.capabilities

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        try:
            await self.allowed()
            if self.started:
                await self.started()
            thoughts, streamed, written, usage, complete = Thoughts(), False, "", None, None
            llm_request.model = self.inner.model
            async with aclosing(self.inner.generate_content_async(llm_request, True)) as responses:
                async for response in responses:
                    usage = response.usage_metadata or usage
                    text = "".join(p.text for p in (response.content.parts if response.content else None) or [] if p.text and not p.thought)
                    if response.partial:
                        streamed, written = True, written + text
                        if text and self.say and (shown := thoughts.pass_on(text)):
                            await self.say(shown)
                        continue
                    complete = response
                    if text and not streamed:
                        written += text
                        if self.say:
                            await self.say(thoughts.pass_on(text))
            if self.say and (rest := thoughts.pass_on("", last=True)):
                await self.say(rest)
            counted = usage is not None and bool(usage.prompt_token_count)
            sent = (usage.prompt_token_count or 0) if usage and counted else tokens_in(llm_request.model_dump_json(exclude_none=True, include={"contents", "config"}, fallback=str))
            made = max(0, (usage.total_token_count or 0) - sent, usage.candidates_token_count or 0) if usage and counted else tokens_in(written)
            await self.record(sent, made, not counted)
            if complete is None or complete.error_code or not (complete.content and complete.content.parts):
                cut = complete is not None and str(complete.error_code or complete.finish_reason).endswith("MAX_TOKENS")
                raise Halt("failed", LunaError(ErrorCode.LIMIT_EXCEEDED if cut else ErrorCode.INTERNAL,
                                               "The model ran out of room before it answered. An admin can choose less thinking or a larger model in Settings, under Model." if cut
                                               else "The model returned no answer. Try again, or ask in another way."))
            for part in complete.content.parts:
                if part.text and not part.thought:
                    cleaner = Thoughts()
                    part.text = cleaner.pass_on(part.text, last=True) or " "
            yield complete
        except Exception as exc:  # ADK writes exception text to spans and logs
            self.halted(exc)
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Stopped.")]))


class Requested(BaseTool):
    """An ability of the tools service, described by that service."""

    def __init__(self, spec: Row, call: Callable[[str, Row], Awaitable[Row]]):
        super().__init__(name=spec["name"], description=spec["description"])
        self._parameters, self._call = spec["parameters"], call

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(name=self.name, description=self.description, parameters_json_schema=self._parameters)

    async def run_async(self, *, args: dict[str, Any], tool_context: ToolContext) -> Row:
        return await self._call(self.name, args)


@dataclass
class Loop:
    """Runs one model with some tools and keeps what ended it."""

    ended: Exception | None = None
    calls: int = 0

    def halted(self, exc: Exception) -> None:
        self.ended = self.ended or exc

    async def run(self, model: Metered, prompt: str, tools: list[BaseTool], config: types.GenerateContentConfig, before: list[types.Content], question: str, calls: int = MODEL_CALLS) -> None:
        async def unknown(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Row | None:
            return {"error": "There is nothing more to do."} if self.ended else None

        def failed_tool(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, error: Exception) -> Row:
            if isinstance(error, Halt):
                self.halted(error)
            return {"error": "There is no such tool. Use one from the list."}

        agent = LlmAgent(name="luna", model=model, instruction=lambda _context: prompt, tools=list(tools), generate_content_config=config,
                         before_tool_callback=unknown, on_tool_error_callback=failed_tool, before_model_callback=self._stop_if_ended)
        sessions = InMemorySessionService()
        runner = Runner(app_name=APP, agent=agent, session_service=sessions)
        try:
            chat = await sessions.create_session(app_name=APP, user_id="person")
            for content in before:
                await sessions.append_event(chat, Event(author="luna" if content.role == "model" else "user", content=content))
            events = runner.run_async(user_id="person", session_id=chat.id, new_message=types.Content(role="user", parts=[types.Part(text=question)]),
                                      run_config=RunConfig(max_llm_calls=calls, streaming_mode=StreamingMode.SSE, telemetry=metadata_only()))
            async with aclosing(events):
                async for _ in events:
                    if self.ended:
                        break
        except Exception as exc:
            if type(exc).__name__ == "LlmCallsLimitExceededError":
                exc = Halt("failed", LunaError(ErrorCode.LIMIT_EXCEEDED, "This took more steps than one answer may use. Ask for a part of it."))
            self.halted(exc)
        finally:
            with suppress(Exception):
                await runner.close()
        if self.ended:
            raise self.ended

    def _stop_if_ended(self, callback_context: Any, llm_request: LlmRequest) -> LlmResponse | None:
        return LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Stopped.")])) if self.ended else None


@dataclass
class Turn:
    """The state of one answer."""

    request: Row
    revision: int = 0
    model: str = ""
    steps: int = 0
    evidence: list[str] = field(default_factory=list)

    @property
    def message_id(self) -> str:
        return str(self.request["message_id"])

    async def permitted(self) -> None:
        def look() -> None:
            person = load_principal(bytes(self.request["session_hash"]))
            if person is None or person.user_id != str(self.request["user_id"]) or person.tenant_id != str(self.request["tenant_id"]):
                raise LunaError(ErrorCode.UNAUTHENTICATED, "You are no longer signed in.")
            with tx() as conn:
                row = usable(conn, person.tenant_id, None)
                if row["revision"] != self.revision:
                    raise LunaError(ErrorCode.CONFLICT, "An admin changed the model connection during this answer. Ask again.")

        await asyncio.to_thread(look)

    async def record(self, sent: int, made: int, estimated: bool) -> None:
        def save() -> None:
            with tx() as conn:
                record_usage(conn, self.request["tenant_id"], self.request["user_id"], "answer", self.request["id"], self.model, sent, made, estimated)

        await asyncio.to_thread(save)

    async def call(self, name: str, arguments: Row) -> Row:
        """Ask the tools service, and wait."""
        self.steps += name != LIST
        if self.steps > TOOL_CALLS:
            raise Halt("failed", LunaError(ErrorCode.LIMIT_EXCEEDED, "This took more steps than one answer may use. Ask for a part of it."))

        def ask() -> str:
            with tx() as conn:
                return conversations.submit(conn, self.request["tenant_id"], "tool", {"name": name, "arguments": arguments, "step": self.steps}, user_id=self.request["user_id"],
                                            session=bytes(self.request["session_hash"]), message_id=self.message_id)

        request_id = await asyncio.to_thread(ask)
        deadline = time.monotonic() + TOOL_SECONDS
        while (row := await asyncio.to_thread(conversations.outcome, request_id, self.request["tenant_id"])) is None:
            if time.monotonic() > deadline:
                return {"error": "This took too long. Try something smaller."}
            await asyncio.sleep(0.12)
        if row["status"] == "failed":
            if row["error_code"] == ErrorCode.UNAUTHENTICATED:
                raise Halt("failed", LunaError(ErrorCode.UNAUTHENTICATED, "You are no longer signed in."))
            return {"error": row["error_message"]}
        self.evidence.append(json.dumps(row["result"], ensure_ascii=False))
        return row["result"]


async def answer(request: Row) -> None:
    """Never raises for a problem with the answer; the problem is stored with the message."""
    turn, key = Turn(request), None

    def load() -> tuple[Any, Row, Any, Row, list[Row], str]:
        person = load_principal(bytes(request["session_hash"]))
        if person is None or person.user_id != str(request["user_id"]) or person.tenant_id != str(request["tenant_id"]):
            raise LunaError(ErrorCode.UNAUTHENTICATED, "You are no longer signed in.")
        with tx() as conn:
            row = usable(conn, person.tenant_id, person.user_id)
            message = conversations.message(conn, person, turn.message_id)
            chat = conversations.conversation(conn, person, message["conversation_id"])
            earlier = conn.execute("SELECT number, author, status, content, sources FROM messages WHERE conversation_id = %s AND number < %s AND status <> 'removed' ORDER BY number DESC LIMIT 60",
                                   (chat["id"], message["number"])).fetchall()[::-1]
            project = conn.execute("SELECT name FROM projects WHERE id = %s", (chat["project_id"],)).fetchone()["name"]
            conversations.begin(conn, turn.message_id, model_name(row))
            return person, row, tenant_policy(conn, person.tenant_id), message, earlier, project

    writer, link = Writer(turn.message_id), None
    try:
        person, row, policy, message, earlier, project = await asyncio.to_thread(load)
        turn.revision, turn.model = row["revision"], model_name(row)
        question, before = earlier[-1], earlier[:-1]
        turn.evidence = [m["content"] for m in earlier]
        key = unseal(row)
        link = connect(row, key, policy)
        offered = await turn.call(LIST, {})
        if "abilities" not in offered:
            raise LunaError(ErrorCode.INTERNAL, "Luna's tools are not running. Ask an admin to check the service.")
        turn.evidence.pop()  # the list of abilities is not evidence for a figure
        prompt = instruction(person, message["focus"], before, project)
        model = Metered(model=row["model"], inner=link.model(), allowed=turn.permitted, record=turn.record, say=writer.add, started=writer.restart, halted=(loop := Loop()).halted)
        async with asyncio.timeout(ANSWER_SECONDS):
            await loop.run(model, prompt, [Requested(a, turn.call) for a in offered["abilities"]], link.config(OUTPUT_TOKENS), history(before), question["content"])
        await writer.flush()
        if not writer.text.strip():
            raise LunaError(ErrorCode.INTERNAL, "The model returned no answer. Try again, or ask in another way.")
        await close(turn.message_id, "complete", unverified=unverified_figures(writer.text, turn.evidence))
    except asyncio.CancelledError:
        raise
    except Halt as halt:
        await close(turn.message_id, halt.status, halt.error, writer)
    except Exception as exc:
        problem, _ = explain(exc, key)
        log.warning("answer_failed", extra={"luna": {"exception": type(exc).__name__, "code": problem.code}})
        await close(turn.message_id, "failed", problem, writer)
    finally:
        if link:
            with suppress(Exception):
                await link.close()


async def close(message_id: str, status: str, error: LunaError | None = None, writer: Writer | None = None, unverified: list[str] | None = None) -> None:
    if writer and writer.waiting:
        with suppress(Exception):
            await writer.flush()

    def save() -> None:
        with tx() as conn:
            conversations.finish(conn, message_id, status, error=error, unverified=unverified or ())

    with suppress(LunaError):  # the dataset behind it was deleted meanwhile
        await asyncio.to_thread(save)
