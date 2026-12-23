"""What the observation supports. Shared by the rules model and by plan acceptance."""

from __future__ import annotations

from typing import Any, NamedTuple

from luna_domain.contracts import DataContract, PredictionContract, TaskType
from luna_domain.graph import REGISTRY, CompileContext
from luna_domain.planning import PlannerObservation

LABEL_FACTS = ("labeled_rows", "minority_rows")


class Block(NamedTuple):
    """Why training is not planned."""

    rule_id: str
    reason: str | None  # None: the rule's own sentence is enough
    facts: dict[str, Any]


def _flagged(obs: PlannerObservation, flag: str) -> str | None:
    return next((c.alias for c in obs.columns if getattr(c, flag)), None)


def data_contract(obs: PlannerObservation) -> DataContract:
    # The declared day/month order itself is not observed, only that one exists.
    return DataContract(event_id_column=_flagged(obs, "is_event_id"), order_column=_flagged(obs, "is_order"))


def prediction_contract(obs: PlannerObservation) -> PredictionContract | None:
    """The aliased contract, or None when there is none or its fields are not in the dataset."""
    target, time = _flagged(obs, "is_target"), _flagged(obs, "is_prediction_time")
    features = [c.alias for c in obs.columns if c.declared_feature and not c.is_target]
    if not (obs.has_prediction_contract and target and time and features):
        return None
    return PredictionContract(
        task=obs.task or TaskType.BINARY, prediction_unit="one row", target_column=target, positive_label="positive",
        prediction_time_column=time, feature_columns=features, group_column=_flagged(obs, "is_group"),
    )


def compile_context(obs: PlannerObservation) -> CompileContext:
    return CompileContext(
        policy=obs.policy, budget=obs.budget, data_contract=data_contract(obs),
        prediction_contract=prediction_contract(obs), columns=[c.alias for c in obs.columns],
    )


def label_counts(obs: PlannerObservation) -> dict[str, int | None]:
    """Labeled and minority rows; a finished missing-value stage overrides the profile."""
    counts: dict[str, int | None] = {"labeled_rows": obs.labeled_rows, "minority_rows": obs.minority_rows}
    for node in obs.current_graph.nodes if obs.current_graph else []:
        if node.kind == "missing":
            facts = obs.stage_facts.get(node.id, {})
            counts |= {k: int(facts[k]) for k in LABEL_FACTS if isinstance(facts.get(k), int | float)}
    return counts


def training_block(obs: PlannerObservation) -> Block | None:
    """The first reason training cannot be planned, or None when it can."""
    policy, memory = obs.policy, REGISTRY["train"].memory_mb
    if not obs.has_prediction_contract:
        return Block("PLAN-061", None, {})
    if prediction_contract(obs) is None:
        return Block("PLAN-066", None, {})
    if not policy.allow_training:
        return Block("PLAN-064", None, {})
    if obs.budget.max_memory_mb < memory:
        return Block("PLAN-065", None, {"needed_memory_mb": memory, "max_memory_mb": obs.budget.max_memory_mb})
    if obs.undeclared_outcome_rows:  # say this before "too few rows", which would hide the fix
        return Block("PLAN-068", None, {"undeclared_outcome_rows": obs.undeclared_outcome_rows})
    checks = [("PLAN-062", "labeled_rows", "min_labeled_rows", "labeled rows")]
    if obs.task is not TaskType.REGRESSION:
        checks.append(("PLAN-063", "minority_rows", "min_minority_rows", "rows with the rarer outcome"))
    counts = label_counts(obs)
    for rule_id, fact, limit, label in checks:
        found, needed = counts[fact], getattr(policy, limit)
        if found is None:
            if obs.phase == "initial":
                return Block("PLAN-067", None, {})
        elif found < needed:
            return Block(rule_id, f"Training needs at least {needed:,} {label}; this dataset has {found:,}.",
                         {fact: found, limit: needed})
    return None


def measured_facts(obs: PlannerObservation, subject: str) -> dict[str, Any]:
    """Every fact the server can vouch for about a subject, by name."""
    facts: dict[str, Any] = {
        "row_count": obs.row_count, "columns": len(obs.columns), "duplicate_event_rows": obs.duplicate_event_rows,
        "conflicting_event_rows": obs.conflicting_event_rows,
        "undeclared_outcome_rows": obs.undeclared_outcome_rows, **label_counts(obs),
        **obs.policy.model_dump(exclude={"version", "max_budget"}), **obs.budget.model_dump(),
    }
    column = next((c for c in obs.columns if c.alias == subject), None)
    if column:
        facts |= column.model_dump(exclude={"alias"})
    return {k: v for k, v in facts.items() if v is not None}
