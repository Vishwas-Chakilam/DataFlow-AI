"""Print a plan for a synthetic dataset: `python -m luna_agent.demo [--no-contract]`. Uses local rules only."""

from __future__ import annotations

import asyncio
import sys

from luna_domain.contracts import Budget, Policy
from luna_domain.planning import ColumnFact, PlannerObservation, PlanOutcome

from .planner import PlannerSettings, propose_plan


def sample_observation(with_contract: bool = True) -> PlannerObservation:
    """Shaped like the synthetic invoice fixture."""

    def fact(number: int, kind: str, distinct: int, nulls: float = 0.0, **flags: object) -> ColumnFact:
        return ColumnFact(alias=f"c{number}", logical_type=kind, null_fraction=nulls, distinct_count=distinct,
                          distinct_fraction=round(distinct / 2529, 4), **flags)

    on = {"declared_feature": True} if with_contract else {}
    return PlannerObservation(
        row_count=2529, has_prediction_contract=with_contract, task="binary" if with_contract else None,
        labeled_rows=2300 if with_contract else None, minority_rows=600 if with_contract else None,
        duplicate_event_rows=120, conflicting_event_rows=18, policy=Policy(), budget=Budget(),
        columns=[
            fact(1, "identifier", 2400, is_event_id=True),
            fact(2, "datetime", 2400, is_order=True),
            fact(3, "identifier", 300, is_group=with_contract),
            fact(4, "category", 4, **on),
            fact(5, "date", 600, ambiguous_date_fraction=0.12, date_order_declared=True, is_prediction_time=with_contract, **on),
            fact(6, "date", 600, ambiguous_date_fraction=0.08),
            fact(7, "number", 2200, nulls=0.07, **on),
            fact(8, "integer", 9, **on),
            fact(9, "boolean", 2, nulls=0.09, is_target=with_contract),
        ],
    )


def render(outcome: PlanOutcome) -> str:
    graph = outcome.graph
    lines = [f"Planner: {outcome.planner}", f"Digest: {graph.digest()}", "", "Stages"]
    for node in graph.nodes:
        sources = ", ".join(e.source for e in graph.edges if e.target == node.id) or "source file"
        lines.append(f"  {node.id:<12} from {sources}")
    lines += ["", "Decisions"]
    lines += [f"  {d.rule_id}  {d.subject:<12} {d.outcome}: {d.reason}" for d in outcome.decisions]
    lines += ["", "Agent steps"]
    lines += [f"  {s.index}. {s.tool}: {s.outcome} {s.detail}".rstrip() for s in outcome.steps]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    observation = sample_observation("--no-contract" not in sys.argv[1:])
    print(render(asyncio.run(propose_plan(observation, PlannerSettings()))))
