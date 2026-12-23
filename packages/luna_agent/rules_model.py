"""The default planner: a local, deterministic model that plugs into ADK like any other.

It reads tool results from the request, applies the PLAN- rules and answers with the next tool
call. It keeps no state, needs no key and makes no network call.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from google.adk.models import BaseLlm, LlmCapabilities, LlmRequest, LlmResponse
from google.genai import types

from luna_domain.contracts import TaskType
from luna_domain.graph import Graph, GraphEdge, GraphNode, bootstrap_graph
from luna_domain.planning import ColumnFact, MemoryHint, PlannerObservation, PlanProposal
from luna_domain.receipts import Decision

from .evidence import data_contract, label_counts, training_block
from .rules import RULES

PLANNER_ID = "luna-rules/1"
MAX_FIELD_DECISIONS = 12  # per rule; the worst fields come first
MIN_SEGMENT_ROWS = 200
MIN_SEGMENT_VALUES = 5
MIN_GROUP = 10
FOREST_MIN_TRIALS = 4
FOREST_BASE_MB = 1024
FOREST_BYTES_PER_CELL = 128  # rough: encoded features, copied per fold
FULL_FOLD_ROWS = 100


def zero_usage() -> types.GenerateContentResponseUsageMetadata:
    return types.GenerateContentResponseUsageMetadata(prompt_token_count=0, candidates_token_count=0, total_token_count=0)


def _reply(*parts: types.Part) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=list(parts)), usage_metadata=zero_usage())


def relevant_skills(obs: PlannerObservation) -> list[str]:
    """The written procedures behind this plan. They document the rules below; they do not drive them."""
    if obs.phase == "replan":
        return ["replan-after-cleaning"]
    last = "prediction-readiness" if obs.has_prediction_contract else "descriptive-exploration"
    return ["grain-and-duplicates", "missing-values", last]


class LunaRulesModel(BaseLlm):
    model: str = PLANNER_ID

    @property
    def capabilities(self) -> LlmCapabilities:
        return LlmCapabilities(output_schema_and_tools=False)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        calls = self._next_calls(llm_request)
        if calls:
            yield _reply(*(types.Part(function_call=types.FunctionCall(name=n, args=a)) for n, a in calls))
        else:
            yield _reply(types.Part(text="Planning stopped."))

    @staticmethod
    def _next_calls(request: LlmRequest) -> list[tuple[str, dict[str, Any]]]:
        results = [
            p.function_response for c in request.contents for p in c.parts or [] if p.function_response
        ]
        if not results:
            return [("observe_dataset", {})]
        seen = next((r.response for r in results if r.name == "observe_dataset"), None)
        if seen is None:
            return []
        memories = seen.get("memory", {}).get("items", [])
        obs, last = PlannerObservation.model_validate(seen["observation"] | {"memories": memories}), results[-1]
        if last.name == "observe_dataset":
            return [("load_skill", {"skill_name": name}) for name in relevant_skills(obs)]
        plan = build_plan(obs).model_dump(mode="json", exclude_none=True)
        if last.name == "load_skill":
            return [("check_plan", {"nodes": plan["nodes"], "edges": plan["edges"]})]
        if last.name == "check_plan" and last.response.get("ok"):
            return [("submit_plan", plan)]
        return []


def build_plan(obs: PlannerObservation) -> PlanProposal:
    return _replan(obs) if obs.phase == "replan" else _initial(obs)


class _Draft:
    def __init__(self, obs: PlannerObservation, graph: Graph):
        self.obs, self.nodes, self.edges = obs, list(graph.nodes), list(graph.edges)
        self.decisions: list[Decision] = []

    def decide(self, rule: str, subject: str, outcome: str, reason: str | None = None, **facts: Any) -> None:
        facts = {k: v for k, v in facts.items() if v is not None}
        self.decisions.append(
            Decision(rule_id=rule, subject=subject, outcome=outcome, reason=reason or RULES[rule], facts=facts)
        )

    def decide_fields(self, rule: str, outcome: str, fact: str, columns: list[ColumnFact]) -> None:
        worst = sorted(columns, key=lambda c: (-getattr(c, fact), int(c.alias[1:])))
        for c in worst[:MAX_FIELD_DECISIONS]:
            self.decide(rule, c.alias, outcome, **{fact: round(getattr(c, fact), 4)})
        if rest := worst[MAX_FIELD_DECISIONS:]:
            self.decide(rule, "run", outcome, f"The same applies to {len(rest):,} more fields.", more_fields=len(rest))

    def add(self, kind: str, inputs: list[tuple[str, str]], **params: Any) -> None:
        """Add a stage named after its kind, fed by (source stage, port) pairs."""
        self.nodes.append(GraphNode(id=kind, kind=kind, params=params))
        for source, port in inputs:
            target_port = "evidence" if kind == "publish" else port
            self.edges.append(GraphEdge(source=source, source_port=port, target=kind, target_port=target_port))

    def has(self, kind: str) -> bool:
        return any(n.kind == kind for n in self.nodes)

    def proposal(self) -> PlanProposal:
        return PlanProposal(nodes=self.nodes, edges=self.edges, decisions=self.decisions)


def _initial(obs: PlannerObservation) -> PlanProposal:
    d = _Draft(obs, bootstrap_graph())
    d.decide("PLAN-001", "inspect", "kept", row_count=obs.row_count, columns=len(obs.columns))
    _clean(d)
    block = training_block(obs)
    _assess_missing(d, will_train=block is None)
    group = max(MIN_GROUP, obs.policy.min_group_size)
    d.add("explore", [("deduplicate", "table")], min_group_size=group)
    d.decide("PLAN-040", "explore", "included", min_group_size=group)
    _segment(d, group)
    _train(d, block)
    _publish(d)
    _remember(d)
    return d.proposal()


def _remember(d: _Draft) -> None:
    """Point out what earlier runs of a file like this showed. The stages and settings above stay exactly the same."""
    obs, fields, said = d.obs, {c.alias: c for c in d.obs.columns}, set()

    def tell(rule: str, subject: str, outcome: str, memory: MemoryHint) -> None:
        if (rule, subject) not in said:
            said.add((rule, subject))
            d.decide(rule, subject, outcome, memory=memory.id, earlier_runs=memory.runs)

    has_event_id = any(c.is_event_id for c in obs.columns)
    for memory in obs.memories:
        if memory.kind == "outcome" and memory.outcome == "not_qualified" and d.has("train"):
            tell("PLAN-114", "train", "worth knowing", memory)
        for hint in memory.fields:
            c = fields.get(hint.alias)
            if c is None:
                continue
            if memory.kind == "check" and memory.rule_id in ("LEAK-002", "LEAK-003") and c.declared_feature:
                tell("PLAN-111", c.alias, "check this field", memory)
            if memory.kind != "contract":
                continue
            if hint.kind == "event_id" and not has_event_id:
                tell("PLAN-110", c.alias, "declare it to merge repeats", memory)
            if hint.kind == "target" and not obs.has_prediction_contract:
                tell("PLAN-112", c.alias, "an objective is possible", memory)
            if hint.kind in ("day_first", "month_first") and c.ambiguous_date_fraction > 0 and not c.date_order_declared:
                tell("PLAN-113", c.alias, hint.kind.replace("_", " ") + " before", memory)


def _clean(d: _Draft) -> None:
    obs, contract = d.obs, data_contract(d.obs)
    d.add("standardize", [("inspect", "table")])
    d.decide("PLAN-010", "standardize", "included")
    ambiguous = [c for c in obs.columns if c.ambiguous_date_fraction > 0]
    d.decide_fields("PLAN-011", "kept flagged", "ambiguous_date_fraction", [c for c in ambiguous if not c.date_order_declared])
    d.decide_fields("PLAN-012", "read as declared", "ambiguous_date_fraction", [c for c in ambiguous if c.date_order_declared])

    key = contract.event_id_column
    order = contract.order_column if key else None
    d.add("deduplicate", [("standardize", "table")], key=key, order_by=order)
    if key is None:
        d.decide("PLAN-021", "deduplicate", "counted only")
        return
    d.decide("PLAN-020", "deduplicate", "included", duplicate_event_rows=obs.duplicate_event_rows)
    if order is None:
        d.decide("PLAN-022", "deduplicate", "first repeat kept")
    if obs.conflicting_event_rows:
        d.decide("PLAN-023", "deduplicate", "held back", conflicting_event_rows=obs.conflicting_event_rows)


def _assess_missing(d: _Draft, will_train: bool) -> None:
    limit = d.obs.policy.max_missing_fraction
    # Only model fields justify a pause; a descriptive run reports the gaps and continues.
    d.add("missing", [("deduplicate", "table")], max_missing_fraction=limit, on_exceed="review" if will_train else "warn")
    d.decide("PLAN-030", "missing", "included", max_missing_fraction=limit)
    if will_train:
        gaps = [c for c in d.obs.columns if c.declared_feature and c.null_fraction > limit]
        d.decide_fields("PLAN-031", "may need review", "null_fraction", gaps)


def _segment_fields(obs: PlannerObservation) -> list[ColumnFact]:
    return [
        c for c in obs.columns
        if c.logical_type in ("number", "integer") and c.sensitivity != "sensitive"
        and not (c.is_target or c.is_event_id or c.is_order or c.is_group or c.is_prediction_time)
        and c.distinct_count >= MIN_SEGMENT_VALUES and c.null_fraction <= obs.policy.max_missing_fraction
    ]


def _segment(d: _Draft, group: int) -> None:
    fields = len(_segment_fields(d.obs))
    if d.obs.has_prediction_contract:
        d.decide("PLAN-051", "segment", "left out")
    elif fields < 2:
        d.decide("PLAN-052", "segment", "left out", usable_fields=fields)
    elif d.obs.row_count < MIN_SEGMENT_ROWS:
        d.decide("PLAN-053", "segment", "left out", row_count=d.obs.row_count, needed_rows=MIN_SEGMENT_ROWS)
    else:
        d.add("segment", [("deduplicate", "table")], min_group_size=group)
        d.decide("PLAN-050", "segment", "included", usable_fields=fields, row_count=d.obs.row_count)


def _train(d: _Draft, block: Any) -> None:
    obs = d.obs
    if block:
        d.decide(block.rule_id, "train", "left out", block.reason, **block.facts)
        d.decide("PLAN-082", "export", "left out")
        return
    counts = label_counts(obs)
    features = sum(c.declared_feature and not c.is_target for c in obs.columns)
    d.decide("PLAN-060", "train", "included", **counts, features=features)
    d.decide("PLAN-070", "train", "time holdout")

    forest_mb = FOREST_BASE_MB + obs.row_count * features * FOREST_BYTES_PER_CELL // 1_000_000
    fits = obs.budget.max_trials >= FOREST_MIN_TRIALS and forest_mb <= obs.budget.max_memory_mb
    d.decide("PLAN-072" if fits else "PLAN-073", "train", "two candidates" if fits else "linear only",
             max_trials=obs.budget.max_trials, max_memory_mb=obs.budget.max_memory_mb, estimated_memory_mb=forest_mb)
    support = counts["labeled_rows"] if obs.task is TaskType.REGRESSION else counts["minority_rows"]
    folds = 5 if (support or 0) >= FULL_FOLD_ROWS else 3
    if folds < 5:
        d.decide("PLAN-074", "train", "three folds", **counts)
    d.add("train", [("missing", "table")], candidates=["linear", "forest"] if fits else ["linear"], split="time", folds=folds)
    if obs.policy.allow_model_export:
        d.add("export", [("train", "model")])
        d.decide("PLAN-080", "export", "included")
    else:
        d.decide("PLAN-081", "export", "left out")


def _publish(d: _Draft) -> None:
    allowed = d.obs.policy.allow_cleaned_export
    sources = [("profile", "profile"), ("missing", "table"), ("explore", "insights"),
               ("segment", "segments"), ("train", "model"), ("export", "bundle")]
    d.add("publish", [s for s in sources if d.has(s[0])], include_cleaned_dataset=allowed)
    d.decide("PLAN-090", "publish", "included")
    if not allowed:
        d.decide("PLAN-091", "publish", "cleaned data withheld")


def _replan(obs: PlannerObservation) -> PlanProposal:
    """Drop unfinished model stages when the evidence no longer supports them; otherwise change nothing."""
    graph = obs.current_graph
    if graph is None:
        raise ValueError("a replan needs the current graph")
    finished = set(obs.finished_nodes)
    d = _Draft(obs, graph)
    training = [n for n in graph.nodes if n.kind == "train"]
    block = training_block(obs)
    if not block or not training or any(n.id in finished for n in training):
        d.decide("PLAN-100", "run", "unchanged")
        return d.proposal()

    dropped = {n.id for n in graph.nodes if n.kind in ("train", "export")}
    d.nodes = [n for n in graph.nodes if n.id not in dropped]
    d.edges = [e for e in graph.edges if not {e.source, e.target} & dropped]
    d.decide("PLAN-101", "run", "model stages removed", **block.facts)
    d.decide(block.rule_id, "train", "removed", block.reason, **block.facts)
    if any(n.kind == "export" for n in graph.nodes):
        d.decide("PLAN-082", "export", "removed")
    # A report fed only by the model still needs something to report.
    publish = next((n.id for n in d.nodes if n.kind == "publish"), None)
    profile = next((n.id for n in d.nodes if n.kind == "profile"), None)
    if publish and profile and not any(e.target == publish for e in d.edges):
        d.edges.append(GraphEdge(source=profile, source_port="profile", target=publish, target_port="evidence"))
    return d.proposal()
