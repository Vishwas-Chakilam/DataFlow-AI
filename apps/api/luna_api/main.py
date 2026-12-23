"""FastAPI application."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from psycopg.types.json import Jsonb
from starlette.middleware.trustedhost import TrustedHostMiddleware

from luna_agent.rules import RULES as AGENT_RULES
from luna_analysis.rules import RULES as ANALYSIS_RULES
from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.formats import FORMATS, NOT_SUPPORTED, format_of, refusal
from luna_domain.graph import (
    REGISTRY,
    REGISTRY_VERSION,
    CompileContext,
    Graph,
    bootstrap_graph,
    compile_graph,
)
from luna_domain.receipts import TERMINAL_RUN
from luna_domain.views import (
    CleaningView,
    ComparisonView,
    InsightsView,
    MissingnessView,
    ParityView,
    ProfileView,
    SegmentsView,
    SummaryView,
)
from luna_models.rules import RULES as MODEL_RULES
from luna_platform import signing, telemetry
from luna_platform.accounts import ISSUER
from luna_platform.commands import command_run
from luna_platform.db import audit, enqueue, tx
from luna_platform.joins import request_deletion
from luna_platform.logs import bound, configure
from luna_platform.reads import create_draft, read_cleaning, read_comparison, read_insights, read_view
from luna_platform.runs import raise_invalid, start_run
from luna_platform.settings import connector_settings, oidc_settings, settings
from luna_platform.storage import storage

from . import (
    accounts,
    assistant,
    connections,
    insights,
    joins,
    memory,
    observe,
    oidc,
    plugins,
    skills,
    studio,
    triggers,
)
from . import schemas as s
from .accounts import session_view
from .auth import (
    AUDIT,
    EDIT,
    OPERATE,
    Current,
    Principal,
    cookie_name,
    end_session,
    load_principal,
    require,
    set_session_cookie,
)
from .limits import BodyLimit, transfers
from .queries import RUN_LIST, dataset_version, one, run_view, template_view, tenant_policy, usage

configure()
telemetry.configure("api")
if settings().auth_mode == "oidc":
    oidc_settings()  # refuse to start with an incomplete sign-in configuration
log = logging.getLogger("luna.api")
LIMITS = Limits()
UPLOAD_TTL, DOWNLOAD_TTL = 900, 120
STATUS = {
    ErrorCode.UNAUTHENTICATED: 401, ErrorCode.FORBIDDEN: 403, ErrorCode.CSRF_FAILED: 403, ErrorCode.POLICY_DENIED: 403,
    ErrorCode.NOT_FOUND: 404, ErrorCode.CONFLICT: 409, ErrorCode.CAPABILITY_EXPIRED: 410, ErrorCode.LIMIT_EXCEEDED: 413,
    ErrorCode.UNSUPPORTED_FORMAT: 415, ErrorCode.CONNECTOR_OFF: 403, ErrorCode.QUOTA_EXCEEDED: 429, ErrorCode.STORAGE_UNAVAILABLE: 503, ErrorCode.INTERNAL: 500,
}

app = FastAPI(
    title="DataFlowAI API", version="1", openapi_url="/api/v1/openapi.json" if settings().is_local else None, docs_url=None, redoc_url=None,
    responses={"default": {"model": s.ErrorBody, "description": "Error"}},
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings().allowed_hosts), www_redirect=False)
app.add_middleware(BodyLimit)
for part in (accounts, assistant, insights, observe, connections, triggers, memory, skills, plugins, joins, studio):
    app.include_router(part.router)
REQUEST_ID = re.compile(r"[0-9a-f]{32}")  # the form our own web server sends


@app.middleware("http")
async def correlate(request: Request, call_next):
    given = request.headers.get("x-request-id", "")
    request_id = request.state.correlation_id = given if REQUEST_ID.fullmatch(given) else uuid.uuid4().hex
    started = time.monotonic()
    with bound(request_id=request_id), telemetry.request_span(request_id, request.method) as span:
        try:
            response = await call_next(request)
        except Exception as exc:  # never return or log the message: driver errors can quote values
            log.error("request_failed", extra={"luna": {"exception": type(exc).__name__}})
            response = _error(request, ErrorCode.INTERNAL, "Something went wrong. Try again.", True)
        # The route's pattern, not the address: an address can carry a download token.
        route = str(getattr(request.scope.get("route"), "path", "/unknown"))
        seconds, run_id = time.monotonic() - started, request.path_params.get("run_id")
        span.note(route=route, status=response.status_code, run_id=run_id)
        if response.status_code >= 500:
            span.fail("internal")
        if route != "/api/v1/health":
            telemetry.measure("luna.request.duration", seconds, route=route, method=request.method, status=response.status_code)
            log.info("request", extra={"luna": {"method": request.method, "route": route, "status": response.status_code, "seconds": round(seconds, 3)}
                                       | ({"run_id": str(run_id)} if run_id else {})})
    response.headers["X-Correlation-ID"] = request.state.correlation_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def _error(request: Request, code: ErrorCode, message: str, retryable: bool, details: dict | None = None) -> JSONResponse:
    body = s.ErrorBody(code=code, message=message, retryable=retryable, details=details or {},
                       correlation_id=getattr(request.state, "correlation_id", uuid.uuid4().hex))
    return JSONResponse(body.model_dump(mode="json"), STATUS.get(code, 422))


@app.exception_handler(LunaError)
async def _luna_error(request: Request, exc: LunaError) -> JSONResponse:
    return _error(request, exc.code, exc.message, exc.retryable, exc.details)


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    fields = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
    return _error(request, ErrorCode.VALIDATION_FAILED, "Some values are not valid.", False, {"fields": fields[:20]})


# --- session and capabilities -----------------------------------------------------------------

@app.get("/api/v1/health", include_in_schema=False)
def health() -> dict[str, str]:
    with tx() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


OIDC_LOGIN = "/api/v1/auth/oidc/login"
LOGIN_COOKIE = "luna_login"


@app.get("/api/v1/auth/options")
def auth_options() -> s.AuthOptions:
    if settings().auth_mode == "oidc":
        return s.AuthOptions(mode="oidc", login_url=OIDC_LOGIN, label=oidc_settings().label)
    with tx() as conn:
        anyone = conn.execute("SELECT 1 FROM users WHERE issuer = %s LIMIT 1", (ISSUER,)).fetchone()
    return s.AuthOptions(mode="local", needs_setup=anyone is None)


def _require_oidc() -> None:
    if settings().auth_mode != "oidc":
        raise LunaError(ErrorCode.NOT_FOUND, "This sign-in method is not available.")


def _sign_in_stopped(exc: oidc.SignInError) -> HTMLResponse:
    """These two addresses are visited by the browser itself, so a refusal is a page rather than JSON."""
    log.warning("sign_in_stopped", extra={"luna": {"reason": exc.reason, "check": exc.check}})
    return HTMLResponse(oidc.stopped_page(exc.message, OIDC_LOGIN), 503 if exc.retryable else STATUS[exc.code], headers=oidc.PAGE_HEADERS)


@app.get(OIDC_LOGIN, include_in_schema=False)
def oidc_login(request: Request, return_to: str = "/") -> Response:
    _require_oidc()
    try:
        url, browser = oidc.begin(return_to, request.cookies.get(cookie_name()))
    except oidc.SignInError as exc:
        return _sign_in_stopped(exc)
    response = RedirectResponse(url, 303)
    # Lax, because the provider sends the browser back from another site; the session cookie stays Strict.
    response.set_cookie(cookie_name(LOGIN_COOKIE), browser, max_age=oidc.LOGIN_SECONDS, httponly=True, secure=settings().cookie_secure, samesite="lax", path="/")
    return response


@app.get("/api/v1/auth/oidc/callback", include_in_schema=False)
def oidc_callback(request: Request) -> Response:
    """Ends on a page of the web app: its own requests are same-site, so they carry the Strict session cookie."""
    _require_oidc()
    response: Response
    try:
        token, return_to = oidc.finish(dict(request.query_params), request.cookies.get(cookie_name(LOGIN_COOKIE)))
        response = RedirectResponse(return_to, 303, headers=oidc.PAGE_HEADERS)
        set_session_cookie(response, token, oidc_settings().session_hours)
    except oidc.SignInError as exc:
        response = _sign_in_stopped(exc)
        if exc.reason == "expired":  # a forged response must not cancel a sign-in that is still under way
            return response
    response.delete_cookie(cookie_name(LOGIN_COOKIE), path="/", secure=settings().cookie_secure, httponly=True, samesite="lax")
    return response


@app.post("/api/v1/auth/oidc/logout")
def oidc_logout(principal: Current, response: Response) -> s.SignedOut:
    _require_oidc()
    return s.SignedOut(redirect_url=oidc.sign_out_url(end_session(response, principal)))


@app.get("/api/v1/session")
def session(principal: Current) -> s.SessionView:
    return session_view(principal)


@app.delete("/api/v1/session", status_code=204)
def logout(principal: Current, response: Response) -> None:
    end_session(response, principal)


@app.get("/api/v1/capabilities")
def capabilities(principal: Current) -> s.Capabilities:
    with tx() as conn:
        policy = tenant_policy(conn, principal.tenant_id)
    return s.Capabilities(
        formats=[s.FormatSupport(format=kind, label=info.label, extensions=info.extensions) for kind, info in FORMATS.items()],
        not_supported=NOT_SUPPORTED,
        limits=LIMITS, max_budget=policy.max_budget, registry_version=REGISTRY_VERSION,
    )


@app.get("/api/v1/registry")
def registry(_: Current) -> s.RegistryView:
    return s.RegistryView(
        version=REGISTRY_VERSION, rules=AGENT_RULES | ANALYSIS_RULES | MODEL_RULES,
        nodes=[s.NodeSpecView(**spec.model_dump(include=set(s.NodeSpecView.model_fields)), params_schema=spec.params_schema) for spec in REGISTRY.values()],
    )


# --- projects, uploads and datasets -----------------------------------------------------------

@app.get("/api/v1/projects")
def list_projects(principal: Current) -> list[s.ProjectView]:
    with tx() as conn:
        return [s.ProjectView(**r) for r in conn.execute(
            """SELECT p.*, (SELECT count(*) FROM datasets d WHERE d.project_id = p.id) AS dataset_count,
                      (SELECT count(*) FROM runs r WHERE r.project_id = p.id) AS run_count
                 FROM projects p WHERE p.tenant_id = %s ORDER BY p.created_at DESC LIMIT 200""", (principal.tenant_id,)).fetchall()]


@app.post("/api/v1/projects", status_code=201)
def create_project(body: s.ProjectCreate, principal: Current) -> s.ProjectView:
    require(principal, *EDIT)
    with tx() as conn:
        row = conn.execute("INSERT INTO projects (tenant_id, name, created_by) VALUES (%s, %s, %s) RETURNING *",
                           (principal.tenant_id, body.name.strip() or "Untitled", principal.user_id)).fetchone()
        audit(conn, principal.tenant_id, principal.user_id, "project.create", "project", row["id"])
    return s.ProjectView(**row, dataset_count=0, run_count=0)


def _format_of(filename: str) -> FileFormat:
    found = format_of(filename)
    if found is None:
        raise LunaError(ErrorCode.UNSUPPORTED_FORMAT, refusal(filename))
    return found


def _clean_name(filename: str) -> str:
    name = "".join(c for c in filename if unicodedata.category(c)[0] != "C").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name[:200] or "Untitled"


@app.post("/api/v1/uploads", status_code=201)
def create_upload(body: s.UploadCreate, principal: Current) -> s.UploadTicket:
    require(principal, *EDIT)
    file_format = _format_of(body.filename)
    if body.bytes > LIMITS.max_upload_bytes:
        raise LunaError(ErrorCode.LIMIT_EXCEEDED, f"Files can be up to {LIMITS.max_upload_bytes // 1024 ** 2} MB.")
    upload_id = uuid.uuid4()
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM projects WHERE id = %s AND tenant_id = %s", (body.project_id, principal.tenant_id)).fetchone(), "project")
        conn.execute("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (principal.tenant_id,))  # serialize quota checks
        totals = usage(conn, principal.tenant_id)
        if totals["used_bytes"] + body.bytes > totals["quota_bytes"]:
            raise LunaError(ErrorCode.QUOTA_EXCEEDED, "This upload would exceed your storage quota. Delete a dataset or ask an admin.",
                            details={"used_bytes": int(totals["used_bytes"]), "quota_bytes": totals["quota_bytes"]})
        row = conn.execute(
            "INSERT INTO uploads (id, tenant_id, project_id, dataset_name, file_format, declared_bytes, storage_key, created_by, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s)) RETURNING expires_at",
            (upload_id, principal.tenant_id, body.project_id, _clean_name(body.filename), file_format, body.bytes,
             f"t/{principal.tenant_id}/quarantine/{upload_id}", principal.user_id, UPLOAD_TTL),
        ).fetchone()
        audit(conn, principal.tenant_id, principal.user_id, "upload.reserve", "upload", upload_id, {"bytes": body.bytes})
    token, _ = signing.issue("upload", str(upload_id), principal.tenant_id, principal.user_id, UPLOAD_TTL)
    return s.UploadTicket(id=upload_id, upload_token=token, expires_at=row["expires_at"], max_bytes=body.bytes)


class _BodyReader:
    """Presents an async request body as the blocking file object the storage client reads."""

    def __init__(self, request: Request, loop: asyncio.AbstractEventLoop):
        self._chunks, self._loop, self._buffer, self._done = request.stream(), loop, b"", False
        self._deadline = loop.time() + UPLOAD_TTL

    async def _next(self) -> bytes | None:
        try:
            async with asyncio.timeout_at(self._deadline):
                return await anext(self._chunks, None)
        except TimeoutError:
            raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "This upload took too long. Start it again.") from None

    def read(self, size: int = -1) -> bytes:
        while not self._done and (size < 0 or len(self._buffer) < size):
            chunk = asyncio.run_coroutine_threadsafe(self._next(), self._loop).result()
            if chunk is None:
                self._done = True
            else:
                self._buffer += chunk
        size = len(self._buffer) if size < 0 else size
        out, self._buffer = self._buffer[:size], self._buffer[size:]
        return out


@app.put("/api/v1/uploads/{upload_id}/content", openapi_extra={
    "requestBody": {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def put_content(upload_id: uuid.UUID, request: Request, principal: Current, x_upload_token: Annotated[str, Header()]) -> s.UploadReceived:
    if signing.verify(x_upload_token, "upload", principal.tenant_id, principal.user_id) != str(upload_id):
        raise LunaError(ErrorCode.FORBIDDEN, "This upload link is for a different file.")

    def reserve() -> dict:
        with tx() as conn:
            row = one(conn.execute("SELECT * FROM uploads WHERE id = %s AND tenant_id = %s", (upload_id, principal.tenant_id)).fetchone(), "upload")
        if row["status"] not in ("reserved", "received"):
            raise LunaError(ErrorCode.CONFLICT, "This upload is already finished.")
        return row

    row = await asyncio.to_thread(reserve)
    reader = _BodyReader(request, asyncio.get_running_loop())
    # Each transfer gets its own object, so a late retry can never change bytes that were already accepted.
    key = f"t/{principal.tenant_id}/quarantine/{upload_id}/{uuid.uuid4()}"
    with transfers.slot(principal.tenant_id, str(upload_id)):
        size, digest = await transfers.run(storage().put_stream, key, reader, row["declared_bytes"])

    def record() -> str | None:
        """Accept these bytes. Returns the object they replace, or this one if the upload already finished."""
        with tx() as conn:
            before = conn.execute("SELECT status, storage_key FROM uploads WHERE id = %s AND tenant_id = %s FOR UPDATE", (upload_id, principal.tenant_id)).fetchone()
            if before["status"] not in ("reserved", "received"):
                return key
            conn.execute("UPDATE uploads SET status = 'received', storage_key = %s, received_bytes = %s, received_sha256 = %s WHERE id = %s",
                         (key, size, digest, upload_id))
            return before["storage_key"] if before["status"] == "received" else None

    unused = await asyncio.to_thread(record)
    if unused:
        await asyncio.to_thread(storage().delete, unused)
    if unused == key:
        raise LunaError(ErrorCode.CONFLICT, "This upload is already finished.")
    return s.UploadReceived(bytes=size, sha256=digest)


@app.post("/api/v1/uploads/{upload_id}/complete", status_code=201)
def complete_upload(upload_id: uuid.UUID, body: s.UploadComplete, principal: Current) -> s.DatasetVersionView:
    require(principal, *EDIT)
    with tx() as conn:
        up = one(conn.execute("SELECT * FROM uploads WHERE id = %s AND tenant_id = %s FOR UPDATE", (upload_id, principal.tenant_id)).fetchone(), "upload")
        if up["status"] == "completed":
            row = conn.execute("SELECT id FROM dataset_versions WHERE upload_id = %s", (upload_id,)).fetchone()
            return s.DatasetVersionView(**dataset_version(conn, principal.tenant_id, row["id"]))
        if up["status"] == "expired" or up["expires_at"] < datetime.now(UTC):
            raise LunaError(ErrorCode.CAPABILITY_EXPIRED, "This upload expired. Start it again.")
        if up["status"] != "received":
            raise LunaError(ErrorCode.CONFLICT, "No file has arrived for this upload yet.")
        if (up["received_bytes"], up["received_sha256"]) != (body.bytes, body.sha256) or body.bytes != up["declared_bytes"]:
            raise LunaError(ErrorCode.CHECKSUM_MISMATCH, "The file that arrived does not match the one you selected. Upload it again.")
        dataset = conn.execute(
            "INSERT INTO datasets (tenant_id, project_id, name) VALUES (%s, %s, %s)"
            " ON CONFLICT (tenant_id, project_id, name) DO UPDATE SET name = excluded.name RETURNING id",
            (principal.tenant_id, up["project_id"], up["dataset_name"]),
        ).fetchone()
        version = conn.execute(
            """INSERT INTO dataset_versions (tenant_id, dataset_id, upload_id, number, file_format, bytes, sha256, storage_key, created_by)
               SELECT %s, %s, %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s, %s FROM dataset_versions WHERE dataset_id = %s RETURNING id""",
            (principal.tenant_id, dataset["id"], upload_id, up["file_format"], body.bytes, body.sha256, up["storage_key"], principal.user_id, dataset["id"]),
        ).fetchone()
        conn.execute("UPDATE uploads SET status = 'completed' WHERE id = %s", (upload_id,))
        enqueue(conn, principal.tenant_id, "start_intake", str(version["id"]))
        audit(conn, principal.tenant_id, principal.user_id, "upload.complete", "dataset_version", version["id"], {"bytes": body.bytes, "sha256": body.sha256})
        return s.DatasetVersionView(**dataset_version(conn, principal.tenant_id, version["id"]))


@app.get("/api/v1/projects/{project_id}/datasets")
def list_datasets(project_id: uuid.UUID, principal: Current) -> list[s.DatasetVersionView]:
    with tx() as conn:
        return [s.DatasetVersionView(**r) for r in conn.execute(
            "SELECT v.*, d.name AS dataset_name FROM dataset_versions v JOIN datasets d ON d.tenant_id = v.tenant_id AND d.id = v.dataset_id"
            " WHERE d.project_id = %s AND v.tenant_id = %s ORDER BY v.created_at DESC LIMIT 200", (project_id, principal.tenant_id)).fetchall()]


@app.get("/api/v1/dataset-versions/{version_id}")
def get_dataset(version_id: uuid.UUID, principal: Current) -> s.DatasetVersionView:
    with tx() as conn:
        return s.DatasetVersionView(**dataset_version(conn, principal.tenant_id, version_id))


@app.delete("/api/v1/dataset-versions/{version_id}", status_code=202)
def delete_dataset(
    version_id: uuid.UUID, principal: Current,
    with_combined: Annotated[bool, Query(description="Also delete the files combined from this one. Without it, the request is refused when there are any.")] = False,
) -> s.DeletionView:
    """Revoke access now, then remove the source bytes and everything derived from them."""
    require(principal, *EDIT)
    with tx() as conn:
        dataset_version(conn, principal.tenant_id, version_id)
        request_deletion(conn, principal, version_id, with_combined)
        row = conn.execute("SELECT * FROM deletions WHERE dataset_version_id = %s AND tenant_id = %s", (version_id, principal.tenant_id)).fetchone()
    return s.DeletionView(**row)


@app.get("/api/v1/dataset-versions/{version_id}/deletion")
def get_deletion(version_id: uuid.UUID, principal: Current) -> s.DeletionView:
    with tx() as conn:
        return s.DeletionView(**one(conn.execute(
            "SELECT * FROM deletions WHERE dataset_version_id = %s AND tenant_id = %s", (version_id, principal.tenant_id)).fetchone(), "deletion"))


# --- runs -------------------------------------------------------------------------------------

@app.post("/api/v1/runs", status_code=202)
def create_run(body: s.RunCreate, principal: Current) -> s.RunAccepted:
    require(principal, *EDIT)
    with tx() as conn:
        return s.RunAccepted(**start_run(conn, principal.tenant_id, principal.user_id, body))


@app.get("/api/v1/runs")
def list_runs(
    principal: Current, project_id: uuid.UUID | None = None, dataset_version_id: uuid.UUID | None = None,
    status: Annotated[list[str] | None, Query(max_length=12)] = None, mode: Literal["luna", "template", "models"] | None = None, q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[s.RunListItem]:
    pattern = None if not q else "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with tx() as conn:
        rows = conn.execute(
            RUN_LIST + """ WHERE r.tenant_id = %(t)s AND (%(p)s::uuid IS NULL OR r.project_id = %(p)s)
                 AND (%(v)s::uuid IS NULL OR r.dataset_version_id = %(v)s) AND (%(s)s::text[] IS NULL OR r.status = ANY(%(s)s)) AND (%(m)s::text IS NULL OR r.mode = %(m)s)
                 AND (%(q)s::text IS NULL OR d.name ILIKE %(q)s OR r.id::text ILIKE %(q)s) ORDER BY r.created_at DESC LIMIT %(l)s""",
            {"t": principal.tenant_id, "p": project_id, "v": dataset_version_id, "s": status, "m": mode, "q": pattern, "l": limit},
        ).fetchall()
    return [s.RunListItem(**r) for r in rows]


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: uuid.UUID, principal: Current) -> s.RunView:
    with tx() as conn:
        return s.RunView(**run_view(conn, principal, run_id))


@app.post("/api/v1/runs/{run_id}/commands", status_code=202)
def command(run_id: uuid.UUID, body: s.CommandCreate, principal: Current) -> s.CommandView:
    with tx() as conn:
        return s.CommandView(**command_run(conn, principal, run_id, body.command_id, body.action, expected_revision=body.expected_revision, node_id=body.node_id))


# --- events -----------------------------------------------------------------------------------

def _events_after(tenant_id: str, run_id: uuid.UUID, after: int, limit: int = 200) -> tuple[list[dict], dict]:
    with tx() as conn:
        run = one(conn.execute("SELECT status, last_seq FROM runs WHERE id = %s AND tenant_id = %s", (run_id, tenant_id)).fetchone(), "run")
        rows = conn.execute("SELECT seq, type, data, created_at FROM run_events WHERE run_id = %s AND tenant_id = %s AND seq > %s ORDER BY seq LIMIT %s",
                            (run_id, tenant_id, after, limit)).fetchall()
    return rows, run


@app.get("/api/v1/runs/{run_id}/events/page")
def event_page(run_id: uuid.UUID, principal: Current, after: Annotated[int, Query(ge=0)] = 0) -> s.EventPage:
    """Bounded polling fallback for clients that cannot hold a stream open."""
    rows, run = _events_after(principal.tenant_id, run_id, after)
    return s.EventPage(events=[s.RunEvent(**r) for r in rows], last_seq=run["last_seq"], run_status=run["status"])


@app.get("/api/v1/runs/{run_id}/events", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
async def event_stream(
    run_id: uuid.UUID, request: Request, principal: Current, after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    cursor = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    _, run = await asyncio.to_thread(_events_after, principal.tenant_id, run_id, cursor, 1)

    async def stream() -> AsyncIterator[str]:
        nonlocal cursor
        yield "retry: 2000\n\n"
        if cursor > run["last_seq"]:  # a cursor from another run or a restored database
            cursor = run["last_seq"]
            yield f"id: {cursor}\nevent: reset\ndata: {{}}\n\n"
        ticks = 0
        while not await request.is_disconnected():
            if ticks % 8 == 0 and await asyncio.to_thread(load_principal, principal.token_hash) is None:
                yield "event: signed_out\ndata: {}\n\n"
                return
            rows, state = await asyncio.to_thread(_events_after, principal.tenant_id, run_id, cursor)
            for r in rows:
                cursor = r["seq"]
                body = json.dumps({"seq": r["seq"], "type": r["type"], "data": r["data"], "created_at": r["created_at"].isoformat()})
                yield f"id: {cursor}\nevent: run\ndata: {body}\n\n"
            if state["status"] in TERMINAL_RUN and cursor >= state["last_seq"]:
                yield f"id: {cursor}\nevent: end\ndata: {{}}\n\n"
                return
            ticks += 1
            if ticks % 20 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.6)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --- result views -----------------------------------------------------------------------------

@app.get("/api/v1/runs/{run_id}/profile")
def get_profile(run_id: uuid.UUID, principal: Current) -> ProfileView | None:
    return read_view(principal, run_id, "profile", ProfileView)


@app.get("/api/v1/runs/{run_id}/missingness")
def get_missingness(run_id: uuid.UUID, principal: Current) -> MissingnessView | None:
    return read_view(principal, run_id, "missingness", MissingnessView)


@app.get("/api/v1/runs/{run_id}/insights")
def get_insights(run_id: uuid.UUID, principal: Current) -> InsightsView | None:
    return read_insights(principal, run_id)


@app.get("/api/v1/runs/{run_id}/segments")
def get_segments(run_id: uuid.UUID, principal: Current) -> SegmentsView | None:
    return read_view(principal, run_id, "segments", SegmentsView)


@app.get("/api/v1/runs/{run_id}/parity")
def get_parity(run_id: uuid.UUID, principal: Current) -> ParityView | None:
    return read_view(principal, run_id, "parity", ParityView)


@app.get("/api/v1/runs/{run_id}/summary")
def get_summary(run_id: uuid.UUID, principal: Current) -> SummaryView | None:
    return read_view(principal, run_id, "summary", SummaryView)


@app.get("/api/v1/runs/{run_id}/cleaning")
def get_cleaning(run_id: uuid.UUID, principal: Current) -> list[CleaningView]:
    """Row examples are removed for anyone without row-level access; counts stay."""
    return read_cleaning(principal, run_id)


@app.get("/api/v1/runs/{run_id}/comparison")
def get_comparison(run_id: uuid.UUID, principal: Current, baseline: uuid.UUID | None = None) -> ComparisonView | None:
    """What changed since an earlier run: columns, row counts, control totals, gaps and model result."""
    return read_comparison(principal, run_id, baseline)


@app.get("/api/v1/runs/{run_id}/attempts")
def get_attempts(run_id: uuid.UUID, principal: Current) -> list[s.AttemptView]:
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
        return [s.AttemptView(**r) for r in conn.execute(
            "SELECT * FROM node_attempts WHERE run_id = %s AND tenant_id = %s ORDER BY started_at", (run_id, principal.tenant_id)).fetchall()]


# --- artifacts and downloads ------------------------------------------------------------------

DOWNLOADABLE = {"bundle", "cleaned_csv", "rejects", "summary", "insights", "profile", "missingness", "segments", "model_report", "parity"}


def _artifact_view(principal: Principal, row: dict) -> s.ArtifactView:
    allowed, offered = principal.may_read(row["sensitivity"], row["kind"]), row["kind"] in DOWNLOADABLE
    why = None if allowed and offered else "Kept inside DataFlowAI." if not offered else (
        "You need model-download access." if row["kind"] == "bundle" and not principal.can_download_models else "You need row-level data access.")
    return s.ArtifactView(**row, downloadable=allowed and offered, withheld_reason=why, contains_records=row["kind"] == "bundle" and row["sensitivity"] == "restricted")


@app.get("/api/v1/runs/{run_id}/artifacts")
def list_artifacts(run_id: uuid.UUID, principal: Current) -> list[s.ArtifactView]:
    with tx() as conn:
        one(conn.execute("SELECT 1 FROM runs WHERE id = %s AND tenant_id = %s", (run_id, principal.tenant_id)).fetchone(), "run")
        rows = conn.execute("SELECT * FROM artifacts WHERE run_id = %s AND tenant_id = %s AND deleted_at IS NULL ORDER BY created_at, name",
                            (run_id, principal.tenant_id)).fetchall()
    return [_artifact_view(principal, r) for r in rows]


def _authorized_artifact(conn, principal: Principal, artifact_id: str | uuid.UUID) -> dict:
    row = one(conn.execute("SELECT * FROM artifacts WHERE id = %s AND tenant_id = %s AND deleted_at IS NULL", (artifact_id, principal.tenant_id)).fetchone(), "file")
    view = _artifact_view(principal, row)
    if not view.downloadable:
        raise LunaError(ErrorCode.FORBIDDEN, view.withheld_reason or "You cannot download this file.")
    policy = tenant_policy(conn, principal.tenant_id)
    if (row["kind"] == "bundle" and not policy.allow_model_export) or (row["kind"] == "cleaned_csv" and not policy.allow_cleaned_export):
        raise LunaError(ErrorCode.POLICY_DENIED, "Your organization's policy does not allow this download.")
    return row


@app.post("/api/v1/artifacts/{artifact_id}/download")
def issue_download(artifact_id: uuid.UUID, principal: Current) -> s.DownloadTicket:
    with tx() as conn:
        row = _authorized_artifact(conn, principal, artifact_id)
        audit(conn, principal.tenant_id, principal.user_id, "artifact.download_issued", "artifact", artifact_id, {"kind": row["kind"], "sha256": row["sha256"]})
    token, expires = signing.issue("download", str(artifact_id), principal.tenant_id, principal.user_id, DOWNLOAD_TTL)
    return s.DownloadTicket(url=f"/api/v1/downloads/{token}", expires_at=datetime.fromtimestamp(expires, UTC))


@app.get("/api/v1/downloads/{token}", response_class=StreamingResponse)
def download(token: str, principal: Current) -> StreamingResponse:
    """Proxy the bytes so that revoking access takes effect immediately."""
    artifact_id = signing.verify(token, "download", principal.tenant_id, principal.user_id)
    with tx() as conn:
        row = _authorized_artifact(conn, principal, artifact_id)
        audit(conn, principal.tenant_id, principal.user_id, "artifact.downloaded", "artifact", artifact_id)
    base = ("dataflowai-" if row["kind"] == "bundle" else "") + re.sub(r"[^a-z0-9_.-]", "_", row["name"])
    filename = f"{str(row['run_id'])[:8]}-{base}"
    return StreamingResponse(storage().stream(row["storage_key"]), media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}", "Content-Length": str(row["bytes"]),
        "Content-Security-Policy": "sandbox", "X-Checksum-SHA256": row["sha256"],
    })


# --- organization library ----------------------------------------------------------------------

LIBRARY = """SELECT l.*, u.display_name AS saved_by, p.name AS project_name, d.name AS dataset_name, v.number AS dataset_version, a.run_id, to_jsonb(a) AS artifact
               FROM library_items l JOIN artifacts a ON a.tenant_id = l.tenant_id AND a.id = l.artifact_id AND a.deleted_at IS NULL
               JOIN runs r ON r.id = a.run_id JOIN projects p ON p.id = r.project_id JOIN dataset_versions v ON v.id = r.dataset_version_id
               JOIN datasets d ON d.id = v.dataset_id JOIN users u ON u.id = l.saved_by WHERE l.tenant_id = %s"""


def _library(conn, principal: Principal, item_id: uuid.UUID | None = None) -> list[s.LibraryItem]:
    rows = conn.execute(LIBRARY + " AND (%s::uuid IS NULL OR l.id = %s) ORDER BY l.saved_at DESC LIMIT 200", (principal.tenant_id, item_id, item_id)).fetchall()
    return [s.LibraryItem(**{**r, "artifact": _artifact_view(principal, r["artifact"])}) for r in rows]


@app.get("/api/v1/library")
def list_library(principal: Current) -> list[s.LibraryItem]:
    """Outputs saved for the whole organization. Seeing an entry does not grant its download."""
    with tx() as conn:
        return _library(conn, principal)


@app.post("/api/v1/library", status_code=201)
def save_to_library(body: s.LibrarySave, principal: Current) -> s.LibraryItem:
    require(principal, *EDIT)
    with tx() as conn:
        row = one(conn.execute("SELECT kind FROM artifacts WHERE id = %s AND tenant_id = %s AND deleted_at IS NULL FOR SHARE",
                               (body.artifact_id, principal.tenant_id)).fetchone(), "file")
        if row["kind"] not in DOWNLOADABLE:
            raise LunaError(ErrorCode.VALIDATION_FAILED, "This file is internal to the run and cannot be saved.")
        item = conn.execute(
            "INSERT INTO library_items (tenant_id, artifact_id, name, note, saved_by) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, artifact_id) DO NOTHING RETURNING id",
            (principal.tenant_id, body.artifact_id, body.name.strip() or "Untitled", body.note.strip(), principal.user_id)).fetchone()
        if item is None:
            raise LunaError(ErrorCode.CONFLICT, "This file is already in your organization's library.")
        audit(conn, principal.tenant_id, principal.user_id, "library.save", "artifact", body.artifact_id)
        return _library(conn, principal, item["id"])[0]


@app.put("/api/v1/library/{item_id}")
def edit_library(item_id: uuid.UUID, body: s.LibraryEdit, principal: Current) -> s.LibraryItem:
    require(principal, *EDIT)
    with tx() as conn:
        conn.execute("UPDATE library_items SET name = %s, note = %s WHERE id = %s AND tenant_id = %s",
                     (body.name.strip() or "Untitled", body.note.strip(), item_id, principal.tenant_id))
        items = _library(conn, principal, item_id)
        audit(conn, principal.tenant_id, principal.user_id, "library.edit", "library_item", item_id)
        return one(items[0] if items else None, "library entry")  # type: ignore[arg-type,return-value]


@app.delete("/api/v1/library/{item_id}", status_code=204)
def remove_from_library(item_id: uuid.UUID, principal: Current) -> None:
    """Takes the entry out of the library. The run keeps its file."""
    require(principal, *EDIT)
    with tx() as conn:
        one(conn.execute("DELETE FROM library_items WHERE id = %s AND tenant_id = %s RETURNING id", (item_id, principal.tenant_id)).fetchone(), "library entry")
        audit(conn, principal.tenant_id, principal.user_id, "library.remove", "library_item", item_id)


# --- workflow builder -------------------------------------------------------------------------

@app.get("/api/v1/templates")
def list_templates(principal: Current) -> list[s.TemplateView]:
    with tx() as conn:
        ids = conn.execute("SELECT id FROM workflow_templates WHERE tenant_id = %s ORDER BY updated_at DESC LIMIT 100", (principal.tenant_id,)).fetchall()
        return [s.TemplateView(**template_view(conn, principal.tenant_id, r["id"])) for r in ids]


@app.post("/api/v1/templates", status_code=201)
def create_template(body: s.TemplateCreate, principal: Current) -> s.TemplateView:
    """Start a draft from a run's plan, an earlier revision, or the two mandatory stages."""
    require(principal, *EDIT)
    with tx() as conn:
        graph = bootstrap_graph().model_dump(mode="json")
        if body.from_run_id:
            graph = one(conn.execute("SELECT p.graph FROM runs r JOIN plan_revisions p ON p.id = r.plan_revision_id AND p.tenant_id = r.tenant_id"
                                     " WHERE r.id = %s AND r.tenant_id = %s AND r.purged_at IS NULL", (body.from_run_id, principal.tenant_id)).fetchone(), "run")["graph"]
        elif body.from_revision_id:
            graph = one(conn.execute("SELECT graph FROM plan_revisions WHERE id = %s AND tenant_id = %s", (body.from_revision_id, principal.tenant_id)).fetchone(), "workflow revision")["graph"]
        return s.TemplateView(**create_draft(conn, principal, body.name, Graph.model_validate(graph)))


