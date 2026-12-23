"""What an organization adds to planning: its own skills and the presets of its plugins.

Skills are advice for a hosted model, with less authority than the prompt and none over the checks. Presets are applied
here, after a plan is accepted, and only while the plan still passes every check. Neither can declare a contract or
grant a permission.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from luna_domain.graph import Graph
from luna_domain.planning import PlannerObservation
from luna_domain.plugin_format import Preset
from luna_domain.receipts import Decision
from luna_domain.skill_format import Skill

from .rules import RULES
from .rules_model import _Draft

MAX_OWN_SKILLS = 10  # switched on at once
MIN_GROUP = 10
# Luna's explanation of a stage as it reads once a plugin changed the option it was about: (rule, option, value or None for any) -> (outcome or None, reason)
RESTATED: dict[tuple[str, str, Any], tuple[str | None, str]] = {
    ("PLAN-030", "max_missing_fraction", None): (None, "Gaps are flagged by cause and checked against the limit a plugin sets; observed values are kept."),
    ("PLAN-022", "survivor", "last"): ("last repeat kept", "No order field is declared, so the last repeat in the file is kept, as a plugin asks."),
    ("PLAN-023", "on_conflict", "review"): ("waits for review", "Records that share an event ID but disagree are held back, and later stages wait for a review, as a plugin asks."),
}
OVER_LIMIT = "This field is missing more often than the plugin's limit allows, so stages that depend on it may wait for review."


@dataclass(frozen=True)
class OwnSkill:
    skill: Skill
    version: int


@dataclass
class Guidance:
    skills: list[OwnSkill] = field(default_factory=list)
    presets: list[tuple[str, Preset]] = field(default_factory=list)  # (plugin name, preset)
    aliases: dict[str, str] = field(default_factory=dict)  # column name -> alias in this run

    def pack(self) -> dict[str, Any]:
        """As plain values, for the service that holds the connected model."""
        return {"skills": [[s.version, asdict(s.skill)] for s in self.skills], "presets": [[n, p.model_dump(mode="json")] for n, p in self.presets], "aliases": self.aliases}

    @classmethod
    def unpack(cls, given: dict[str, Any]) -> Guidance:
        return cls([OwnSkill(Skill(**s), v) for v, s in given["skills"]], [(n, Preset.model_validate(p)) for n, p in given["presets"]], given["aliases"])


def texts(skill: Skill) -> list[str]:
    return [skill.name, skill.description, skill.body, *skill.files, *skill.files.values()]


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def with_aliases(skill: Skill, aliases: dict[str, str]) -> Skill:
    """Write `column` in backticks as this run's alias, so a skill may talk about a field the model knows by alias only."""
    known = {_norm(name): alias for name, alias in aliases.items()}

    def swap(text: str) -> str:
        return re.sub(r"`([^`\n]{1,200})`", lambda m: f"`{known.get(_norm(m[1]), m[1])}`", text)

    return replace(skill, description=swap(skill.description), body=swap(skill.body), files={p: swap(t) for p, t in skill.files.items()})


def _limited(obs: PlannerObservation, preset: Preset, now: Any) -> Any:
    """The preset within today's policy and this plan. None when nothing of it is left."""
    policy, value = obs.policy, preset.value
    match preset.option:
        case "max_missing_fraction":
            return min(value, policy.max_missing_fraction)
        case "min_group_size":
            return max(value, policy.min_group_size, MIN_GROUP)
        case "include_cleaned_dataset":
            return bool(value and policy.allow_cleaned_export)
        case "candidates":  # Luna already left out what does not fit the budget
            return [c for c in now or [] if c in value] or None
    return value


