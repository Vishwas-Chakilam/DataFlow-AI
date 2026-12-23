"""Keeps prompts, tool arguments and results out of ADK spans and logs.

ADK resolves content capture from RunConfig, unless ADK_TELEMETRY_IGNORE_RUN_CONFIG hands control
back to environment variables, one of which defaults to capturing. Both are pinned here. Error text
is recorded whatever the setting, so models and tools never let an exception escape (see guard.py
and tools.py).
"""

from __future__ import annotations

import logging
import os

from google.adk.telemetry.context import ContentCapturingMode, TelemetryConfig

from luna_domain.errors import ErrorCode, LunaError

_ENVIRONMENT = {
    "ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS": "false",
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "NO_CONTENT",
}
# These write whole requests and responses at DEBUG.
_LOGGERS = ("google_adk", "google_adk.google.adk.models.google_llm", "google_adk.google.adk.models.lite_llm",
            "google_genai", "LiteLLM")


def metadata_only() -> TelemetryConfig:
    os.environ.update(_ENVIRONMENT)
    for name in _LOGGERS:
        log = logging.getLogger(name)
        log.setLevel(max(log.level, logging.WARNING))
    config = TelemetryConfig(capture_message_content=ContentCapturingMode.NO_CONTENT)
    if (config.should_add_content_to_logs or config.should_add_content_to_legacy_spans
            or config.should_add_content_to_experimental_spans):
        raise LunaError(ErrorCode.INTERNAL, "Planner telemetry could not be limited to metadata.")
    return config
