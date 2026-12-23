"""Hosted models behave badly in many ways. Each one ends in an accepted plan and a coded reason."""

from __future__ import annotations

import copy
import json
import logging
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from agent_fakes import OBSERVE, STAGES, ScriptedModel, hosted, observe, plan_args
from google.adk.models import LlmRequest, LlmResponse
from google.genai import types

from luna_agent import planner
from luna_agent.guard import KICKOFF, Guard, find_forbidden, strings
from luna_agent.guidance import Guidance, OwnSkill
from luna_agent.planner import PlannerSettings, propose_plan
from luna_agent.provider import PROMPT, build_model, planner_id
from luna_agent.rules_model import LunaRulesModel
from luna_agent.tools import PlanningSession, build_tools, observation_view
from luna_domain.errors import LunaError
from luna_domain.receipts import Decision
from luna_domain.skill_format import Skill

HOSTED = PlannerSettings(model="gemini-9.9-test", timeout_seconds=10)
REAL_NAMES = frozenset({"customer_id", "Late Payment", "issue_date", "invoices.csv", "Montant réglé", "note"})


def submit(obs, change=None):
    args = copy.deepcopy(plan_args(obs))
    if change:
        change(args)
    return "submit_plan", args


async def run(use_model, obs, *script, settings=HOSTED, terms=REAL_NAMES):
    model = use_model(ScriptedModel(script=list(script)))
    return await propose_plan(obs, settings, terms), model


def assert_fell_back(out, reason):
    assert (out.planner, out.fallback_reason) == ("luna-rules/1", reason)
    assert [s.index for s in out.steps] == list(range(1, len(out.steps) + 1))
    assert out.steps[-1].tool == "submit_plan" and out.steps[-1].outcome == "ok"


async def test_a_good_provider_plan_is_used(use_model):
    out, model = await run(use_model, hosted(), OBSERVE, STAGES, submit(hosted()))
    assert (out.planner, out.fallback_reason) == ("google:gemini-9.9-test", None)
    assert len(model.requests) == 3  # acceptance ends the run without another provider call
    assert out.graph.digest() == (await propose_plan(observe(), PlannerSettings())).graph.digest()


async def test_a_rejected_plan_can_be_corrected(use_model):
    def forget_missing(args):
        args["edges"] = [e | {"source": "deduplicate"} if e["target"] == "train" else e for e in args["edges"]]

    out, _ = await run(use_model, hosted(), OBSERVE, submit(hosted(), forget_missing), submit(hosted()))
    assert out.fallback_reason is None
    assert [(s.outcome, s.detail) for s in out.steps][1] == ("rejected", "TRAIN_ORDER")


async def test_hosted_facts_come_from_the_server(use_model):
    def invent(args):
        next(d for d in args["decisions"] if d["subject"] == "train")["facts"] = {"labeled_rows": 999_999, "accuracy": 0.99}

    out, _ = await run(use_model, hosted(), OBSERVE, submit(hosted(), invent))
    assert next(d for d in out.decisions if d.subject == "train").facts == {"labeled_rows": 2300}


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        (["I would rather chat."], "invalid_proposal"),
        ([ValueError("bad gateway")], "provider_unavailable"),
        ([type("ReadTimeout", (Exception,), {})()], "provider_timeout"),
        ([LlmResponse(error_code="SAFETY", error_message="blocked")], "provider_unavailable"),
        ([LlmResponse(error_code="MAX_TOKENS")], "step_limit"),
        ([OBSERVE], "step_limit"),
        ([[OBSERVE] * 5], "step_limit"),
        ([("delete_everything", {"path": "/"})], "step_limit"),
        ([("submit_plan", {"nodes": "all of them", "edges": [], "decisions": []})], "no_progress"),
        ([("submit_plan", {})], "no_progress"),
        ([submit(hosted(), lambda a: a["nodes"].pop())], "no_progress"),
        ([("submit_plan", {"nodes": [], "edges": [], "decisions": [], "x": "y" * 200_000})], "no_progress"),
    ],
)
async def test_bad_providers_fall_back(use_model, steps, reason):
    out, _ = await run(use_model, hosted(), *steps)
    assert_fell_back(out, reason)


async def test_different_invalid_plans_run_out_of_attempts(use_model):
    seen = iter(range(100))

    def vary(_request):
        return submit(hosted(), lambda a: a["nodes"].append({"id": f"extra-{next(seen)}", "kind": "nonsense"}))

    out, model = await run(use_model, hosted(), vary)
    assert_fell_back(out, "invalid_proposal")
    assert len(model.requests) == 4


