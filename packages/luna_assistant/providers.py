"""Builds the model an admin connected, for ADK. Names come from the provider or the admin, never from here."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
import httpx2
from anthropic import AsyncAnthropic
from google.adk.integrations.openai import OpenAIGenerateContentConfig, OpenAILlm
from google.adk.models import BaseLlm
from google.adk.models.anthropic_llm import AnthropicGenerateContentConfig, AnthropicLlm
from google.adk.models.google_llm import Gemini
from google.genai import Client, types
from openai import AsyncOpenAI

from luna_domain.assistant import Provider
from luna_domain.contracts import Policy
from luna_domain.errors import ErrorCode, LunaError
from luna_platform.addresses import parse
from luna_platform.db import Row

from .egress import client

MOST_MODELS = 500
# The libraries would otherwise fall back to these, and use a key or address nobody entered on the page.
for _name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "GOOGLE_API_KEY",
              "GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GEMINI_BASE_URL"):
    os.environ.pop(_name, None)


class _OpenAI(OpenAILlm):
    """OpenAI and Azure name the output limit `max_completion_tokens` for every current model; other servers know `max_tokens`.

    ADK has no word for switching thinking off, although the protocol does.
    """

    renamed: bool = False
    no_thinking: bool = False

    async def _generate_content_streaming(self, kwargs: dict[str, Any]):  # type: ignore[no-untyped-def]
        if self.renamed and "max_tokens" in kwargs:
            kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        if self.no_thinking:
            kwargs["reasoning_effort"] = "none"
        async for response in super()._generate_content_streaming(kwargs):
            yield response


@dataclass
class Connection:
    """An open connection to the organization's provider."""

    row: Row
    http: Any
    sdk: Any

    async def close(self) -> None:
        await self.http.aclose()

    def model(self) -> BaseLlm:
        provider, name = Provider(self.row["provider"]), self.row["model"]
        if not name:
            raise LunaError(ErrorCode.CONFLICT, "Choose a model first.")
        if provider is Provider.ANTHROPIC:
            return AnthropicLlm(model=name, client=self.sdk)
        if provider is Provider.GEMINI:
            return Gemini(model=name, client=self.sdk)
        return _OpenAI(model=name, client=self.sdk, renamed=provider is not Provider.COMPATIBLE, no_thinking=self.row["effort"] == "none")

    def config(self, max_output_tokens: int) -> types.GenerateContentConfig:
        """Output limit and how long the model may think. Without a choice, the model does what it usually does."""
        provider, effort = Provider(self.row["provider"]), self.row["effort"]
        if provider is Provider.ANTHROPIC:
            return AnthropicGenerateContentConfig(max_output_tokens=max_output_tokens, effort=effort)
        if provider is Provider.GEMINI:
            thinking = None if effort is None else types.ThinkingConfig(thinking_level=types.ThinkingLevel(effort.upper()))
            return types.GenerateContentConfig(max_output_tokens=max_output_tokens, thinking_config=thinking)
        return OpenAIGenerateContentConfig(max_output_tokens=max_output_tokens, effort=None if effort == "none" else effort)

    async def models(self) -> list[str] | None:
        """What the provider says it offers, or None when it has no list of names that can be used."""
        provider, names = Provider(self.row["provider"]), []
        if provider is Provider.AZURE:  # Azure lists what could be deployed, not what this organization deployed
            return None
        if provider is Provider.GEMINI:
            async for item in await self.sdk.aio.models.list(config={"page_size": 200}):
                if "generateContent" in (item.supported_actions or []):
                    names.append((item.name or "").removeprefix("models/"))
                if len(names) >= MOST_MODELS:
                    break
        else:
            async for item in self.sdk.models.list():
                names.append(item.id)
                if len(names) >= MOST_MODELS:
                    break
        return sorted({n[:200] for n in names if n})


def connect(row: Row, key: str | None, policy: Policy) -> Connection:
    address, provider = parse(row["provider"], row["address"]), Provider(row["provider"])
    limits = {"allow_public": policy.allow_external_provider, "allow_private": row["private_approved"]}
    if provider is not Provider.COMPATIBLE and not key:
        raise LunaError(ErrorCode.CONFLICT, "Enter the API key first.")
    if provider is Provider.ANTHROPIC:
        http = client(httpx, address, **limits)
        return Connection(row, http, AsyncAnthropic(api_key=key, base_url=address.url, http_client=http, max_retries=2))
    http = client(httpx2, address, **limits)
    if provider is Provider.GEMINI:
        return Connection(row, http, Client(api_key=key, vertexai=False, http_options=types.HttpOptions(base_url=address.url, httpx_async_client=http)))
    return Connection(row, http, AsyncOpenAI(api_key=key or "none", base_url=address.url, http_client=http, max_retries=0 if provider is Provider.COMPATIBLE else 2))


# --- what went wrong, in plain words -----------------------------------------------------------

def explain(exc: BaseException, key: str | None = None) -> tuple[LunaError, str | None]:
    """A message for anyone, and the provider's own words for the admin who is setting it up."""
    seen: BaseException | None = exc
    for _ in range(8):
        if isinstance(seen, LunaError):
            return seen, None
        if seen is None:
            break
        seen = seen.__cause__ or seen.__context__
    kind, status = type(exc).__name__, getattr(exc, "status_code", None) or getattr(exc, "code", None)
    said = None if status in (401, 403) else _said(exc, key)
    if "Timeout" in kind or isinstance(exc, TimeoutError):
        return LunaError(ErrorCode.JOB_TIMEOUT, "The model took too long to answer."), None
    if status in (401, 403):
        return LunaError(ErrorCode.CONFLICT, "The model provider refused the API key. An admin can enter it again in Settings, under Model."), None
    if status == 404:
        return LunaError(ErrorCode.NOT_FOUND, "The model provider does not know this model, or the address is not right."), said
    if status == 429:
        return LunaError(ErrorCode.QUOTA_EXCEEDED, "The model provider is not accepting more requests right now. Its own limit or credit may be used up."), said
    if status in (400, 413, 422):
        return LunaError(ErrorCode.VALIDATION_FAILED, "The model could not accept this request. The conversation may be too long for it, or it may not be able to use tools."), said
    if isinstance(status, int) and status >= 500:
        return LunaError(ErrorCode.INTERNAL, "The model provider has a problem right now. Try again in a moment."), said
    if "Connect" in kind:
        return LunaError(ErrorCode.INTERNAL, "The model could not be reached. Check that it is running and that the address is right."), None
    return LunaError(ErrorCode.INTERNAL, "The model stopped unexpectedly. Try again."), None


def _said(exc: BaseException, key: str | None) -> str | None:
    text = str(getattr(exc, "message", "") or exc)
    if key:
        text = text.replace(key, "•••")
    return " ".join(re.sub(r"[^\x20-\x7e\u00a0-\uffff]", " ", text).split())[:400] or None