@app.get("/api/v1/templates/{template_id}")
def get_template(template_id: uuid.UUID, principal: Current) -> s.TemplateView:
    with tx() as conn:
        return s.TemplateView(**template_view(conn, principal.tenant_id, template_id))


@app.put("/api/v1/templates/{template_id}/draft")
def update_draft(template_id: uuid.UUID, body: s.DraftUpdate, principal: Current) -> s.TemplateView:
    """Save work in progress. A draft may be invalid; publishing may not."""
    require(principal, *EDIT)
    with tx() as conn:
        template_view(conn, principal.tenant_id, template_id)
        changed = conn.execute(
            "UPDATE workflow_templates SET draft_graph = %s, name = coalesce(%s, name), draft_revision = draft_revision + 1, updated_at = now()"
            " WHERE id = %s AND tenant_id = %s AND draft_revision = %s",
            (Jsonb(body.graph.model_dump(mode="json")), body.name, template_id, principal.tenant_id, body.expected_revision),
        ).rowcount
        if not changed:
            raise LunaError(ErrorCode.CONFLICT, "Someone else saved this workflow first. Reload to see their version.")
        return s.TemplateView(**template_view(conn, principal.tenant_id, template_id))


@app.post("/api/v1/templates/validate")
def validate(body: s.ValidateRequest, principal: Current) -> s.ValidationView:
    with tx() as conn:
        columns = None
        if body.dataset_version_id:
            version = dataset_version(conn, principal.tenant_id, body.dataset_version_id)
            columns = (version["inspection"] or {}).get("columns")
        policy = tenant_policy(conn, principal.tenant_id)
    result = compile_graph(body.graph, CompileContext(policy=policy, limits=LIMITS, budget=body.budget, data_contract=body.data_contract,
                                                      prediction_contract=body.prediction_contract, columns=columns))
    seconds = sum(REGISTRY[n.kind].timeout_seconds for n in result.plan.graph.nodes) if result.plan else None
    return s.ValidationView(valid=result.ok, diagnostics=result.diagnostics, digest=result.plan.digest if result.plan else None,
                            estimated_cost_units=result.plan.estimated_cost_units if result.plan else None, estimated_max_seconds=seconds)


