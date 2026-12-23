"""Asking Luna: conversations, live answers, suggestions to confirm, and the model connection."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb

from luna_domain.assistant import ADDRESSES, Focus, Provider
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.questions import Answer
from luna_platform import assistant_memory, conversations, proposals
from luna_platform.addresses import parse
from luna_platform.db import Row, audit, tx
from luna_platform.modelkey import seal
from luna_platform.models import connection_row, model_name, spent, usable
from luna_platform.suggestions import Suggestion, suggestions

from . import assistant_schemas as a
from .auth import CONFIGURE, EDIT, Current, Principal, load_principal, require
from .queries import dataset_version, one, tenant_policy

router = APIRouter(prefix="/api/v1", tags=["luna"])


# --- the model connection ----------------------------------------------------------------------

LEVELS: list[a.Effort] = ["low", "medium", "high"]
PROVIDERS = [
    a.ProviderView(provider=Provider.ANTHROPIC, label="Anthropic", address=ADDRESSES[Provider.ANTHROPIC], needs_key=True, lists_models=True, efforts=LEVELS),
    a.ProviderView(provider=Provider.OPENAI, label="OpenAI", address=ADDRESSES[Provider.OPENAI], needs_key=True, lists_models=True, efforts=["none", *LEVELS]),
    a.ProviderView(provider=Provider.GEMINI, label="Google Gemini", address=ADDRESSES[Provider.GEMINI], needs_key=True, lists_models=True, efforts=LEVELS),
    a.ProviderView(provider=Provider.AZURE, label="Azure OpenAI", address=None, example="https://your-resource.openai.azure.com", needs_key=True, lists_models=False, efforts=["none", *LEVELS]),
    a.ProviderView(provider=Provider.COMPATIBLE, label="Your own server (Ollama, vLLM, LM Studio and others)", address=None, example="http://host.docker.internal:11434/v1", needs_key=False, lists_models=True, efforts=["none", *LEVELS]),
]
SENT = ["The questions people type, and the earlier messages of that conversation", "File names, column names and column types", "Counts, totals, averages, shares and scores for groups that are large enough to show",
        "The stages of a run, the reasons for them, and the names of projects and workflows"]
PLANNING = "For planning a run: how many rows repeat, conflict, are empty, cannot be read or have the rarer outcome, even when there are only a few. Columns have no names there"
SMALL = "Any figure about a group smaller than your smallest allowed group"
NEVER = ["Rows of your data", "Values from columns marked personal, identifying or free text", SMALL, "Passwords, keys and who is signed in"]


def _alive(conn: Any, name: str) -> bool:
    return conn.execute("SELECT 1 FROM worker_heartbeats WHERE %s = ANY(queues) AND seen_at > now() - interval '40 seconds' LIMIT 1", (name,)).fetchone() is not None


def _settings(row: Row) -> a.ModelSettings:
    return a.ModelSettings(**{k: row[k] for k in a.ModelSettings.model_fields if k in row}, has_key=row["secret"] is not None, tested=row["tested_revision"] == row["revision"])


def _page(conn: Any, principal: Principal) -> a.ModelPage:
    row = connection_row(conn, principal.tenant_id)
    shared = bool(row and row["share_categories"])
    categories = "Category names, such as a region or a status, from columns that are not private"
    sent, never = ([*SENT, categories], NEVER) if shared else (SENT, [f"{categories}. Luna sees a stand-in such as value_3, and only your browser shows the word", *NEVER])
    if row and row["use_for_planning"]:
        sent, never = [*sent, PLANNING], [f"{n}, apart from the counts for planning" if n == SMALL else n for n in never]
    return a.ModelPage(
        providers=PROVIDERS, connection=_settings(row) if row else None, outside_allowed=tenant_policy(conn, principal.tenant_id).allow_external_provider, running=_alive(conn, "agent"),
        sent=sent, never_sent=never,
        tokens_this_month=spent(conn, principal.tenant_id, None).tokens_this_month)


@router.get("/model-connection")
def get_model(principal: Current) -> a.ModelPage:
    require(principal, *CONFIGURE)
    with tx() as conn:
        return _page(conn, principal)


@router.put("/model-connection")
def change_model(body: a.ModelConnectionChange, principal: Current) -> a.ModelPage:
    """Save the connection. Changing where or what it connects to switches it off until it passes the test again."""
    require(principal, *CONFIGURE)
    address = parse(body.provider, body.address).url
    if body.effort and body.effort not in next(p.efforts for p in PROVIDERS if p.provider is body.provider):
        message = "This provider has no such thinking level."
        raise LunaError(ErrorCode.VALIDATION_FAILED, message, details={"fields": [{"field": "effort", "message": message}]})
    with tx() as conn:
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))
        before = connection_row(conn, principal.tenant_id)
        if (before["revision"] if before else None) != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "Someone else changed this connection. Reload the page to see it.")
        row: Row = {"tenant_id": principal.tenant_id, "provider": body.provider.value, "address": address, "model": body.model.strip() if body.model else None, "effort": body.effort}
        same_place = before is not None and (before["provider"], before["address"]) == (row["provider"], address)
        secret, key_id = (before["secret"], before["key_id"]) if before and same_place else (None, None)  # a key never moves to another server
        entered = body.key.get_secret_value().strip() if body.key else ""
        if entered:
            if not entered.isascii() or any(c.isspace() for c in entered):
                raise LunaError(ErrorCode.VALIDATION_FAILED, "This does not look like an API key.", details={"fields": [{"field": "key", "message": "A key has no spaces."}]})
            secret, key_id = seal(entered, row)
        changed = before is None or bool(entered) or not same_place or any(before[k] != v for k, v in (*row.items(), ("private_approved", body.private_approved)) if k != "tenant_id")
        values = row | {"secret": secret, "key_id": key_id, "private_approved": body.private_approved, "share_categories": body.share_categories, "use_for_planning": body.use_for_planning,
                        "daily_questions": body.daily_questions, "monthly_tokens": body.monthly_tokens, "updated_by": principal.user_id}
        if before is None:
            names = ", ".join(values)
            conn.execute(f"INSERT INTO model_connections ({names}) VALUES ({', '.join(['%s'] * len(values))})", list(values.values()))  # noqa: S608  fixed names
        else:
            fields = ", ".join(f"{k} = %s" for k in values)
            again = ", enabled = false, tested_revision = NULL, test_result = NULL, tested_at = NULL" if changed else ", tested_revision = CASE WHEN tested_revision = revision THEN revision + 1 END"
            conn.execute(f"UPDATE model_connections SET {fields}, revision = revision + 1, updated_at = now(){again} WHERE tenant_id = %s", [*values.values(), principal.tenant_id])  # noqa: S608  fixed names
        audit(conn, principal.tenant_id, principal.user_id, "model.change", "model_connection", principal.tenant_id,
              {k: v for k, v in values.items() if k not in ("tenant_id", "secret", "key_id", "updated_by")} | {"key_entered": bool(entered)})
        return _page(conn, principal)


@router.delete("/model-connection", status_code=204)
def remove_model(principal: Current) -> None:
    """Forgets the connection and its key. Conversations stay."""
    require(principal, *CONFIGURE)
    with tx() as conn:
        if conn.execute("DELETE FROM model_connections WHERE tenant_id = %s", (principal.tenant_id,)).rowcount:
            audit(conn, principal.tenant_id, principal.user_id, "model.remove", "model_connection", principal.tenant_id)


@router.put("/model-connection/enabled")
def switch_model(body: a.ModelSwitch, principal: Current) -> a.ModelPage:
    require(principal, *CONFIGURE)
    with tx() as conn:
        row = one(connection_row(conn, principal.tenant_id), "model connection")
        if body.enabled and row["tested_revision"] != row["revision"]:
            raise LunaError(ErrorCode.CONFLICT, "Test the connection first. It can be switched on once the test passes.")
        conn.execute("UPDATE model_connections SET enabled = %s, updated_by = %s, updated_at = now() WHERE tenant_id = %s", (body.enabled, principal.user_id, principal.tenant_id))
        audit(conn, principal.tenant_id, principal.user_id, "model.enable" if body.enabled else "model.disable", "model_connection", principal.tenant_id, {"model": row["model"]})
        return _page(conn, principal)


def _setup(principal: Principal, kind: str) -> a.Started:
    require(principal, *CONFIGURE)
    with tx() as conn:
        row = one(connection_row(conn, principal.tenant_id), "model connection")
        if kind == "test" and not row["model"]:
            raise LunaError(ErrorCode.CONFLICT, "Choose a model first.")
        if not _alive(conn, "agent"):
            raise LunaError(ErrorCode.CONFLICT, "The service that reaches the model is not running.")
        if conn.execute("SELECT 1 FROM luna_requests WHERE tenant_id = %s AND kind = %s AND status IN ('queued','active')", (principal.tenant_id, kind)).fetchone():
            raise LunaError(ErrorCode.CONFLICT, "This is already running. Wait for it to finish.")
        return a.Started(request_id=uuid.UUID(conversations.submit(conn, principal.tenant_id, kind, {"revision": row["revision"]}, user_id=principal.user_id)))


@router.post("/model-connection/models", status_code=202)
def find_models(principal: Current) -> a.Started:
    """Ask the provider which models it offers."""
    return _setup(principal, "models")


@router.post("/model-connection/test", status_code=202)
def test_model(principal: Current) -> a.Started:
    """Make a real call that needs a tool. A model that cannot use tools cannot be Luna."""
    return _setup(principal, "test")


@router.get("/model-connection/requests/{request_id}")
def setup_result(request_id: uuid.UUID, principal: Current) -> a.SetupResult:
    require(principal, *CONFIGURE)
    with tx() as conn:
        row = one(conn.execute("SELECT * FROM luna_requests WHERE id = %s AND tenant_id = %s AND kind IN ('models','test')", (request_id, principal.tenant_id)).fetchone(), "request")
    if row["status"] in ("queued", "active"):
        return a.SetupResult(done=False)
    if row["status"] == "failed":
        return a.SetupResult(done=True, problem=row["error_message"])
    result = row["result"]
    if row["kind"] == "test":
        return a.SetupResult(done=True, test=a.ModelTest(**result), problem=result["problem"], detail=result["detail"])
    return a.SetupResult(done=True, models=result["models"], problem=result.get("problem"), detail=result.get("detail"))


# --- conversations -----------------------------------------------------------------------------

@router.get("/assistant")
def status(principal: Current) -> a.AssistantStatus:
    may = principal.role in CONFIGURE
    with tx() as conn:
        row, used = connection_row(conn, principal.tenant_id), spent(conn, principal.tenant_id, principal.user_id)
        reason, remembers = None, assistant_memory.ready(conn, principal.tenant_id) is not None
        try:
            usable(conn, principal.tenant_id, principal.user_id)
            if not (_alive(conn, "agent") and _alive(conn, "tools")):
                reason = "Luna's service is not running right now. Try again in a minute, or tell whoever runs DataFlowAI."
        except LunaError as exc:
            reason = exc.message
    return a.AssistantStatus(available=reason is None, reason=reason, can_connect=may, model=model_name(row) if row and row["enabled"] else None,
                             remembers=remembers, questions_today=used.questions_today, daily_questions=row["daily_questions"] if row else None)


@router.get("/projects/{project_id}/suggested-questions")
def suggested(project_id: uuid.UUID, principal: Current, run_id: uuid.UUID | None = None, dataset_version_id: uuid.UUID | None = None) -> list[Suggestion]:
    """Made from the columns and results in this project. Empty when there is no data yet."""
    return suggestions(principal, project_id, Focus(run_id=run_id, dataset_version_id=dataset_version_id))


def _views(conn: Any, principal: Principal, rows: list[Row]) -> list[a.MessageView]:
    ids = [r["id"] for r in rows]
    answers = conn.execute("SELECT * FROM answers WHERE message_id = ANY(%s) ORDER BY created_at", (ids,)).fetchall()
    offers = conn.execute("SELECT *, expires_at < now() AS expired FROM proposals WHERE message_id = ANY(%s) ORDER BY created_at", (ids,)).fetchall()

    def answer(row: Row) -> a.AnswerView:
        result: Answer | None = Answer.model_validate(row["result"])
        if not principal.can_access_raw and any(c.private for c in result.columns if c.kind != "measure"):  # type: ignore[union-attr]
            result = None
        return a.AnswerView(id=row["id"], dataset_version_id=row["dataset_version_id"], run_id=row["run_id"], result=result)

    return [a.MessageView(**r | {
        "answers": [answer(x) for x in answers if x["message_id"] == r["id"]],
        "proposals": [_proposal(x) for x in offers if x["message_id"] == r["id"]]}) for r in rows]


def _proposal(row: Row) -> a.ProposalView:
    status = "expired" if row["status"] == "open" and row.get("expired") else row["status"]
    return a.ProposalView(id=row["id"], kind=row["kind"], card=row["card"], digest=row["digest"], status=status, result=row["result"])


def _conversation(conn: Any, principal: Principal, conversation_id: uuid.UUID | str) -> a.ConversationView:
    row = conversations.conversation(conn, principal, conversation_id)
    found = conn.execute("SELECT * FROM messages WHERE conversation_id = %s ORDER BY number DESC LIMIT 200", (row["id"],)).fetchall()[::-1]
    return a.ConversationView(**{k: row[k] for k in a.ConversationItem.model_fields}, messages=_views(conn, principal, found),
                              words=conversations.words_behind(conn, row["id"], raw_access=principal.can_access_raw))


def _focus(conn: Any, principal: Principal, project_id: Any, focus: Focus) -> Row:
    """Only things in this project can be looked at."""
    if focus.run_id:
        one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s AND project_id = %s", (focus.run_id, principal.tenant_id, project_id)).fetchone(), "run")
    if focus.dataset_version_id and str(dataset_version(conn, principal.tenant_id, focus.dataset_version_id)["project_id"]) != str(project_id):
        raise LunaError(ErrorCode.NOT_FOUND, "This dataset was not found.")
    return focus.model_dump(mode="json", exclude_none=True)


def _words(text: str) -> str:
    text = text.strip()
    if not text:
        raise LunaError(ErrorCode.VALIDATION_FAILED, "Write a question first.")
    return text


@router.get("/projects/{project_id}/conversations")
def list_conversations(project_id: uuid.UUID, principal: Current) -> list[a.ConversationItem]:
    """Only your own. Nobody else can open them, admins included."""
    with tx() as conn:
        return [a.ConversationItem(**r) for r in conn.execute(
            "SELECT * FROM conversations WHERE tenant_id = %s AND user_id = %s AND project_id = %s ORDER BY updated_at DESC LIMIT 200", (principal.tenant_id, principal.user_id, project_id)).fetchall()]


@router.post("/projects/{project_id}/conversations", status_code=201)
def start_conversation(project_id: uuid.UUID, body: a.Ask, principal: Current) -> a.ConversationView:
    text = _words(body.text)
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (project_id, principal.tenant_id)).fetchone(), "project")
        usable(conn, principal.tenant_id, principal.user_id)
        line = " ".join(text.split())
        title = line if len(line) <= 60 else line[:60].rsplit(" ", 1)[0] + "…"
        chat = conn.execute("INSERT INTO conversations (tenant_id, project_id, user_id, title) VALUES (%s, %s, %s, %s) RETURNING id", (principal.tenant_id, project_id, principal.user_id, title)).fetchone()
        conversations.ask(conn, principal, chat["id"], text, _focus(conn, principal, project_id, body.focus))
        return _conversation(conn, principal, chat["id"])


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: uuid.UUID, principal: Current) -> a.ConversationView:
    with tx() as conn:
        return _conversation(conn, principal, conversation_id)


@router.patch("/conversations/{conversation_id}")
def rename_conversation(conversation_id: uuid.UUID, body: a.ConversationRename, principal: Current) -> a.ConversationItem:
    with tx() as conn:
        conversations.conversation(conn, principal, conversation_id, lock=True)
        return a.ConversationItem(**conn.execute("UPDATE conversations SET title = %s WHERE id = %s RETURNING *", (body.title.strip() or "Untitled", conversation_id)).fetchone())


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: uuid.UUID, principal: Current) -> None:
    """Removes the messages, tables and suggestions. Runs it started stay."""
    with tx() as conn:
        conversations.conversation(conn, principal, conversation_id, lock=True)
        conn.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))
        audit(conn, principal.tenant_id, principal.user_id, "conversation.delete", "conversation", conversation_id)


@router.post("/conversations/{conversation_id}/messages", status_code=202)
def send(conversation_id: uuid.UUID, body: a.Ask, principal: Current) -> a.ConversationView:
    text = _words(body.text)
    with tx() as conn:
        chat = conversations.conversation(conn, principal, conversation_id)
        usable(conn, principal.tenant_id, principal.user_id)
        conversations.ask(conn, principal, conversation_id, text, _focus(conn, principal, chat["project_id"], body.focus))
        return _conversation(conn, principal, conversation_id)


@router.get("/messages/{message_id}")
def get_message(message_id: uuid.UUID, principal: Current) -> a.MessageView:
    with tx() as conn:
        return _views(conn, principal, [conversations.message(conn, principal, message_id)])[0]


@router.post("/messages/{message_id}/stop", status_code=202)
def stop_answer(message_id: uuid.UUID, principal: Current) -> a.MessageView:
    with tx() as conn:
        conversations.message(conn, principal, message_id)
        conversations.stop(conn, message_id)
        return _views(conn, principal, [conversations.message(conn, principal, message_id)])[0]


@router.post("/messages/{message_id}/retry", status_code=202)
def retry(message_id: uuid.UUID, principal: Current) -> a.ConversationView:
    """Ask the last question again. The unfinished answer goes, unless something in it was already confirmed."""
    with tx() as conn:
        row = conversations.message(conn, principal, message_id)
        chat = conversations.conversation(conn, principal, row["conversation_id"], lock=True)
        last = conn.execute("SELECT max(number) AS n FROM messages WHERE conversation_id = %s", (chat["id"],)).fetchone()["n"]
        if row["author"] != "luna" or row["number"] != last or row["status"] not in ("stopped", "interrupted", "failed"):
            raise LunaError(ErrorCode.CONFLICT, "Only the last answer can be tried again, and only when it did not finish.")
        usable(conn, principal.tenant_id, principal.user_id)
        asked = conn.execute("SELECT * FROM messages WHERE conversation_id = %s AND number = %s", (chat["id"], last - 1)).fetchone()
        if not conn.execute("SELECT 1 FROM proposals WHERE message_id = %s AND status = 'confirmed'", (message_id,)).fetchone():
            conn.execute("DELETE FROM messages WHERE id = ANY(%s)", ([row["id"], asked["id"]],))
        conversations.ask(conn, principal, chat["id"], asked["content"], asked["focus"])
        return _conversation(conn, principal, chat["id"])


# --- live answers ------------------------------------------------------------------------------

def _after(principal: Principal, message_id: uuid.UUID, after: int) -> tuple[Row, list[Row]]:
    with tx() as conn:  # the status first: once it says finished, every event is already there
        message = conversations.message(conn, principal, message_id)
        return message, conn.execute("SELECT seq, type, data FROM message_events WHERE message_id = %s AND seq > %s ORDER BY seq LIMIT 500", (message_id, after)).fetchall()


@router.get("/messages/{message_id}/events", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def answer_events(message_id: uuid.UUID, request: Request, principal: Current, after: Annotated[int, Query(ge=0)] = 0,
                        last_event_id: Annotated[str | None, Header()] = None) -> StreamingResponse:
    """What happens while Luna answers, as numbered events. A reconnecting page continues after the last one it saw."""
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    await asyncio.to_thread(_after, principal, message_id, start)

    async def stream() -> AsyncIterator[str]:
        cursor, ticks = start, 0
        yield "retry: 1500\n\n"
        while not await request.is_disconnected():
            if ticks % 20 == 0 and await asyncio.to_thread(load_principal, principal.token_hash) is None:
                yield "event: signed_out\ndata: {}\n\n"
                return
            try:
                message, rows = await asyncio.to_thread(_after, principal, message_id, cursor)
            except LunaError:  # the conversation was deleted
                yield "event: end\ndata: {}\n\n"
                return
            for row in rows:
                cursor = row["seq"]
                yield f"id: {cursor}\nevent: luna\ndata: {json.dumps({'seq': row['seq'], 'type': row['type'], 'data': row['data']})}\n\n"
            if message["status"] not in conversations.OPEN and not rows:
                yield f"id: {cursor}\nevent: end\ndata: {{}}\n\n"
                return
            ticks += 1
            if ticks % 50 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.05 if len(rows) == 500 else 0.25)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/messages/{message_id}/events/page")
def answer_event_page(message_id: uuid.UUID, principal: Current, after: Annotated[int, Query(ge=0)] = 0) -> list[a.MessageEvent]:
    """For clients that cannot hold a stream open."""
    return [a.MessageEvent(**r) for r in _after(principal, message_id, after)[1]]


# --- suggestions that wait for a person --------------------------------------------------------

@router.post("/proposals/{proposal_id}/confirm")
def confirm(proposal_id: uuid.UUID, body: a.ProposalConfirm, principal: Current) -> a.ProposalView:
    """The only way a suggestion of Luna's is carried out. It works once, for exactly what the card showed."""
    with tx() as conn:
        return _proposal(proposals.confirm(conn, principal, proposal_id, body.digest))


@router.post("/proposals/{proposal_id}/decline")
def decline(proposal_id: uuid.UUID, principal: Current) -> a.ProposalView:
    with tx() as conn:
        return _proposal(proposals.decline(conn, principal, proposal_id))


@router.post("/messages/{message_id}/memories/{memory_id}/undo")
def undo_memory(message_id: uuid.UUID, memory_id: str, principal: Current) -> a.MessageView:
    """Forget something Luna just saved."""
    require(principal, *EDIT)
    store = assistant_memory.store()
    with tx() as conn:
        row = conversations.message(conn, principal, message_id)
        if store is None or not any(m["id"] == memory_id for m in row["memories"]):
            raise LunaError(ErrorCode.NOT_FOUND, "This note was not found.")
        store.forget(conn, principal, memory_id)
        notes = [m | {"undone": True} if m["id"] == memory_id else m for m in row["memories"]]
        conn.execute("UPDATE messages SET memories = %s WHERE id = %s", (Jsonb(notes), message_id))
        audit(conn, principal.tenant_id, principal.user_id, "memory.undo", "message", message_id)
        return _views(conn, principal, [conversations.message(conn, principal, message_id)])[0]
