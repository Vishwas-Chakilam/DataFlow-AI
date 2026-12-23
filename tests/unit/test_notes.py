"""The seam between the conversation and long-term memory."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from luna_domain.assistant import quoted
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import assistant_memory, installed_memory
from luna_platform.installed_memory import WHY, InstalledMemory

PERSON = SimpleNamespace(tenant_id="t", user_id="u")


@pytest.mark.parametrize(("text", "values", "found"), [
    ("Orders from New York are late", ["New York"], "New York"), ("orders from NEW_YORK, are late", ["New York"], "New York"), ("New orders from York", ["New York"], None),
    ("Ｒetail pays late", ["Retail"], "Retail"), ("Retailers pay late", ["Retail"], None), ("Orders from IT are late", ["IT"], "IT"), ("It is late after 45 days", ["IT"], None),
    ("Grade a matters", ["A"], None), ("A paid order is closed", ["Paid", "closed"], None), ("Anything", ["", "!!"], None), ("Late after 45 days", [], None),
])
def test_quoted(text, values, found):
    assert quoted(text, values) == found


class Fake:
    """The functions of luna_platform.memory and luna_domain.memory that are used, with the same parameters."""

    def __init__(self, there: bool = False):
        self.calls, self.there = [], there

    # what a note may look like
    def note_problem(self, text, values=()):
        return "This quotes a value from the data." if any(v in text for v in values) else None

    NoteFact = staticmethod(lambda *, topic, text, why: SimpleNamespace(topic=topic, text=text, why=why))

    def key(self, fingerprint, fact):
        return f"key of {fact.text}{fingerprint}"

    # keeping and finding
    def enabled(self, conn, tenant_id):
        return tenant_id == "t"

    def remember(self, conn, tenant_id, project_id, note, *, author=None, run_id=None, conversation_id=None, dataset_version_ids=(), values=()):
        self.calls.append((tenant_id, project_id, note.text, author, run_id, conversation_id, list(dataset_version_ids), list(values)))
        return "m1"

    def recall(self, tenant_id, project_id, query, *, limit=6, conversation_id=None):
        self.calls.append((tenant_id, project_id, query, limit, conversation_id))
        return [SimpleNamespace(id="m1", project_id=project_id, kind="note", text="Late means 45 days", why=WHY, score=0.5, columns=frozenset({"issued"}), saved_at=datetime(2026, 1, 2, tzinfo=UTC))]

    def forget(self, conn, tenant_id, ids):
        return len(ids) if tenant_id == "t" else 0

    # a connection
    def execute(self, query, values):
        assert values == ("t", "p", "key of Late means 45 days")
        return SimpleNamespace(fetchone=lambda: {"one": 1} if self.there else None)


def test_the_installed_memory_is_given_the_person_the_data_and_the_values():
    fake = Fake()
    store = InstalledMemory(fake, fake)
    saved = store.remember(fake, PERSON, "p", "c", "Late means 45 days", ["d1"], ["North", "Luna"])
    assert (saved.id, saved.text, saved.new) == ("m1", "Late means 45 days", True)
    assert fake.calls == [("t", "p", "Late means 45 days", "u", None, "c", ["d1"], ["North"])]  # “Luna” is in our own fixed reason
    assert InstalledMemory(Fake(there=True), fake).remember(Fake(there=True), PERSON, "p", "c", "Late means 45 days", [], []).new is False
    with pytest.raises(LunaError) as refused:
        store.remember(fake, PERSON, "p", "c", "North means 45 days", [], ["North"])
    assert refused.value.code is ErrorCode.VALIDATION_FAILED and len(fake.calls) == 1
    found = store.recall(PERSON, "p", "c", "late", 6)
    assert fake.calls[-1] == ("t", "p", "late", 6, "c") and (found[0].text, found[0].columns) == ("Late means 45 days", {"issued"})
    assert store.forget(fake, PERSON, "m1") and store.enabled(fake, "t") and not store.enabled(fake, "other")


def test_which_store_is_used(monkeypatch):
    monkeypatch.setattr(assistant_memory, "_chosen", [])
    here = InstalledMemory(Fake(), Fake())
    monkeypatch.setattr(installed_memory, "installed", lambda: here)
    assert assistant_memory.store() is here and assistant_memory.ready(None, "t") is here and assistant_memory.ready(None, "other") is None
    assistant_memory.connect(None)
    assert assistant_memory.store() is None and assistant_memory.ready(None, "t") is None
