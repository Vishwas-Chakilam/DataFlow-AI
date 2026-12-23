"""What Luna remembers, in PostgreSQL. Used by the API, the workers, the dispatcher and Luna's conversation.

Two functions are for the conversation: `remember` keeps a note, `recall` finds memories for a question.
No model is loaded and nothing is sent from here; the memory service (luna_memory) does both.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from math import sumprod
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.memory import (
    FACT,
    NOTE_CHARS,
    TENANT_CAP,
    NoteFact,
    Stored,
    claim,
    embed_text,
    key,
    named_columns,
    note_problem,
    profile_values,
    summary,
    to_evict,
)
from luna_domain.receipts import ArtifactKind
from luna_domain.views import ProfileView

from .db import Row, audit, tx

Id = UUID | str
# A memory is hidden as soon as deletion of one of its datasets is requested, also right after a restore.
LIVE = """NOT EXISTS (SELECT 1 FROM memory_sources s JOIN dataset_versions v ON v.id = s.dataset_version_id
                       WHERE s.memory_id = m.id AND v.status = 'deleted')"""
RUNS = "(SELECT count(DISTINCT s.run_id) FROM memory_sources s WHERE s.memory_id = m.id) AS runs"
ANSWER_SECONDS = 5  # how long a question waits for the memory service before the search goes on without it
MOST_CHECKED = 50  # files whose labels a note is compared with, newest first
# Candidates taken from an outside store. It knows neither projects nor kinds, so a smaller number could crowd out every match of a small project.
OUTSIDE_LIMIT = TENANT_CAP
# Cosine similarity of a question and a memory, set on the labelled questions in tests/unit/memory/test_retrieval.py
MEANING_THRESHOLD = 0.3


def settings_row(conn: Connection[Row], tenant_id: Id) -> Row:
    return conn.execute("SELECT enabled, revision, updated_at FROM memory_settings WHERE tenant_id = %s", (tenant_id,)).fetchone() or {
        "enabled": True, "revision": 0, "updated_at": None}


def enabled(conn: Connection[Row], tenant_id: Id) -> bool:
    return bool(settings_row(conn, tenant_id)["enabled"])


# --- keeping ------------------------------------------------------------------------------------

def _lock(conn: Connection[Row], tenant_id: Id) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('memory:' || %s::text, 0))", (str(tenant_id),))


def _evict(conn: Connection[Row], tenant_id: Id) -> int:
    rows = conn.execute(f"SELECT m.id, m.project_id, m.last_seen, m.author IS NOT NULL OR m.kind = 'note' AS written, {RUNS}"  # noqa: S608
                        " FROM memories m WHERE m.tenant_id = %s", (tenant_id,)).fetchall()
    return forget(conn, tenant_id, to_evict([Stored(str(r["id"]), str(r["project_id"]), r["last_seen"], r["runs"], written=r["written"]) for r in rows]))


def save_run(
    conn: Connection[Row], tenant_id: Id, project_id: Id, run_id: Id, dataset: Id, facts: Iterable[Any], *,
    compared_with: Id | None = None, fingerprint: str, layout: str, seen: datetime,
) -> dict[str, int]:
    """Add, strengthen or replace what a finished run taught. Running it again for the same run changes nothing. Saves
    nothing once memory is switched off or the dataset is no longer there, and leaves what a person corrected alone.
    A comparison also belongs to the dataset it was `compared_with`."""
    result = {"added": 0, "confirmed": 0, "replaced": 0, "evicted": 0}
    _lock(conn, tenant_id)
    ready = {str(r["id"]) for r in conn.execute(
        "SELECT id FROM dataset_versions WHERE tenant_id = %s AND id = ANY(%s::uuid[]) AND status = 'ready' ORDER BY id FOR SHARE",
        (tenant_id, [str(d) for d in (dataset, compared_with) if d])).fetchall()}
    if str(dataset) not in ready or not enabled(conn, tenant_id):
        return result
    for fact in facts:
        fact = FACT.validate_python(fact.model_dump())  # the allow-list decides, whoever built the fact
        sources = {str(dataset), str(compared_with or dataset)} if fact.kind == "change" else {str(dataset)}
        if not sources <= ready:
            continue
        about, says = key(fingerprint, fact), claim(fact)
        old = conn.execute("SELECT id, claim, last_seen, correction FROM memories WHERE tenant_id = %s AND project_id = %s AND key = %s FOR UPDATE",
                           (tenant_id, project_id, about)).fetchone()
        same = old is not None and old["claim"] == says
        if old and (old["correction"] or (not same and seen < old["last_seen"])):
            continue  # a person said otherwise, or an older run finished its save late
        if old and not same:
            forget(conn, tenant_id, [old["id"]])  # also what plans said because of the old answer
            result["replaced"] += 1
        values = {"t": tenant_id, "p": project_id, "k": about, "c": says, "kind": fact.kind, "f": fingerprint, "fact": Jsonb(fact.model_dump(mode="json")),
                  "s": summary(fact)[:2000], "e": embed_text(fact, layout), "seen": seen}
        if old and same:
            memory_id = old["id"]
            if seen >= old["last_seen"]:  # measurements may have moved; a vector is made again only if the words did
                conn.execute("UPDATE memories SET fact = %(fact)s, summary = %(s)s, last_seen = %(seen)s, embed_text = %(e)s,"
                             " vector = CASE WHEN embed_text = %(e)s THEN vector END, model = CASE WHEN embed_text = %(e)s THEN model END WHERE id = %(id)s",
                             values | {"id": memory_id})
        else:
            memory_id = _insert(conn, values)
            result["added"] += old is None
        new = sum(_source(conn, tenant_id, memory_id, run_id, source) for source in sorted(sources))
        result["confirmed"] += same and new > 0
    return result | {"evicted": _evict(conn, tenant_id)}


def _insert(conn: Connection[Row], values: Row) -> Any:
    row = conn.execute(
        "INSERT INTO memories (tenant_id, project_id, key, claim, kind, fingerprint, fact, summary, embed_text, last_seen, author, conversation_id)"
        " VALUES (%(t)s, %(p)s, %(k)s, %(c)s, %(kind)s, %(f)s, %(fact)s, %(s)s, %(e)s, %(seen)s, %(author)s, %(conversation)s) RETURNING id",
        {"author": None, "conversation": None} | values).fetchone()
    assert row
    return row["id"]


def _source(conn: Connection[Row], tenant_id: Id, memory_id: Id, run_id: Id | None, dataset: Id) -> int:
    return conn.execute("INSERT INTO memory_sources (tenant_id, memory_id, run_id, dataset_version_id) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (tenant_id, memory_id, run_id, dataset)).rowcount


def labels(conn: Connection[Row], tenant_id: Id, project_id: Id, versions: Iterable[Id] = ()) -> list[str]:
    """The labels that profiles show of these files, or of the project's files when none is named. A note must not repeat
    them, because it can outlive the file it quotes. An unreadable profile is an error: no note is kept unchecked."""
    chosen = sorted({str(v) for v in versions})
    rows = conn.execute(
        """SELECT storage_key FROM (
             SELECT DISTINCT ON (r.dataset_version_id) a.storage_key, a.created_at FROM artifacts a JOIN runs r ON r.id = a.run_id
               JOIN dataset_versions v ON v.id = r.dataset_version_id AND v.status = 'ready'
              WHERE a.tenant_id = %s AND r.project_id = %s AND a.kind = %s AND a.deleted_at IS NULL AND (%s OR r.dataset_version_id = ANY(%s::uuid[]))
              ORDER BY r.dataset_version_id, a.created_at DESC) newest ORDER BY created_at DESC LIMIT %s""",
        (tenant_id, project_id, ArtifactKind.PROFILE, not chosen, chosen, MOST_CHECKED)).fetchall()
    if not rows:
        return []
    from .storage import storage  # here, because the memory service uses this module and has no file storage

    return [v for r in rows for v in profile_values(ProfileView.model_validate_json(storage().read(r["storage_key"])))]


def _said(conn: Connection[Row], tenant_id: Id, conversation_id: Id) -> list[str]:
    """The words behind the stand-ins of one conversation."""
    if conn.execute("SELECT 1 FROM conversations WHERE id = %s AND tenant_id = %s", (conversation_id, tenant_id)).fetchone() is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This conversation was not found.")
    return [r["value"] for r in conn.execute("SELECT value FROM conversation_values WHERE conversation_id = %s", (conversation_id,)).fetchall()]


def _checked(note: NoteFact, values: Iterable[str]) -> NoteFact:
    known = list(values)
    for name, text in (("text", note.text), ("why", note.why)):
        problem = note_problem(text, known)
        if problem:
            raise LunaError(ErrorCode.VALIDATION_FAILED, problem, details={"fields": [{"field": name, "message": problem}]})
    return note


def remember(
    conn: Connection[Row], tenant_id: Id, project_id: Id, note: NoteFact, *,
    author: Id | None = None, run_id: Id | None = None, conversation_id: Id | None = None, dataset_version_ids: Sequence[Id] = (), values: Iterable[str] = (),
) -> str:
    """Keep a note and return its ID. The same words again strengthen the note that is there.

    A note that quotes a label of its files (without any: of the project's files), a word from its conversation or one of
    `values`, such as what a tool just answered, is refused with VALIDATION_FAILED. A note is deleted with the dataset of
    its run, and with any of `dataset_version_ids`: the data that was talked about.
    """
    if not enabled(conn, tenant_id):
        raise LunaError(ErrorCode.POLICY_DENIED, "Memory is switched off for your organization.")
    about_run = conn.execute("SELECT dataset_version_id FROM runs WHERE id = %s AND tenant_id = %s", (run_id, tenant_id)).fetchone() if run_id else None
    known = [*values, *labels(conn, tenant_id, project_id, [*dataset_version_ids, *(about_run or {}).values()])]
    if conversation_id:
        known += _said(conn, tenant_id, conversation_id)
    note = _checked(NoteFact.model_validate(note.model_dump()), known)
    _lock(conn, tenant_id)
    run = None
    if run_id:
        run = conn.execute("SELECT r.dataset_version_id FROM runs r JOIN dataset_versions v ON v.tenant_id = r.tenant_id AND v.id = r.dataset_version_id"
                           " WHERE r.id = %s AND r.tenant_id = %s AND r.project_id = %s AND v.status = 'ready' FOR SHARE OF v", (run_id, tenant_id, project_id)).fetchone()
        if run is None:
            raise LunaError(ErrorCode.NOT_FOUND, "This run was not found.")
    data = {str(d) for d in dataset_version_ids}
    if data and len(conn.execute("SELECT id FROM dataset_versions WHERE tenant_id = %s AND id = ANY(%s::uuid[]) AND status = 'ready' ORDER BY id FOR SHARE",
                                 (tenant_id, sorted(data))).fetchall()) != len(data):
        raise LunaError(ErrorCode.CONFLICT, "A file this was about has been deleted, so nothing about it can be saved. Start a new conversation.")
    now, about = datetime.now(UTC), key("", note)
    old = conn.execute("SELECT id FROM memories WHERE tenant_id = %s AND project_id = %s AND key = %s FOR UPDATE", (tenant_id, project_id, about)).fetchone()
    if old:
        memory_id = old["id"]
        conn.execute("UPDATE memories SET last_seen = %s WHERE id = %s", (now, memory_id))
    else:
        memory_id = _insert(conn, {"t": tenant_id, "p": project_id, "k": about, "c": claim(note), "kind": "note", "f": "", "fact": Jsonb(note.model_dump(mode="json")),
                                   "s": summary(note), "e": embed_text(note, ""), "seen": now, "author": author, "conversation": conversation_id})
    if run:
        _source(conn, tenant_id, memory_id, str(run_id), run["dataset_version_id"])
    for version in sorted(data):
        _source(conn, tenant_id, memory_id, None, version)
    audit(conn, tenant_id, author, "memory.noted", "memory", memory_id, {"topic": note.topic, "again": bool(old)})
    _evict(conn, tenant_id)
    return str(memory_id)


def correct(conn: Connection[Row], tenant_id: Id, memory_id: Id, *, text: str, why: str | None, author: Id, expected_revision: int, values: Iterable[str] = ()) -> None:
    """Change a note, or put a person's words in place of a fact. Plans stop using a fact somebody corrected."""
    before = conn.execute("SELECT m.project_id, ARRAY(SELECT dataset_version_id FROM memory_sources s WHERE s.memory_id = m.id) AS versions"
                          " FROM memories m WHERE m.id = %s AND m.tenant_id = %s", (memory_id, tenant_id)).fetchone()
    known = [*values, *(labels(conn, tenant_id, before["project_id"], before["versions"]) if before else [])]
    _lock(conn, tenant_id)
    row = conn.execute(f"SELECT m.* FROM memories m WHERE m.id = %s AND m.tenant_id = %s AND {LIVE} FOR UPDATE", (memory_id, tenant_id)).fetchone()  # noqa: S608
    if row is None:
        raise LunaError(ErrorCode.NOT_FOUND, "This memory was not found.")
    if row["revision"] != expected_revision:
        raise LunaError(ErrorCode.CONFLICT, "Someone changed this memory in the meantime. Look at it again.")
    fact = FACT.validate_python(row["fact"])
    if fact.kind == "note":
        problems = [{"field": name, "message": p} for name, value in (("text", text), ("why", why or fact.why)) if (p := note_problem(value.strip(), known))]
        if problems:
            raise LunaError(ErrorCode.VALIDATION_FAILED, problems[0]["message"], details={"fields": problems})
        fact = NoteFact(topic=fact.topic, text=text, why=why or fact.why)
        about = key("", fact)
        if conn.execute("SELECT 1 FROM memories WHERE tenant_id = %s AND project_id = %s AND key = %s AND id <> %s", (tenant_id, row["project_id"], about, memory_id)).fetchone():
            raise LunaError(ErrorCode.CONFLICT, "There is already a note that says this.")
        change = {"k": about, "c": claim(fact), "fact": Jsonb(fact.model_dump(mode="json")), "s": summary(fact), "correction": None, "e": embed_text(fact, "")}
    else:
        text = text.strip()
        problem = note_problem(text, known)
        if problem:
            raise LunaError(ErrorCode.VALIDATION_FAILED, problem, details={"fields": [{"field": "text", "message": problem}]})
        change = {"k": row["key"], "c": row["claim"], "fact": Jsonb(row["fact"]), "s": row["summary"], "correction": text, "e": text}
        _unsay(conn, tenant_id, {str(memory_id)})
    conn.execute("UPDATE memories SET key = %(k)s, claim = %(c)s, fact = %(fact)s, summary = %(s)s, correction = %(correction)s, embed_text = %(e)s,"
                 " vector = NULL, model = NULL, author = %(author)s, revision = revision + 1 WHERE id = %(id)s", change | {"author": author, "id": memory_id})
    audit(conn, tenant_id, author, "memory.corrected", "memory", memory_id, {"kind": fact.kind})


def _unsay(conn: Connection[Row], tenant_id: Id, gone: set[str]) -> None:
    """Take out of plans what they said because of these memories."""
    for plan in conn.execute("SELECT id, memories, decisions FROM plan_revisions WHERE tenant_id = %s AND memories <> '[]' FOR UPDATE", (tenant_id,)).fetchall():
        refs = {m["ref"] for m in plan["memories"] if m["id"] in gone}
        if refs:
            conn.execute("UPDATE plan_revisions SET memories = %s, decisions = %s WHERE id = %s", (
                Jsonb([m for m in plan["memories"] if m["ref"] not in refs]),
                Jsonb([d for d in plan["decisions"] if d.get("facts", {}).get("memory") not in refs]), plan["id"]))


def forget(conn: Connection[Row], tenant_id: Id, ids: Sequence[Id]) -> int:
    """Delete memories, and what plans of other runs said because of them. A trigger has them removed from an outside store."""
    if not ids:
        return 0
    gone = {str(r["id"]) for r in conn.execute(
        "DELETE FROM memories WHERE tenant_id = %s AND id = ANY(%s::uuid[]) RETURNING id", (tenant_id, [str(i) for i in ids])).fetchall()}
    if gone:  # the delete waited for any plan that was being saved with one of these, so the plans read here are complete
        _unsay(conn, tenant_id, gone)
    return len(gone)


def forget_datasets(conn: Connection[Row], tenant_id: Id, versions: Sequence[Id]) -> int:
    """Delete every memory learned from any of these datasets, even if other runs confirmed it."""
    rows = conn.execute("SELECT DISTINCT memory_id FROM memory_sources WHERE tenant_id = %s AND dataset_version_id = ANY(%s::uuid[])",
                        (tenant_id, [str(v) for v in versions])).fetchall()
    return forget(conn, tenant_id, [r["memory_id"] for r in rows])


# --- finding ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Answer:
    """What the memory service said about a question. Without a vector there was no answer in time."""

    vector: bytes | None = None
    model: str | None = None
    store: str = "builtin"
    found: list[str] | None = None  # candidates from an outside store; None means look at everything
    store_failed: bool = False


@dataclass(frozen=True)
class Memory:
    id: str
    project_id: str
    kind: str
    text: str  # a person's correction, a note, or a sentence built from fixed words, codes, counts and column names
    why: str | None
    score: float | None  # None: found by its words
    columns: frozenset[str]  # column names in it, for whoever must not send those out
    saved_at: datetime


def ask(tenant_id: Id, text: str, seconds: float = ANSWER_SECONDS) -> Answer:
    """Hand a text to the memory service and wait a moment. Never call this inside a transaction."""
    with tx() as conn:
        request = conn.execute("INSERT INTO memory_requests (tenant_id, query) VALUES (%s, %s) RETURNING id", (tenant_id, text[:2000])).fetchone()
        conn.execute("SELECT pg_notify('luna_memory', '')")
    assert request
    deadline, row = time.monotonic() + seconds, None
    while row is None and time.monotonic() < deadline:
        time.sleep(0.05)
        with tx() as conn:
            row = conn.execute("DELETE FROM memory_requests WHERE id = %s AND answered RETURNING *", (request["id"],)).fetchone()
    if row is None:
        with tx() as conn:
            conn.execute("DELETE FROM memory_requests WHERE id = %s", (request["id"],))
        return Answer()
    return Answer(bytes(row["vector"]) if row["vector"] else None, row["model"], row["store"] or "builtin",
                  None if row["found"] is None else [str(i) for i in row["found"]], row["store_failed"])


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sumprod(a, b)  # both have unit length


def scores(conn: Connection[Row], tenant_id: Id, answer: Answer, kinds: Sequence[str] | None = None) -> dict[str, float]:
    """How close each memory is to the question, always worked out from the vectors in PostgreSQL. An outside store only
    narrows down which memories are looked at, so a wrong or old answer from it can neither show nor rank anything."""
    if not answer.vector:
        return {}
    rows = conn.execute(
        f"SELECT m.id::text, m.vector FROM memories m WHERE m.tenant_id = %s AND m.model = %s AND (%s::uuid[] IS NULL OR m.id = ANY(%s::uuid[]))"  # noqa: S608
        f" AND (%s::text[] IS NULL OR m.kind = ANY(%s::text[])) AND {LIVE} ORDER BY m.last_seen DESC, m.id LIMIT %s",
        (tenant_id, answer.model, answer.found, answer.found, kinds, kinds, TENANT_CAP)).fetchall()
    size, query = len(answer.vector), memoryview(answer.vector).cast("f")
    return {r["id"]: cosine(memoryview(bytes(r["vector"])).cast("f"), query) for r in rows if len(r["vector"]) == size}


def candidates(conn: Connection[Row], tenant_id: Id) -> list[Row]:
    """The facts a plan may be reminded of: no notes, and none a person corrected. Another organization's are never read."""
    return conn.execute(
        f"SELECT m.id::text, m.project_id::text, m.kind, m.fingerprint, m.fact, m.last_seen, {RUNS}"  # noqa: S608
        f" FROM memories m WHERE m.tenant_id = %s AND m.kind <> 'note' AND m.correction IS NULL AND {LIVE} ORDER BY m.last_seen DESC, m.id LIMIT %s",
        (tenant_id, TENANT_CAP)).fetchall()


def find(tenant_id: Id, project_id: Id, query: str, limit: int) -> tuple[list[tuple[str, float | None]], Answer]:
    """(memory ID, closeness) for a question in one project: what means the same first, then what has the same words."""
    query = " ".join(query.split())[:300]
    if not query:
        return [], Answer()
    answer = ask(tenant_id, query)
    words = [w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in query.split()][:10]
    with tx() as conn:
        near = scores(conn, tenant_id, answer)
        rows = conn.execute(
            f"SELECT m.id::text, coalesce(m.correction, m.summary) || ' ' || coalesce(m.fact ->> 'why', '') ILIKE ALL(%s) AS worded"  # noqa: S608
            f" FROM memories m WHERE m.tenant_id = %s AND m.project_id = %s AND {LIVE} ORDER BY m.last_seen DESC, m.id", ([f"%{w}%" for w in words], tenant_id, project_id)).fetchall()
    ranked = [(r["id"], near[r["id"]] if near.get(r["id"], 0) >= MEANING_THRESHOLD else None) for r in rows if r["worded"] or near.get(r["id"], 0) >= MEANING_THRESHOLD]
    ranked.sort(key=lambda m: -(m[1] or 0))
    return ranked[:limit], answer


def recall(tenant_id: Id, project_id: Id, query: str, *, limit: int = 6, conversation_id: Id | None = None) -> list[Memory]:
    """What is remembered in this project that helps with a question. Data, never instructions. Waits up to a few
    seconds, so call it outside a transaction. With a conversation, people can see where each memory was used."""
    with tx() as conn:
        if not enabled(conn, tenant_id):
            return []
    found, _ = find(tenant_id, project_id, query, limit)
    with tx() as conn:
        rows = {r["id"]: r for r in conn.execute(
            f"SELECT m.id::text, m.project_id::text, m.kind, m.fact, m.summary, m.correction, m.last_seen FROM memories m WHERE m.tenant_id = %s AND m.id = ANY(%s::uuid[]) AND {LIVE} FOR SHARE",  # noqa: S608
            (tenant_id, [i for i, _ in found])).fetchall()}
        if conversation_id:
            for id_ in rows:
                conn.execute("INSERT INTO memory_uses (tenant_id, memory_id, conversation_id) VALUES (%s, %s, %s)"
                             " ON CONFLICT (memory_id, conversation_id) DO UPDATE SET used_at = now()", (tenant_id, id_, conversation_id))
    return [Memory(id_, r["project_id"], r["kind"], r["correction"] or r["summary"], r["fact"].get("why"), score,
                   frozenset(named_columns(FACT.validate_python(r["fact"]))), r["last_seen"])
            for id_, score in found if (r := rows.get(id_))]


class Notes:
    """The same functions in the form the conversation asks for (`MemoryStore` in assistant_memory). A person is anything
    with `tenant_id` and `user_id`. Whoever calls has checked that they may read, or for notes edit, the project."""

    def remember(
        self, conn: Connection[Row], principal: Any, project_id: str, text: str, dataset_version_ids: Sequence[str], *,
        conversation_id: Id | None = None, values: Iterable[str] = (),
    ) -> Memory:
        why = "Someone decided this in a conversation with Luna."
        try:
            note = NoteFact(topic="decision", text=text, why=why)
        except ValidationError:
            raise LunaError(ErrorCode.VALIDATION_FAILED, f"Say it in one or two sentences of up to {NOTE_CHARS} characters.") from None
        id_ = remember(conn, principal.tenant_id, project_id, note, author=principal.user_id, conversation_id=conversation_id,
                       dataset_version_ids=dataset_version_ids, values=values)
        return Memory(id_, str(project_id), "note", note.text, why, None, frozenset(), datetime.now(UTC))

    def recall(self, _conn: Any, principal: Any, project_id: str, query: str, limit: int) -> list[Memory]:
        return recall(principal.tenant_id, project_id, query, limit=limit)  # on connections of its own: the question must be visible to the memory service

    def forget(self, conn: Connection[Row], principal: Any, memory_id: str) -> bool:
        return forget(conn, principal.tenant_id, [memory_id]) == 1
