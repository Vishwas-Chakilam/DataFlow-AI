"""Plans a run with the connected model. It sees what the planner always sees: column aliases and numbers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
from google.genai import types

from luna_agent.guidance import Guidance
from luna_agent.planner import PlannerSettings, propose_plan
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.planning import PlannerObservation
from luna_platform.addresses import parse
from luna_platform.db import Row, tx
from luna_platform.modelkey import unseal
from luna_platform.models import model_name, record_usage, usable

from .egress import check
from .providers import connect

PLAN_SECONDS = 90


class Effort(BaseLlm):
    """Adds the thinking level the admin chose, which the planner knows nothing about."""

    inner: BaseLlm
    chosen: types.GenerateContentConfig

    @property
    def capabilities(self) -> LlmCapabilities:
        return self.inner.capabilities

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        config = self.chosen.model_copy()
        for name in llm_request.config.model_fields_set:
            setattr(config, name, getattr(llm_request.config, name))
        llm_request.config, llm_request.model = config, self.inner.model
        # Always streamed: some providers refuse long answers otherwise, and usage arrives the same way.
        async with aclosing(self.inner.generate_content_async(llm_request, True)) as responses:
            async for response in responses:
                if not response.partial:
                    yield response


async def plan(request: Row) -> Row:
    payload = request["payload"]
    observation = PlannerObservation.model_validate(payload["observation"])

    def load() -> Row:
        with tx() as conn:
            row = usable(conn, request["tenant_id"])
        if not row["use_for_planning"]:
            raise LunaError(ErrorCode.CONFLICT, "The connected model is not used for planning.")
        return row

    row = await asyncio.to_thread(load)
    spent: list[Any] = []
    try:
        # The rule in the policy is about outside providers. An approved server on the organization's own network is not one.
        await asyncio.to_thread(check, parse(row["provider"], row["address"]), allow_public=observation.policy.allow_external_provider, allow_private=row["private_approved"])
        observation = observation.model_copy(update={"policy": observation.policy.model_copy(update={"allow_external_provider": True})})
    except LunaError as exc:
        if exc.code is not ErrorCode.POLICY_DENIED:
            raise
        observation = observation.model_copy(update={"policy": observation.policy.model_copy(update={"allow_external_provider": False})})
    link = connect(row, unseal(row), observation.policy)
    try:
        settings = PlannerSettings(model=row["model"], timeout_seconds=PLAN_SECONDS, connected=_Counted(model=row["model"], inner=Effort(model=row["model"], inner=link.model(), chosen=link.config(8192)), seen=spent.append))
        outcome = await propose_plan(observation, settings, frozenset(payload["forbidden"]), Guidance.unpack(payload["guidance"]))
    finally:
        await link.close()

    def save() -> None:
        with tx() as conn:
            for usage in spent:
                record_usage(conn, request["tenant_id"], None, "plan", request["id"], model_name(row), usage.prompt_token_count or 0, usage.candidates_token_count or 0, False)

    await asyncio.to_thread(save)
    if outcome.fallback_reason is None:
        outcome = outcome.model_copy(update={"planner": model_name(row)})
    # The policy given to the planner was adjusted above, and the plan itself does not carry it.
    return outcome.model_dump(mode="json")


class _Counted(BaseLlm):
    inner: BaseLlm
    seen: Any

    @property
    def capabilities(self) -> LlmCapabilities:
        return self.inner.capabilities

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        async with aclosing(self.inner.generate_content_async(llm_request, stream)) as responses:
            async for response in responses:
                if response.usage_metadata:
                    self.seen(response.usage_metadata)
                yield response
