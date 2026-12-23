"""What the model is told: the fixed prompt, what the person is looking at, and the conversation so far."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.genai import types

from luna_domain.assistant import reference, tokens_in
from luna_platform.db import Row
from luna_platform.identity import EDIT, Principal

PROMPT = (Path(__file__).parent / "prompts" / "luna_v1.md").read_text(encoding="utf-8")
HISTORY_TOKENS, SHORTENED_TOKENS, SHORT = 4_000, 800, 220
NAMES = {"dataset": "data", "run": "run", "workflow": "workflow"}


def _names(messages: list[Row]) -> list[dict[str, str]]:
    """The things earlier answers used, so that “it” and “that run” can be understood."""
    found: dict[str, str] = {}
    for message in messages:
        for source in message["sources"]:
            if source["kind"] in NAMES:
                found[reference(NAMES[source["kind"]], source["id"])] = source["label"]  # type: ignore[arg-type]
    return [{"name": k, "is": v} for k, v in list(found.items())[-8:]]


def instruction(person: Principal, focus: Row, earlier: list[Row], project: str) -> str:
    known: dict[str, Any] = {"today": f"{datetime.now(UTC):%Y-%m-%d}", "project": project}
    looking = [reference(kind, focus[key]) for key, kind in (("run_id", "run"), ("dataset_version_id", "data")) if focus.get(key)]  # type: ignore[arg-type]
    if looking:
        known["the person is looking at"] = looking
    if used := _names(earlier):
        known["used earlier in this conversation"] = used
    if person.role not in EDIT:
        known["the person's access"] = "They can read results, but cannot start or change anything."
    return f"{PROMPT}\nInformation about this conversation:\n{json.dumps(known, ensure_ascii=False)}"


def history(messages: list[Row]) -> list[types.Content]:
    """Recent messages in full, older ones shortened, within a fixed number of tokens."""
    recent: list[types.Content] = []
    spent, older = 0, []
    for message in reversed(messages):
        text = message["content"].strip()
        if not text:
            continue
        cost = tokens_in(text)
        if older or spent + cost > HISTORY_TOKENS:
            older.append(message)
            continue
        spent += cost
        recent.append(types.Content(role="user" if message["author"] == "person" else "model", parts=[types.Part(text=text)]))
    recent.reverse()
    lines, spent = [], 0
    for message in older:
        line = f"{'Person' if message['author'] == 'person' else 'Luna'}: {' '.join(message['content'].split())[:SHORT]}"
        spent += tokens_in(line)
        if spent > SHORTENED_TOKENS:
            break
        lines.append(line)
    if lines:
        text = "Earlier in this conversation, shortened:\n" + "\n".join(reversed(lines))
        recent.insert(0, types.Content(role="user", parts=[types.Part(text=text)]))
    return recent