@app.post("/api/v1/templates/{template_id}/publish", status_code=201)
def publish(template_id: uuid.UUID, body: s.PublishDraft, principal: Current) -> s.TemplateView:
    """Freeze the draft as an immutable revision. Dataset-specific checks run again when a run starts."""
    require(principal, *EDIT)
    with tx() as conn:
        row = one(conn.execute("SELECT * FROM workflow_templates WHERE id = %s AND tenant_id = %s FOR UPDATE", (template_id, principal.tenant_id)).fetchone(), "workflow")
        if row["draft_revision"] != body.expected_revision:
            raise LunaError(ErrorCode.CONFLICT, "This workflow changed since you loaded it. Reload and check it before publishing.")
        result = compile_graph(Graph.model_validate(row["draft_graph"]), CompileContext(policy=tenant_policy(conn, principal.tenant_id), limits=LIMITS))
        # A workflow may be published without a prediction objective; the run supplies and re-checks it.
        blocking = [d for d in result.diagnostics if d.severity == "error" and d.code not in ("NO_PREDICTION_CONTRACT", "GROUP_REQUIRED")]
        if blocking:
            raise_invalid(result.model_copy(update={"diagnostics": blocking}))
        graph = Graph.model_validate(row["draft_graph"])
        graph = result.plan.graph if result.plan else _normalized(graph)
        digest = graph.digest()
        latest = conn.execute("SELECT digest FROM plan_revisions WHERE template_id = %s ORDER BY number DESC LIMIT 1", (template_id,)).fetchone()
        if not latest or latest["digest"] != digest:
            conn.execute(
                "INSERT INTO plan_revisions (tenant_id, source, template_id, number, graph, digest, previous_digest, created_by)"
                " SELECT %s, 'template', %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s FROM plan_revisions WHERE template_id = %s",
                (principal.tenant_id, template_id, Jsonb(graph.model_dump(mode="json")), digest, latest["digest"] if latest else None, principal.user_id, template_id),
            )
            audit(conn, principal.tenant_id, principal.user_id, "template.publish", "template", template_id, {"digest": digest})
        return s.TemplateView(**template_view(conn, principal.tenant_id, template_id))


