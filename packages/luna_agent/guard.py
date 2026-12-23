"""Limits around every model call and tool call, and the egress check for hosted models."""

from __future__ import annotations

import inspect
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing
from datetime import UTC, datetime
from enum import Enum
from functools import lru_cache
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
from google.adk.tools import BaseTool, ToolContext
from google.genai import types
from pydantic import BaseModel

from luna_domain.planning import ModelCall, PlannerObservation

from .provider import PROMPT
from .rules_model import zero_usage
from .skill_tools import LOAD_RESOURCE, LOAD_SKILL, load_skills, skill_catalog
from .tools import (
    MEMORY_NOTE,
    SKILLS_NOTE,
    TOOL_NAMES,
    FallbackReason,
    PlanningSession,
    build_tools,
    content_digest,
    stage_catalog,
)

logger = logging.getLogger("luna_agent")

KICKOFF = "Plan the analysis."
STOP_TEXT = "Planning stopped."
MAX_CALLS_PER_TURN = 4
MAX_ARGUMENT_BYTES = 128_000
_ALIAS = re.compile(r"c\d{1,4}")
# Fixed text ADK itself adds to a request: the agent's identity, roles and schema titles.
_FRAMEWORK_TEXT = "You are an agent. Your internal name is luna_planner. user model node arg edge arg decision arg"
# Our own keys and labels around an organization's skills and memories. The text inside them is never exempt.
# These avoid words that are likely column names, because a column called like one of them would no longer be caught.
_LABELS = ["skill_name", "instructions", "memory", "own_skills", "about", "items", "name", "description", MEMORY_NOTE, SKILLS_NOTE]
_MODEL_PARTS = {"text", "thought", "thought_signature", "function_call"}


def stop_response() -> LlmResponse:
    """A final answer without a tool call: ADK ends the run on it."""
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=STOP_TEXT)]), usage_metadata=zero_usage())


# --- forbidden terms -------------------------------------------------------------------------


def strings(value: Any) -> Iterator[str]:
    """Every string a value carries, dict keys included. SDK field names are not content.

    Bytes are skipped: only a provider's own opaque thought signatures can reach a request as bytes,
    and random bytes would match short column names.
    """
    if isinstance(value, Enum):
        yield str(value.value)
    elif isinstance(value, str):
        yield value
    elif isinstance(value, BaseModel):
        for name in value.model_fields_set:
            yield from strings(getattr(value, name))
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value, list | tuple | set | frozenset):
        for item in value:
            yield from strings(item)


def _words(text: str) -> str:
    """Case-folded words, so `Late_Payment`, `late-payment` and `late payment` are the same term."""
    return f" {' '.join(re.findall(r'[^\W_]+', text.casefold()))} "


@lru_cache(maxsize=1)
def _vocabulary() -> str:
    """Words in our own fixed text. Seeing one of these in a request says nothing about a dataset."""
    tools = build_tools(PlanningSession(observation=PlannerObservation.model_construct()))
    fixed = [PROMPT, _FRAMEWORK_TEXT, KICKOFF, STOP_TEXT, stage_catalog(), PlannerObservation.model_json_schema(),
             skill_catalog(), [s.instructions for s in load_skills().values()], _LABELS,
             [inspect.getdoc(t.func) for t in tools], [list(inspect.signature(t.func).parameters) for t in tools]]
    return "\n".join(_words(s) for s in strings(fixed))


def find_forbidden(content: Any, terms: frozenset[str]) -> bool:
    """Whether any term appears as whole words. Terms already in our fixed text cannot be told apart and are skipped."""
    vocabulary = _vocabulary()
    words, symbols = set(), set()
    for term in terms:
        normalized = _words(term)
        if not normalized.strip():
            if term.strip():
                symbols.add(term.strip())
        elif normalized not in vocabulary and not _ALIAS.fullmatch(normalized.strip()):
            words.add(normalized)
    for text in strings(content):
        if any(symbol in text for symbol in symbols if symbol not in PROMPT):
            return True
        normalized = _words(text)
        if any(term in normalized for term in words):
            return True
    return False


# --- callbacks -------------------------------------------------------------------------------


