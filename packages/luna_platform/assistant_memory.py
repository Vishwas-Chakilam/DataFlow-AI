"""What the conversation needs from a long-term memory store.

The installation's own memory is used when there is one (see installed_memory). `connect` puts another store
in its place, or None to have no memory. Without a store the abilities that use it are not offered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from .identity import Principal


@dataclass(frozen=True)
class Memory:
    id: str
    text: str
    saved_at: datetime
    columns: frozenset[str] = frozenset()  # column names in the text
    new: bool = True  # False when the same note was there already, so an undo here must not delete it


class MemoryStore(Protocol):
    """Every call is given the person or their organization, and must stay within it."""

    def enabled(self, conn: Any, tenant_id: str) -> bool:
        """Whether the organization has memory switched on."""
        ...

    def remember(self, conn: Any, principal: Principal, project_id: str, conversation_id: str, text: str, dataset_version_ids: list[str], values: list[str]) -> Memory:
        """Save a decision. It goes when any of its datasets is deleted. A text that quotes one of `values` is refused."""
        ...

    def recall(self, principal: Principal, project_id: str, conversation_id: str, query: str, limit: int) -> list[Memory]:
        """May wait for another service, so it is never called inside a transaction."""
        ...

    def forget(self, conn: Any, principal: Principal, memory_id: str) -> bool: ...


_chosen: list[MemoryStore | None] = []


def connect(store: MemoryStore | None) -> None:
    _chosen[:] = [store]


def store() -> MemoryStore | None:
    if not _chosen:
        from .installed_memory import installed

        return installed()
    return _chosen[0]


def ready(conn: Any, tenant_id: str) -> MemoryStore | None:
    """The store, when there is one and the organization has it switched on."""
    found = store()
    return found if found and found.enabled(conn, tenant_id) else None