def _normalized(graph: Graph) -> Graph:
    nodes = [n.model_copy(update={"params": REGISTRY[n.kind].params_model.model_validate(n.params).model_dump(mode="json")}) for n in graph.nodes]
    return graph.model_copy(update={"nodes": nodes})


# --- operations -------------------------------------------------------------------------------

@app.get("/api/v1/operations")
def operations(principal: Current) -> s.OperationsView:
    require(principal, *OPERATE)
    with tx() as conn:
        def counts(sql: str) -> dict[str, int]:
            return {r["k"]: r["n"] for r in conn.execute(sql, (principal.tenant_id,)).fetchall()}

        runs = counts("SELECT status AS k, count(*) AS n FROM runs WHERE tenant_id = %s GROUP BY 1")
        attempts = counts("SELECT outcome AS k, count(*) AS n FROM node_attempts WHERE tenant_id = %s AND started_at > now() - interval '1 day' GROUP BY 1")
        waiting = conn.execute("SELECT count(*) AS n, extract(epoch FROM now() - min(created_at))::float AS age FROM outbox WHERE tenant_id = %s AND done_at IS NULL",
                               (principal.tenant_id,)).fetchone()
        p95 = conn.execute("SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY queue_seconds) AS p FROM node_attempts"
                           " WHERE tenant_id = %s AND started_at > now() - interval '1 day'", (principal.tenant_id,)).fetchone()["p"]
        reviews = conn.execute("SELECT count(*) AS n FROM reviews WHERE tenant_id = %s AND status = 'open'", (principal.tenant_id,)).fetchone()["n"]
        workers = conn.execute("SELECT worker, queues, seen_at, seen_at > now() - interval '30 seconds' AS healthy FROM worker_heartbeats"
                               " WHERE seen_at > now() - interval '1 hour' ORDER BY seen_at DESC").fetchall()
        stored = usage(conn, principal.tenant_id)["used_bytes"]
    live = {q for w in workers if w["healthy"] for q in w["queues"]}
    return s.OperationsView(
        runs_by_status=runs, outbox_waiting=waiting["n"], outbox_oldest_seconds=waiting["age"], open_reviews=reviews, attempts_last_day=attempts,
        queue_seconds_p95=p95, stored_bytes=stored, workers=[s.WorkerView(**w) for w in workers],
        missing_queues=sorted({"orchestration", "control", "ingest", "train", "explore", "memory", "agent", "tools", *(["connect"] if connector_settings().allow else [])} - live),
    )


@app.get("/api/v1/audit")
def audit_log(principal: Current, before: Annotated[int | None, Query(ge=1)] = None, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[s.AuditView]:
    require(principal, *AUDIT)
    with tx() as conn:
        return [s.AuditView(**r) for r in conn.execute(
            "SELECT a.*, u.display_name AS actor FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id"
            " WHERE a.tenant_id = %s AND (%s::bigint IS NULL OR a.id < %s) ORDER BY a.id DESC LIMIT %s", (principal.tenant_id, before, before, limit)).fetchall()]