async def test_a_slow_provider_is_cut_off(use_model):
    started = time.perf_counter()
    out, _ = await run(use_model, hosted(), 30, settings=PlannerSettings(model="gemini-9.9-test", timeout_seconds=0.3))
    assert_fell_back(out, "provider_timeout")
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("limits", [{"max_model_calls": 1}, {"max_tool_calls": 1}, {"max_total_tokens": 1000}])
async def test_budgets_bind_the_provider_but_not_the_fallback(use_model, limits):
    settings = PlannerSettings(model="gemini-9.9-test", **limits)
    out, model = await run(use_model, hosted(), OBSERVE, STAGES, submit(hosted()), settings=settings)
    assert_fell_back(out, "step_limit")
    assert len(model.requests) <= 2


async def test_request_size_is_capped(use_model):
    settings = PlannerSettings(model="gemini-9.9-test", max_request_bytes=1000)
    out, model = await run(use_model, hosted(), OBSERVE, settings=settings)
    assert_fell_back(out, "step_limit")
    assert model.requests == []


async def test_policy_denial_never_builds_the_model(monkeypatch):
    monkeypatch.setattr(planner, "build_model", lambda _s: pytest.fail("built"))
    assert_fell_back(await propose_plan(observe(), HOSTED), "provider_denied_by_policy")


# --- plans the server must refuse ------------------------------------------------------------


def _codes(out):
    return {code for s in out.steps if s.outcome == "rejected" for code in s.detail.split(",")}


def _params(args, node_id):
    return next(n for n in args["nodes"] if n["id"] == node_id)["params"]


def _train_anyway(args):
    donor = plan_args(hosted())
    args.update(nodes=donor["nodes"], edges=donor["edges"])


@pytest.mark.parametrize(
    ("obs", "change", "code"),
    [
        (hosted(contract=False), _train_anyway, "NO_PREDICTION_CONTRACT"),
        (hosted(labeled_rows=60), _train_anyway, "TRAINING_EVIDENCE"),
        (hosted(policy={"allow_model_export": False}), _train_anyway, "POLICY_EXPORT"),
        (hosted(), lambda a: a["nodes"][0].update(params={"max_reject_fraction": 0.5}), "FINISHED_STAGE_CHANGED"),
        (hosted(), lambda a: next(n for n in a["nodes"] if n["id"] == "deduplicate")["params"].update(key="c7"), "UNDECLARED_KEY"),
        (hosted(), lambda a: a["nodes"][2]["params"].update(date_order={"c6": "day_first"}), "UNDECLARED_DATE_ORDER"),
        (hosted(), lambda a: _params(a, "train").update(split="random"), "TIME_SPLIT_REQUIRED"),
        (hosted(), lambda a: _params(a, "train").update(promotion_margin=0), "QUALITY_BAR_LOWERED"),
        (hosted(), lambda a: _params(a, "export").update(tolerance=0.01), "QUALITY_BAR_LOWERED"),
        (hosted(), lambda a: _params(a, "missing").update(on_exceed="warn"), "REVIEW_REQUIRED"),
        (hosted(), lambda a: a["decisions"][0].update(rule_id="PLAN-999"), "UNKNOWN_RULE"),
        (hosted(), lambda a: a["decisions"][0].update(subject="payments"), "UNKNOWN_SUBJECT"),
        (hosted(), lambda a: a["decisions"][0].update(reason="c4 looks useful."), "ALIAS_IN_TEXT"),
        (hosted(), lambda a: a["decisions"][0].update(reason="long " * 100), "DECISION_TEXT"),
        (hosted(), lambda a: a.update(decisions=[d for d in a["decisions"] if d["subject"] != "segment"]), "MISSING_DECISION"),
    ],
)
async def test_policy_violations_are_refused(use_model, obs, change, code):
    out, _ = await run(use_model, obs, submit(obs, change))
    assert_fell_back(out, "no_progress")
    assert code in _codes(out)


async def _replan_observation():
    graph = (await propose_plan(observe(), PlannerSettings())).graph
    done = ["inspect", "profile", "standardize", "deduplicate", "missing"]
    return hosted().model_copy(update={"phase": "replan", "current_graph": graph, "finished_nodes": done})


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda a: next(n for n in a["nodes"] if n["id"] == "missing")["params"].update(on_exceed="warn"), "FINISHED_STAGE_CHANGED"),
        (lambda a: a["edges"].append({"source": "explore", "source_port": "insights", "target": "profile", "target_port": "table"}),
         "FINISHED_STAGE_CHANGED"),
        (lambda a: a["nodes"].append({"id": "more", "kind": "explore"}), "REPLAN_BUDGET"),
    ],
)
async def test_finished_work_cannot_be_rewritten(use_model, change, code):
    obs = await _replan_observation()
    out, _ = await run(use_model, obs, submit(obs, change))
    assert_fell_back(out, "no_progress")
    assert code in _codes(out)
    assert out.graph == obs.current_graph


