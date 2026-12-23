"""Chooses the model behind the planner. Local rules unless a hosted model is configured."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Protocol

from google.adk.models import BaseLlm

from luna_domain.errors import ErrorCode, LunaError

from .rules_model import PLANNER_ID, LunaRulesModel

PROMPT_VERSION = "planner/3"
PROMPT = (Path(__file__).parent / "prompts" / "planner_v3.md").read_text(encoding="utf-8")

_GEMINI = re.compile(r"gemini-\d[a-z0-9.-]*")
_LITELLM = re.compile(r"(?:anthropic|openai)/[A-Za-z0-9][A-Za-z0-9._-]*")


class ModelSettings(Protocol):
    model: str | None


def build_model(settings: ModelSettings) -> BaseLlm:
    """Build the configured model. API keys stay in the environment, where ADK reads them."""
    if getattr(settings, "connected", None):
        return settings.connected  # type: ignore[attr-defined]
    name = settings.model
    if name is None:
        return LunaRulesModel()
    if "latest" in name:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Name an exact planner model version, not “latest”.")
    if _GEMINI.fullmatch(name):
        from google.adk.models.google_llm import Gemini

        return Gemini(model=name)
    if _LITELLM.fullmatch(name):
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # otherwise fetched on import
        try:
            from google.adk.models.lite_llm import LiteLlm
        except ImportError as exc:
            raise LunaError(
                ErrorCode.VALIDATION_FAILED, "This planner model needs the litellm package, which is not installed."
            ) from exc
        return LiteLlm(model=name)
    raise LunaError(
        ErrorCode.VALIDATION_FAILED,
        "Unsupported planner model. Use a Gemini model name, “anthropic/<model>” or “openai/<model>”.",
    )


def planner_id(name: str | None) -> str:
    """`luna-rules/1`, or `provider:model` for a hosted model."""
    if name is None:
        return PLANNER_ID
    return name.replace("/", ":", 1) if "/" in name else f"google:{name}"
