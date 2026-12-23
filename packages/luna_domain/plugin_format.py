"""Plugins: one small manifest that bundles a skill, preset options and an optional workflow. Data only, never code.

An uploaded file is read as plain values and checked against the strict models here. A field these models do not know,
such as a command, a script or an address, is refused, so there is nothing in a plugin that could be executed.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from . import skill_format
from .contracts import Strict
from .errors import ErrorCode, LunaError
from .graph import REGISTRY, Graph
from .safe_yaml import UnsafeYaml, load

FORMAT = "luna-plugin/1"
MAX_MANIFEST_BYTES = 256 * 1024

# Options a plugin may set. None names a column, and none switches off a check. +1: a plugin may only raise it above
# the built-in value, -1: only lower it, 0: any value the stage accepts. The policy still applies when a run is planned.
OPTIONS: dict[tuple[str, str], int] = {
    ("deduplicate", "survivor"): 0, ("deduplicate", "on_conflict"): 0, ("missing", "max_missing_fraction"): -1,
    ("explore", "max_charts"): 0, ("explore", "min_group_size"): +1, ("segment", "max_clusters"): 0, ("segment", "min_group_size"): +1,
    ("train", "candidates"): 0, ("train", "holdout_fraction"): 0, ("train", "promotion_margin"): +1, ("export", "tolerance"): -1,
    ("publish", "include_cleaned_dataset"): 0,
}


class Preset(Strict):
    stage: str
    option: str
    value: Any

    @model_validator(mode="after")
    def _allowed(self) -> Preset:
        sign = OPTIONS.get((self.stage, self.option))
        if sign is None:
            raise ValueError("a plugin cannot set this option")
        model = REGISTRY[self.stage].params_model
        try:
            self.value = model.model_validate({self.option: self.value}, strict=True).model_dump(mode="json")[self.option]
        except ValidationError as exc:
            raise ValueError(f"this value is not allowed: {exc.errors()[0]['msg']}") from None
        default = model().model_dump(mode="json")[self.option]
        if sign and sign * self.value < sign * default:
            raise ValueError(f"a plugin can only make this stricter than the built-in {default}")
        return self


class PluginWorkflow(Strict):
    name: str = Field(min_length=1, max_length=120)
    graph: Graph


class Plugin(Strict):
    format: Literal["luna-plugin/1"]
    name: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=20, pattern=r"^[0-9A-Za-z.+-]+$")
    description: str = Field(min_length=1, max_length=500)
    publisher: str | None = Field(None, max_length=120)
    skill: str | None = Field(None, description="A complete SKILL.md")
    skill_files: dict[str, str] = Field(default_factory=dict, description="Text files in references/ and assets/")
    presets: list[Preset] = Field(default_factory=list, max_length=len(OPTIONS))
    workflow: PluginWorkflow | None = None

    @field_validator("name")
    @classmethod
    def _slug(cls, name: str) -> str:
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
            raise ValueError("use only a-z, 0-9 and single hyphens")
        return name

    @model_validator(mode="after")
    def _useful(self) -> Plugin:
        if not (self.skill or self.presets or self.workflow):
            raise ValueError("add a skill, a preset or a workflow")
        if self.skill_files and not self.skill:
            raise ValueError("skill_files needs a skill")
        if len({(p.stage, p.option) for p in self.presets}) != len(self.presets):
            raise ValueError("an option is set twice")
        return self

    def parsed_skill(self) -> skill_format.Skill | None:
        return skill_format.parse(self.skill, files=self.skill_files) if self.skill else None


def _refuse(problems: list[dict[str, str]]) -> LunaError:
    first = problems[0]
    where = f"{first['field']}: " if first["field"] else ""
    return LunaError(ErrorCode.VALIDATION_FAILED, f"This plugin was not accepted. {where}{first['message']}", details={"fields": problems})


def parse(data: bytes) -> Plugin:
    """Read a manifest in YAML or JSON. Every problem is reported, and unknown fields are refused."""
    if len(data) > MAX_MANIFEST_BYTES:
        raise _refuse([{"field": "", "message": f"The file is larger than {MAX_MANIFEST_BYTES // 1024} KB."}])
    try:
        given = load(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise _refuse([{"field": "", "message": "The file is not text. Upload the manifest itself, not a zip or a program."}]) from None
    except UnsafeYaml as exc:
        raise _refuse([{"field": "", "message": str(exc)}]) from None
    if not isinstance(given, dict):
        raise _refuse([{"field": "", "message": f"The file must hold a list of fields that starts with “format: {FORMAT}”."}])
    if found := [str(k) for k, v in given.items() if skill_format.hidden(k) or skill_format.hidden(v)]:  # after decoding, so no escape can carry one in
        raise _refuse([{"field": f if f in Plugin.model_fields else "", "message": "This contains hidden characters. Type it again as plain text."} for f in found[:20]])
    try:
        plugin = Plugin.model_validate(given)
    except (ValidationError, RecursionError) as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False) if isinstance(exc, ValidationError) else []
        raise _refuse([{"field": ".".join(map(str, e["loc"]))[:120], "message": _plain(e)} for e in errors[:20]]
                      or [{"field": "", "message": "This is nested too deeply."}]) from None
    plugin.parsed_skill()  # raises with its own list of problems
    return plugin


def _plain(error: Any) -> str:
    if error["type"] == "extra_forbidden":
        return "This field is not part of a plugin. Plugins hold text and options only; code is not accepted."
    if error["type"] == "missing":
        return "This field is required."
    message = str(error["msg"]).removeprefix("Value error, ")
    return message[:1].upper() + message[1:] + ("" if message.endswith(".") else ".")


def render(plugin: Plugin) -> str:
    """The manifest as YAML. Reading it back gives the same plugin."""
    body = plugin.model_dump(mode="json", exclude_none=True)
    return yaml.safe_dump({k: v for k, v in body.items() if v not in ([], {})}, sort_keys=False, allow_unicode=True, width=10_000)


def digest_text(plugin: Plugin) -> str:
    return json.dumps(plugin.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


STARTER = """format: luna-plugin/1
name: careful-monthly-report
version: "1.0"
description: Stricter defaults for our monthly report.
presets:
  - {stage: missing, option: max_missing_fraction, value: 0.2}
  - {stage: deduplicate, option: on_conflict, value: review}
  - {stage: explore, option: min_group_size, value: 25}
skill: |
  ---
  name: monthly-report
  description: How we read the monthly report. Use when a file has one row per booking.
  ---

  ## Steps

  1. Keep corrections. A negative total cancels an earlier row.
  2. Hold back records that disagree and ask for a review.

  ## Gotchas

  - The last week of a month is often incomplete.

  ## Check before you finish

  - Every stage has a reason.
"""