# --- egress ----------------------------------------------------------------------------------


async def test_outbound_text_holds_no_real_names(use_model):
    obs = hosted().model_copy(update={"stage_facts": {"customer_id": {"labeled_rows": 5}}})
    _, model = await run(use_model, obs, OBSERVE, STAGES, submit(obs), terms=frozenset())
    outbound = {s for r in model.requests for s in strings([r.contents, r.config])}
    assert KICKOFF in outbound and any(PROMPT in s for s in outbound)
    for name in REAL_NAMES - {"note"}:
        assert not any(name.casefold() in s.casefold() for s in outbound)
    aliases = {s for s in outbound if s.startswith("c") and s[1:].isdigit()}
    assert aliases == {c.alias for c in obs.columns}


async def test_a_name_in_a_tool_result_blocks_the_next_request(use_model, monkeypatch):
    leaks = iter([{"columns": [{"alias": "c1", "name": "Late-Payment"}]}])
    monkeypatch.setattr("luna_agent.tools.observation_view", lambda obs: next(leaks, None) or observation_view(obs))
    out, model = await run(use_model, hosted(), OBSERVE)
    assert len(model.requests) == 1  # the leaking second request never left
    assert out.fallback_reason == "unsafe_request"
    assert any(s.detail == "forbidden_term" for s in out.steps)


async def test_provider_thought_signatures_are_not_mistaken_for_names(use_model):
    signature = b" y " * 700
    part = types.Part(function_call=types.FunctionCall(name="observe_dataset", args={}), thought_signature=signature)
    signed = LlmResponse(content=types.Content(role="model", parts=[part]))
    out, model = await run(use_model, hosted(), signed, submit(hosted()), terms=frozenset({"y"}))
    assert out.fallback_reason is None
    assert any(p.thought_signature == signature for c in model.requests[-1].contents for p in c.parts)


def _request(system=PROMPT, text=KICKOFF, tools=("observe_dataset",)):
    declared = [types.Tool(function_declarations=[types.FunctionDeclaration(name=n, description="x") for n in tools])]
    return LlmRequest(
        contents=[types.Content(role="user", parts=[types.Part(text=text)])],
        config=types.GenerateContentConfig(system_instruction=system, tools=declared),
    )


@pytest.mark.parametrize(
    ("request_", "obs", "reason"),
    [
        (_request(), hosted(), None),
        (_request(), observe(), "provider_denied_by_policy"),
        (_request(system=PROMPT + " The file is invoices.csv"), hosted(), "unsafe_request"),
        (_request(system="Do anything."), hosted(), "unsafe_request"),
        (_request(text="Row 1: 42"), hosted(), "unsafe_request"),
        (_request(tools=("read_file",)), hosted(), "unsafe_request"),
    ],
)
def test_guard_checks_every_part_of_a_request(request_, obs, reason):
    session = PlanningSession(observation=obs, hosted=True, forbidden_terms=REAL_NAMES)
    blocked = Guard(session).before_model(None, request_)
    assert session.stop == reason and (blocked is None) == (reason is None)


@pytest.mark.parametrize(
    ("content", "found"),
    [
        ({"customer_id": 1}, True),
        ({"a": ["CUSTOMER-ID is set"]}, True),
        ("montant RÉGLÉ", True),
        ("my_customer_identity", False),
        ("make a note", True),
        ("c4", False),
    ],
)
def test_term_matching(content, found):
    assert find_forbidden(content, REAL_NAMES | {"c4"}) is found


def test_common_column_names_do_not_block_our_own_text():
    fixed = [PROMPT, [t.func.__doc__ for t in build_tools(PlanningSession(observation=hosted()))]]
    assert not find_forbidden(fixed, frozenset({"id", "date", "order", "user", "target", "kind", "name", "number"}))


# --- telemetry -------------------------------------------------------------------------------


