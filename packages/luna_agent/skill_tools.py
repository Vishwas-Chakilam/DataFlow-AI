"""Planning skills: short written procedures the planner reads through ADK's own `load_skill` tool.

A skill is advice in text. It cannot run anything, add a stage or change a check: every plan
still has to pass `submit_plan`. The built-in skills are part of the prompt; bump PROMPT_VERSION when
one changes meaning. An organization's own skills are offered beside them, in a tool result, never in the prompt.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache
from importlib import resources

from google.adk.models import LlmRequest
from google.adk.skills import Frontmatter, Resources, Skill, load_skill_from_markdown
from google.adk.tools import ToolContext
from google.adk.tools.skill_toolset import SkillDiscoveryMode, SkillToolset

from luna_domain import skill_format

LOAD_SKILL, LOAD_RESOURCE = "load_skill", "load_skill_resource"


@lru_cache(maxsize=1)
def load_skills() -> dict[str, Skill]:
    """Every packaged skill by name. Raises if one is malformed or misnamed."""
    found: dict[str, Skill] = {}
    for folder in sorted((resources.files("luna_agent") / "skills").iterdir(), key=lambda f: f.name):
        manifest = folder / "SKILL.md"
        if manifest.is_file():
            text = manifest.read_text(encoding="utf-8")
            skill_format.parse(text, folder=folder.name)  # the same rules as for an organization's own skills
            found[folder.name] = load_skill_from_markdown(text)
    return found


def skill_catalog() -> str:
    lines = [f"- `{s.name}`: {s.description}" for s in load_skills().values()]
    return "\n".join(["Planning skills you can read with `load_skill`:", *lines])


def _for_adk(skill: skill_format.Skill) -> Skill:
    """Text only. ADK acts on some metadata and writes descriptions to spans, so neither is passed on."""
    files = {folder: {p.removeprefix(f"{folder}/"): t for p, t in skill.files.items() if p.startswith(f"{folder}/")} for folder in ("references", "assets")}
    return Skill(frontmatter=Frontmatter(name=skill.name, description="Guidance written by an organization."),
                 instructions=skill.body, resources=Resources(references=files["references"], assets=files["assets"]))


class PlannerSkills(SkillToolset):
    """ADK's skill toolset, limited to reading instructions and the text files of an organization's own skills."""

    def __init__(self, own: Sequence[skill_format.Skill] = ()) -> None:
        super().__init__(
            skills=[*load_skills().values(), *map(_for_adk, own)], discovery_mode=SkillDiscoveryMode.EAGER,
            tool_filter=[LOAD_SKILL, *([LOAD_RESOURCE] if any(s.files for s in own) else [])],
        )

    async def process_llm_request(self, *, tool_context: ToolContext, llm_request: LlmRequest) -> None:
        # ADK's stock guidance describes scripts we do not offer, and says never to answer through a tool,
        # which is exactly how a plan is submitted.
        llm_request.append_instructions([skill_catalog()])