class Guard:
    """ADK callbacks bound to one planning session."""

    def __init__(self, session: PlanningSession):
        self.session = session

    def before_model(self, callback_context: CallbackContext, llm_request: LlmRequest) -> LlmResponse | None:
        s = self.session
        if s.stop is None and s.hosted:
            self._check_egress(llm_request)
        if s.stop is None and s.tokens >= s.max_total_tokens:
            s.fail(FallbackReason.STEP_LIMIT, detail="token_budget")
        return stop_response() if s.stop else None

    def _check_egress(self, request: LlmRequest) -> None:
        s = self.session
        if not s.observation.policy.allow_external_provider:
            return s.fail(FallbackReason.PROVIDER_DENIED_BY_POLICY)
        if not self._is_ours(request):
            return s.fail(FallbackReason.UNSAFE_REQUEST, detail="unverified_content")
        outbound = [request.contents, request.config]
        if find_forbidden(outbound, s.forbidden_terms):
            return s.fail(FallbackReason.UNSAFE_REQUEST, detail="forbidden_term")
        opaque = sum(len(p.thought_signature or b"") for c in request.contents for p in c.parts or [])
        if opaque + sum(len(text.encode()) for text in strings(outbound)) > s.max_request_bytes:
            return s.fail(FallbackReason.STEP_LIMIT, detail="request_size")
        for reply in (p.function_response.response or {} for c in request.contents for p in c.parts or [] if p.function_response):
            for own in reply.get("own_skills", {}).get("items", []):
                s.sent.setdefault(own["name"], "listed")
            if "instructions" in reply and reply["skill_name"] in s.own_skills:
                s.sent[reply["skill_name"]] = "sent"
        return None

    def _is_ours(self, request: LlmRequest) -> bool:
        """Only our prompt, our tools, our tool results and the model's own earlier turns may go out."""
        config = request.config
        if not isinstance(config.system_instruction, str) or PROMPT not in config.system_instruction:
            return False
        declared = [f.name for tool in config.tools or [] for f in getattr(tool, "function_declarations", None) or []]
        if not set(declared) <= set(self.session.tool_names):
            return False
        return all(self._is_our_part(c.role, p) for c in request.contents for p in c.parts or [])

    def _is_our_part(self, role: str | None, part: types.Part) -> bool:
        filled = {name for name in part.model_fields_set if getattr(part, name) is not None}
        if role == "model":
            return filled <= _MODEL_PARTS
        if part.function_response:
            return filled == {"function_response"} and content_digest(part.function_response.response) in self.session.emitted
        return filled == {"text"} and part.text == KICKOFF

    def after_model(self, callback_context: CallbackContext, llm_response: LlmResponse) -> LlmResponse | None:
        s = self.session
        if usage := llm_response.usage_metadata:
            s.tokens += usage.total_token_count or (usage.prompt_token_count or 0) + (usage.candidates_token_count or 0)
        parts = llm_response.content.parts if llm_response.content else None
        if sum(1 for p in parts or [] if p.function_call) > MAX_CALLS_PER_TURN:
            s.fail(FallbackReason.STEP_LIMIT, detail="fan_out")
            return stop_response()
        return None

    def before_tool(self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> dict[str, Any] | None:
        s = self.session
        if s.stop:
            return {"stopped": True}
        s.tool_calls += 1
        if s.tool_calls > s.max_tool_calls:
            s.fail(FallbackReason.STEP_LIMIT, detail="tool_budget")
            return {"stopped": True}
        if tool.name not in s.tool_names:
            s.record("unknown_tool", "rejected", "unknown_tool")
            return {"rejected": "unknown_tool", "available": list(s.tool_names)}
        if len(json.dumps(args, default=str).encode()) > MAX_ARGUMENT_BYTES:
            s.record(tool.name, "rejected", "arguments_too_large")
            s.reject("arguments_too_large")
            return {"rejected": "arguments_too_large"}
        if tool.name == LOAD_RESOURCE:
            return self._check_file(args.get("skill_name"), args.get("file_path"))
        return self._check_skill(args.get("skill_name")) if tool.name == LOAD_SKILL else None

    def _check_file(self, name: Any, path: Any) -> dict[str, Any] | None:
        """Only a listed file of an own skill that was loaded first."""
        s = self.session
        own = s.own_skills.get(name) if isinstance(name, str) and name in s.skills else None
        if own is None or not isinstance(path, str) or path not in own.skill.files:
            s.record(LOAD_RESOURCE, "rejected", "unknown_file")
            return {"rejected": "unknown_file"}
        return None

    def _check_skill(self, name: Any) -> dict[str, Any] | None:
        """Stop unknown names here: ADK would write them to a span. A repeat would only cost tokens."""
        s, known = self.session, {**load_skills(), **self.session.own_skills}
        if not isinstance(name, str) or name not in known:
            s.record(LOAD_SKILL, "rejected", "unknown_skill")
            return {"rejected": "unknown_skill", "available": list(known)}
        if name in s.skills:
            s.record(LOAD_SKILL, "rejected", "already_loaded")
            return {"rejected": "already_loaded"}
        s.skills.add(name)
        return None

    def after_tool(
        self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: dict[str, Any]
    ) -> dict[str, Any] | None:
        # ADK answers calls with missing arguments itself, with a lone "error" text.
        if set(tool_response) == {"error"}:
            self.session.record(tool.name, "rejected", "ARGUMENTS")
            self.session.reject(content_digest([tool.name, args]))
        changed = None
        if tool.name == LOAD_SKILL and "instructions" in tool_response:
            name = tool_response["skill_name"]
            changed = {"skill_name": name, "instructions": tool_response["instructions"]}
            if own := self.session.own_skills.get(name):
                items = [p for p in own.skill.files if "/" in p]
                changed |= {"about": SKILLS_NOTE} | ({"items": items} if items else {})
            tool_response = changed
            self.session.record(LOAD_SKILL, "ok", name)
        if tool.name == LOAD_RESOURCE and "content" in tool_response:
            self.session.record(LOAD_RESOURCE, "ok", tool_response["skill_name"])
            changed = tool_response = {"about": SKILLS_NOTE, "id": tool_response["file_path"], "text": tool_response["content"]}
        self.session.emitted.add(content_digest(tool_response))
        return changed


def _rename_unknown_calls(response: LlmResponse) -> None:
    """ADK puts tool names on spans, and an unknown name is model-written text."""
    for part in (response.content.parts if response.content else None) or []:
        if part.function_call and part.function_call.name not in (*TOOL_NAMES, LOAD_RESOURCE):
            part.function_call.name = "unknown_tool"


class ContainedModel(BaseLlm):
    """Turns a model's failure or stray text into a code before ADK can write it to a span or log."""

    inner: BaseLlm
    on_failure: Callable[[FallbackReason], None]
    on_call: Callable[[ModelCall], None] | None = None  # set for a hosted model

    @property
    def capabilities(self) -> LlmCapabilities:
        return self.inner.capabilities

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        at, started = datetime.now(UTC), time.monotonic()
        code: str | None = "cancelled"  # stays when the deadline or the caller ends the request
        used: tuple[int | None, int | None] = (None, None)
        try:
            async with aclosing(self.inner.generate_content_async(llm_request, stream)) as responses:
                async for response in responses:
                    if usage := response.usage_metadata:
                        used = usage.prompt_token_count, usage.candidates_token_count
                    if not response.error_code:
                        code = None
                        _rename_unknown_calls(response)
                        yield response
                        continue
                    cut_off = str(response.error_code).endswith("MAX_TOKENS")
                    code = "cut_off" if cut_off else "provider_error"
                    self.on_failure(FallbackReason.STEP_LIMIT if cut_off else FallbackReason.PROVIDER_UNAVAILABLE)
                    yield stop_response()
                    return
        except Exception as exc:
            kind = type(exc).__name__
            code = "timeout" if "Timeout" in kind else "provider_error"
            logger.warning("planner model failed: %s", kind)
            self.on_failure(FallbackReason.PROVIDER_TIMEOUT if "Timeout" in kind else FallbackReason.PROVIDER_UNAVAILABLE)
            yield stop_response()
        finally:
            if self.on_call:
                self.on_call(ModelCall(at=at, seconds=time.monotonic() - started, input_tokens=used[0], output_tokens=used[1], error_code=code))
