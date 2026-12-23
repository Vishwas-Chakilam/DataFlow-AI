"""Runs the planner agent on Google ADK and falls back to local rules when a hosted model cannot finish."""

from __future__ import annotations

import asyncio
import importlib
import logging
from contextlib import aclosing
from dataclasses import replace
from typing import Any

from google.adk.agents import LlmAgent, RunConfig
from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import Field, field_validator

from luna_domain.contracts import Strict
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.graph import Graph, GraphEdge, GraphNode, bootstrap_graph, compile_graph
from luna_domain.planning import AgentStep, ModelCall, PlannerObservation, PlanOutcome

from .evidence import compile_context
from .guard import KICKOFF, ContainedModel, Guard, find_forbidden
from .guidance import Guidance, apply_presets, keep_presets, texts, with_aliases
from .provider import PROMPT, PROMPT_VERSION, build_model, planner_id
from .rules_model import LunaRulesModel
from .skill_tools import PlannerSkills
from .telemetry import metadata_only
from .tools import FallbackReason, PlanningSession, build_tools, evaluate

logger = logging.getLogger("luna_agent")
_APP = "luna_agent"

# ADK imports about 500 modules during its first run. On a busy worker that took longer than the planning
# deadline, so they are loaded here, at worker start.
for _module in ("flows.llm_flows.auto_flow", "tools.agent_tool", "workflow._workflow", "agents._agent_router"):
    importlib.import_module(f"google.adk.{_module}")


class PlannerSettings(Strict):
    """Provider API keys are read from the environment by ADK and are never part of the settings."""

    model: str | None = Field(None, description="Exact hosted model name; None plans with local rules")
    connected: Any = Field(None, exclude=True, repr=False, description="The model itself, when the caller already holds a connection to it")
    max_model_calls: int = Field(8, ge=1, le=32)
    max_tool_calls: int = Field(16, ge=1, le=64)
    timeout_seconds: float = Field(60, gt=0, le=600)
    max_output_tokens: int = Field(8192, ge=256, le=65_536)
    max_total_tokens: int = Field(200_000, ge=1_000)
    max_request_bytes: int = Field(512_000, ge=1_000)

    @field_validator("model")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


_LOCAL = PlannerSettings(max_model_calls=8, timeout_seconds=30)


async def propose_plan(
    observation: PlannerObservation, settings: PlannerSettings, forbidden_terms: frozenset[str] = frozenset(), guidance: Guidance | None = None,
) -> PlanOutcome:
    """Plan or replan. The returned graph has passed the compiler and is still aliased."""
    _require_plannable(observation)
    guidance = guidance or Guidance()
    outcome = await _propose(observation, settings, forbidden_terms, guidance)
    if guidance.presets:
        def failures(graph: Graph) -> list[str]:
            plan, problems = evaluate(observation, graph)
            return [] if plan else [p.code for p in problems]

        settle = apply_presets if observation.phase == "initial" else keep_presets
        graph, decisions, used = settle(observation, outcome.graph, outcome.decisions, guidance.presets, failures)
        outcome = outcome.model_copy(update={"graph": graph, "decisions": decisions, "guidance": outcome.guidance | ({"presets": used} if used else {})})
    return outcome


async def _propose(observation: PlannerObservation, settings: PlannerSettings, forbidden_terms: frozenset[str], guidance: Guidance) -> PlanOutcome:
    reason: FallbackReason | None = None
    steps: list[AgentStep] = []
    calls: list[ModelCall] = []
    sent: dict[str, str] = {}
    if settings.model is not None:
        hosted = await _hosted_attempt(observation, settings, forbidden_terms, guidance)
        if hosted.accepted:
            return _outcome(hosted, planner_id(settings.model), guidance=guidance)
        steps, calls, sent, reason = hosted.steps, hosted.calls, hosted.sent, hosted.stop or FallbackReason.INVALID_PROPOSAL
        logger.warning("hosted planner not used: %s", reason.value)
    local = PlanningSession(observation=observation)
    await _run(local, LunaRulesModel(), _LOCAL)
    if not local.accepted:
        codes = sorted({code for s in local.steps if s.outcome != "ok" for code in s.detail.split(",") if code})
        raise LunaError(ErrorCode.INTERNAL, "The built-in planner could not produce a plan.", details={"codes": codes})
    return _outcome(local, planner_id(None), steps, reason, calls, guidance, sent)


