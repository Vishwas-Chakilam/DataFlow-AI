"""Observations and stand-ins for hosted models. Nothing here touches a network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Any

from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
from google.genai import types
from pydantic import PrivateAttr

from luna_agent.demo import sample_observation
from luna_agent.rules_model import build_plan
from luna_domain.contracts import Budget, Policy
from luna_domain.planning import PlannerObservation

Step = Any  # (tool, args) | list of them | str | Exception | seconds | callable(request) -> Step


def observe(contract: bool = True, *, policy: dict | None = None, budget: dict | None = None, **changes) -> PlannerObservation:
    """The demo observation with changes, re-validated."""
    base = sample_observation(contract)
    data = base.model_dump() | {
        "policy": (base.policy.model_dump() | (policy or {})), "budget": base.budget.model_dump() | (budget or {}),
    } | changes
    return PlannerObservation.model_validate(data)


def hosted(contract: bool = True, **changes) -> PlannerObservation:
    policy = {"allow_external_provider": True} | changes.pop("policy", {})
    return observe(contract, policy=policy, **changes)


def flag(obs: PlannerObservation, alias: str, **changes) -> PlannerObservation:
    columns = [c.model_copy(update=changes) if c.alias == alias else c for c in obs.columns]
    return obs.model_copy(update={"columns": columns})


def plan_args(obs: PlannerObservation) -> dict[str, Any]:
    return build_plan(obs).model_dump(mode="json", exclude_none=True)


class ScriptedModel(BaseLlm):
    """Plays fixed steps; the last one repeats forever. Keeps a copy of every request it receives."""

    model: str = "gemini-9.9-test"
    script: list[Any]
    _requests: list[LlmRequest] = PrivateAttr(default_factory=list)

    @property
    def capabilities(self) -> LlmCapabilities:
        return LlmCapabilities(output_schema_and_tools=False)

    @property
    def requests(self) -> list[LlmRequest]:
        return self._requests

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        self._requests.append(llm_request.model_copy(deep=True))
        step = self.script[min(len(self._requests), len(self.script)) - 1]
        if isinstance(step, Callable):
            step = step(llm_request)
        if isinstance(step, int | float):
            await asyncio.sleep(step)
            step = "too late"
        if isinstance(step, Exception):
            raise step
        if isinstance(step, LlmResponse):
            yield step
            return
        if isinstance(step, str):
            parts = [types.Part(text=step)]
        else:
            calls = step if isinstance(step, list) else [step]
            parts = [types.Part(function_call=types.FunctionCall(name=n, args=a)) for n, a in calls]
        usage = types.GenerateContentResponseUsageMetadata(prompt_token_count=900, candidates_token_count=100, total_token_count=1000)
        yield LlmResponse(content=types.Content(role="model", parts=parts), usage_metadata=usage)


OBSERVE = ("observe_dataset", {})
STAGES = ("list_stages", {})
__all__ = ["OBSERVE", "STAGES", "Budget", "Policy", "ScriptedModel", "flag", "hosted", "observe", "plan_args"]
