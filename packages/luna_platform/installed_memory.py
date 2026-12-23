"""Connects the installation's memory (luna_platform.memory) to the conversation.

That module is looked up by name, so an installation without it simply has no long-term memory.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from luna_domain.assistant import quoted
from luna_domain.errors import ErrorCode, LunaError

from .assistant_memory import Memory, MemoryStore
from .identity import Principal

WHY = "Someone decided this in a conversation with Luna."


class InstalledMemory:
    """`memory` keeps and finds; `rules` says what a note may look like."""

    def __init__(self, memory: Any, rules: Any):
        self.memory, self.rules = memory, rules

    def enabled(self, conn: Any, tenant_id: str) -> bool:
        return bool(self.memory.enabled(conn, tenant_id))

    def remember(self, conn: Any, principal: Principal, project_id: str, conversation_id: str, text: str, dataset_version_ids: list[str], values: list[str]) -> Memory:
        if problem := self.rules.note_problem(text, values):  # asked first, because its answer helps the model write a better note
            raise LunaError(ErrorCode.VALIDATION_FAILED, problem)
        note = self.rules.NoteFact(topic="decision", text=text, why=WHY)
        known = conn.execute("SELECT 1 FROM memories WHERE tenant_id = %s AND project_id = %s AND key = %s", (principal.tenant_id, project_id, self.rules.key("", note))).fetchone()
        id_ = self.memory.remember(conn, principal.tenant_id, project_id, note, author=principal.user_id, conversation_id=conversation_id,
                                   dataset_version_ids=dataset_version_ids, values=[v for v in values if not quoted(WHY, [v])])  # our own words are not from the data
        return Memory(str(id_), note.text, datetime.now(UTC), new=known is None)

    def recall(self, principal: Principal, project_id: str, conversation_id: str, query: str, limit: int) -> list[Memory]:
        found = self.memory.recall(principal.tenant_id, project_id, query, limit=limit, conversation_id=conversation_id)
        return [Memory(str(m.id), m.text, m.saved_at, frozenset(m.columns)) for m in found]

    def forget(self, conn: Any, principal: Principal, memory_id: str) -> bool:
        return bool(self.memory.forget(conn, principal.tenant_id, [memory_id]))


@cache
def installed() -> MemoryStore | None:
    names = ("luna_platform.memory", "luna_domain.memory")
    return InstalledMemory(*map(import_module, names)) if all(map(find_spec, names)) else None