def _outcome(
    session: PlanningSession, planner: str, earlier: list[AgentStep] | None = None, reason: FallbackReason | None = None,
    calls: list[ModelCall] | None = None, guidance: Guidance | None = None, sent: dict[str, str] | None = None,
) -> PlanOutcome:
    assert session.accepted is not None

    def status(name: str) -> str:  # the built-in rules cannot read text, and the record says so
        if not session.hosted:
            return (sent or {}).get(name, "not_used")  # an outside model may have received it before the rules took over
        return "withheld" if name not in session.own_skills else "read" if name in session.skills else "offered"

    used = [{"name": o.skill.name, "version": o.version, "status": status(o.skill.name)} for o in guidance.skills] if guidance else []
    steps = [s.model_copy(update={"index": i}) for i, s in enumerate([*(earlier or []), *session.steps], start=1)]
    return PlanOutcome(
        graph=session.accepted, decisions=session.decisions, planner=planner, prompt_version=PROMPT_VERSION,
        fallback_reason=reason.value if reason else None, steps=steps, calls=[*(calls or []), *session.calls],
        guidance={"skills": used} if used else {},
    )


def _require_plannable(obs: PlannerObservation) -> None:
    """Refuse early when no plan could ever compile, instead of failing as a retryable internal error."""
    if obs.phase == "replan" and obs.current_graph is None:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "A revised plan needs the current workflow.")
    smallest = bootstrap_graph()
    smallest.nodes.append(GraphNode(id="publish", kind="publish", params={"include_cleaned_dataset": False}))
    smallest.edges.append(GraphEdge(source="profile", source_port="profile", target="publish", target_port="evidence"))
    problems = [d for d in compile_graph(smallest, compile_context(obs)).diagnostics if d.severity == "error"]
    if problems:
        denied = any(d.code.startswith("POLICY") for d in problems)
        raise LunaError(
            ErrorCode.POLICY_DENIED if denied else ErrorCode.GRAPH_INVALID, problems[0].message,
            details={"codes": sorted({d.code for d in problems})},
        )


async def _hosted_attempt(obs: PlannerObservation, settings: PlannerSettings, forbidden: frozenset[str], guidance: Guidance) -> PlanningSession:
    session = PlanningSession(
        observation=obs, hosted=True, forbidden_terms=forbidden, max_tool_calls=settings.max_tool_calls,
        max_request_bytes=settings.max_request_bytes, max_total_tokens=settings.max_total_tokens,
    )
    if not obs.policy.allow_external_provider:
        session.fail(FallbackReason.PROVIDER_DENIED_BY_POLICY)
        return session
    for own in guidance.skills:
        ready = replace(own, skill=with_aliases(own.skill, guidance.aliases))
        # A skill that still names a column or the file stays here; it must not stop the whole plan.
        if not find_forbidden(texts(ready.skill), forbidden):
            session.own_skills[ready.skill.name] = ready
    try:
        model = build_model(settings)
    except Exception as exc:
        logger.warning("planner model could not be built: %s", exc.message if isinstance(exc, LunaError) else type(exc).__name__)
        session.fail(FallbackReason.PROVIDER_UNAVAILABLE, detail="model_not_available")
        return session
    await _run(session, model, settings)
    return session


def build_agent(session: PlanningSession, model: BaseLlm, max_output_tokens: int) -> LlmAgent:
    guard = Guard(session)
    return LlmAgent(
        name="luna_planner",
        model=ContainedModel(model=model.model, inner=model, on_failure=session.fail, on_call=session.calls.append if session.hosted else None),
        instruction=lambda _context: PROMPT,  # a plain string would have its braces filled from session state
        tools=[*build_tools(session), PlannerSkills([o.skill for o in session.own_skills.values()])],
        generate_content_config=types.GenerateContentConfig(max_output_tokens=max_output_tokens),
        before_model_callback=guard.before_model,
        after_model_callback=guard.after_model,
        before_tool_callback=guard.before_tool,
        after_tool_callback=guard.after_tool,
    )


async def _run(session: PlanningSession, model: BaseLlm, settings: PlannerSettings) -> None:
    """One ADK invocation. Every way to fail ends as a code on the session."""
    sessions = InMemorySessionService()
    runner = Runner(
        app_name=_APP, agent=build_agent(session, model, settings.max_output_tokens), session_service=sessions
    )
    config = RunConfig(max_llm_calls=settings.max_model_calls, telemetry=metadata_only())
    try:
        async with asyncio.timeout(settings.timeout_seconds):
            chat = await sessions.create_session(app_name=_APP, user_id="planner")
            message = types.Content(role="user", parts=[types.Part(text=KICKOFF)])
            events = runner.run_async(user_id="planner", session_id=chat.id, new_message=message, run_config=config)
            async with aclosing(events):
                async for _ in events:
                    pass
    except TimeoutError:
        session.fail(FallbackReason.PROVIDER_TIMEOUT)
    except LlmCallsLimitExceededError:
        session.fail(FallbackReason.STEP_LIMIT, detail="model_calls")
    except Exception as exc:
        logger.warning("planner run failed: %s", type(exc).__name__)
        session.fail(FallbackReason.PROVIDER_UNAVAILABLE, detail="run_failed")
    finally:
        await runner.close()