def _restated(obs: PlannerObservation, graph: Graph, decisions: list[Decision], stages: set[str], option: str, value: Any) -> list[Decision]:
    """What was said about these stages before a plugin changed one of their options, made true again."""
    said = []
    for d in decisions:
        if (option == "max_missing_fraction" and d.rule_id == "PLAN-031") or (option == "candidates" and d.rule_id == "PLAN-072" and len(value) < 2):
            continue  # worked out again below, or no longer the case
        if d.subject in stages and option in d.facts:
            d = d.model_copy(update={"facts": d.facts | {option: value}})
        outcome, reason = RESTATED.get((d.rule_id, option, None)) or RESTATED.get((d.rule_id, option, value if isinstance(value, str) else None)) or (None, d.reason)
        said.append(d.model_copy(update={"outcome": outcome or d.outcome, "reason": reason}))
    if option == "max_missing_fraction" and any(graph.node(s).params.get("on_exceed") == "review" for s in stages):
        draft = _Draft(obs, graph)
        draft.decide_fields("PLAN-031", "may need review", "null_fraction", [c for c in obs.columns if c.declared_feature and c.null_fraction > value])
        said += [d.model_copy(update={"reason": OVER_LIMIT}) if d.subject != "run" else d for d in draft.decisions]
    return said


def keep_presets(
    obs: PlannerObservation, graph: Graph, decisions: list[Decision], presets: list[tuple[str, Preset]], accepts: Any,
) -> tuple[Graph, list[Decision], list[dict[str, str]]]:
    """A revised plan keeps what plugins set in the first one, whatever a model made of those options. Nothing is said when they are untouched."""
    assert obs.current_graph
    added, used = [], []
    for plugin, preset in presets:
        before = next((n.params for n in obs.current_graph.nodes if n.kind == preset.stage), None)
        undone = [n.id for n in graph.nodes if n.kind == preset.stage and before and n.params.get(preset.option) != before.get(preset.option)]
        if not undone:
            continue
        value = before[preset.option]
        restored = graph.model_copy(update={"nodes": [n.model_copy(update={"params": n.params | {preset.option: value}}) if n.id in undone else n for n in graph.nodes]})
        fits = not accepts(restored)
        used.append({"plugin": plugin, "stage": preset.stage, "option": preset.option, "status": "kept" if fits else "dropped"})
        if fits:
            graph = restored
            decisions = _restated(obs, graph, decisions, set(undone), preset.option, value)
            shown = ", ".join(value) if isinstance(value, list) else value
            added += [Decision(rule_id="PLAN-120", subject=node, outcome="kept as a plugin set it", reason=RULES["PLAN-120"],
                               facts={"option": preset.option, "value": shown, "plugin": plugin}) for node in undone]
    return graph, [*decisions, *added], used


def apply_presets(
    obs: PlannerObservation, graph: Graph, decisions: list[Decision], presets: list[tuple[str, Preset]], accepts: Any,
) -> tuple[Graph, list[Decision], list[dict[str, str]]]:
    """Set each option on the stages of an accepted first plan. One that would break a check is dropped, not the plan.

    `accepts(graph)` runs the same checks a submitted plan goes through and returns the codes of what failed.
    """
    added, used = [], []
    for plugin, preset in presets:
        targets = {n.id for n in graph.nodes if n.kind == preset.stage} - set(obs.finished_nodes)
        status, changed, final = "stage_not_planned", graph, None
        if targets:
            now = next(n.params.get(preset.option) for n in graph.nodes if n.id in targets)
            final = _limited(obs, preset, now)
            changed = graph.model_copy(update={"nodes": [
                n.model_copy(update={"params": n.params | {preset.option: final}}) if n.id in targets else n for n in graph.nodes]})
            status = "dropped" if final is None or accepts(changed) else "applied" if final == preset.value else "limited"
        used.append({"plugin": plugin, "stage": preset.stage, "option": preset.option, "status": status})
        if status in ("applied", "limited"):
            graph = changed
            decisions = _restated(obs, graph, decisions, targets, preset.option, final)
            shown = ", ".join(final) if isinstance(final, list) else final
            added += [Decision(rule_id="PLAN-120", subject=node, outcome="set by a plugin" if status == "applied" else "set by a plugin, within policy",
                               reason=RULES["PLAN-120"], facts={"option": preset.option, "value": shown, "plugin": plugin}) for node in sorted(targets)]
    return graph, [*decisions, *added], used