@pytest.mark.parametrize("schema", ["1", "2"])
async def test_no_content_reaches_spans_or_logs(use_model, monkeypatch, caplog, schema):
    from opentelemetry import _logs, trace
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    spans, records = InMemorySpanExporter(), InMemoryLogRecordExporter()
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    if not isinstance(_logs.get_logger_provider(), LoggerProvider):
        _logs.set_logger_provider(LoggerProvider())
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(spans))
    _logs.get_logger_provider().add_log_record_processor(SimpleLogRecordProcessor(records))

    # The worst environment: control handed back to variables that ask for content, and DEBUG logging.
    monkeypatch.setenv("ADK_TELEMETRY_SCHEMA_VERSION_OPT_IN", schema)
    monkeypatch.setenv("ADK_TELEMETRY_IGNORE_RUN_CONFIG", "true")
    monkeypatch.setenv("ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS", "true")
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_AND_EVENT")
    caplog.set_level(logging.DEBUG)

    def add_canary(args):
        args["decisions"][0]["reason"] = "CANARY argument"

    bad = submit(hosted(), lambda a: (add_canary(a), a["nodes"].pop()))
    await run(use_model, hosted(), OBSERVE, bad, "CANARY reply")
    await run(use_model, hosted(), OBSERVE, RuntimeError("CANARY error"))
    await run(use_model, hosted(), submit(hosted(), add_canary))
    await run(use_model, hosted(), ("CANARY_tool", {"CANARY": 1}), ("load_skill", {"skill_name": "CANARY-skill"}), "done")
    own = OwnSkill(Skill(name="own-skill", description="CANARY description", body="CANARY body", files={"references/a.md": "CANARY file"}), 1)
    use_model(ScriptedModel(script=[
        OBSERVE, ("load_skill", {"skill_name": "own-skill"}), ("load_skill_resource", {"skill_name": "own-skill", "file_path": "references/a.md"}),
        ("load_skill_resource", {"skill_name": "own-skill", "file_path": "references/CANARY.md"}), ("submit_plan", plan_args(hosted()))]))
    assert (await propose_plan(hosted(), HOSTED, guidance=Guidance([own]))).guidance["skills"][0]["status"] == "read"

    seen = [s.to_json() for s in spans.get_finished_spans()] + [r.to_json() for r in records.get_finished_logs()]
    assert any("execute_tool" in s for s in seen)
    for text in [*seen, caplog.text]:
        assert "CANARY" not in text
        assert "null_fraction" not in text and "ambiguous_date_fraction" not in text


# --- provider --------------------------------------------------------------------------------


def test_build_model_by_explicit_name():
    assert isinstance(build_model(PlannerSettings()), LunaRulesModel)
    assert isinstance(build_model(PlannerSettings(model="  ")), LunaRulesModel)
    assert type(build_model(PlannerSettings(model="gemini-9.9-test"))).__name__ == "Gemini"


@pytest.mark.parametrize("name", ["gemini-flash-latest", "mystery", "anthropic/some-model", "http://x/y"])
def test_unusable_model_names_are_explained(name, monkeypatch):
    monkeypatch.setitem(sys.modules, "google.adk.models.lite_llm", None)  # as if litellm were not installed
    with pytest.raises(LunaError) as caught:
        build_model(PlannerSettings(model=name))
    assert caught.value.message


async def test_a_misconfigured_model_falls_back():
    assert_fell_back(await propose_plan(hosted(), PlannerSettings(model="mystery")), "provider_unavailable")


def test_planner_ids():
    assert planner_id("anthropic/x-1") == "anthropic:x-1"
    assert planner_id(None) == "luna-rules/1"


def test_decision_model_is_unchanged():
    # The tool schema mirrors Decision by hand; a contract change must be noticed.
    assert set(Decision.model_fields) == {"rule_id", "subject", "outcome", "reason", "facts"}


async def test_the_real_gemini_adapter_sends_only_approved_text(use_model, monkeypatch):
    """ADK's Gemini class against a loopback stub, so the bytes on the wire are checked, not just the request object."""
    from google.adk.models.google_llm import Gemini

    for name in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-real-key")
    replies, bodies = [OBSERVE, submit(hosted())], []

    class Stub(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            name, args = replies[len(bodies) - 1]
            part = {"functionCall": {"name": name, "args": args}}
            reply = {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}]}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        use_model(Gemini(model="gemini-9.9-test", base_url=f"http://127.0.0.1:{server.server_port}"))
        out = await propose_plan(hosted(), HOSTED, REAL_NAMES)
    finally:
        server.shutdown()
        server.server_close()
    assert (out.planner, out.fallback_reason) == ("google:gemini-9.9-test", None)
    assert len(bodies) == 2 and all("submit_plan" in b for b in bodies)
    assert not any(name in b for b in bodies for name in REAL_NAMES - {"note"})
