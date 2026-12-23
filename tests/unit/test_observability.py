"""Traces, metrics, logs and Temporal histories carry ids, codes and numbers, and nothing people wrote."""

import asyncio
import base64
import contextlib
import io
import json
import logging
import re
import threading
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from temporalio import activity
from temporalio.testing import ActivityEnvironment

from luna_activities import boundary
from luna_domain.errors import ErrorCode, LunaError
from luna_platform import health, logs, scanner, telemetry
from luna_platform.settings import load_settings, settings
from luna_workflows.messages import ImportRef, RunRef
from unit.test_platform import BASE

SECRET = "Quarterly salaries.csv for ana@example.com"
RUN = "0b2f6c1e-7d3a-4f5b-9c8d-1e2f3a4b5c6d"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name, value in BASE.items():
        monkeypatch.setenv(name, value)
    settings.cache_clear()
    yield
    settings.cache_clear()


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    made = telemetry.Telemetry("test", exporter, None, batch=False)
    monkeypatch.setattr(telemetry, "_telemetry", lambda: made)
    return exporter


@activity.defn
@boundary.safe_activity
async def fails(_: RunRef) -> None:
    with telemetry.span("job", job="profile"):
        raise LunaError(ErrorCode.STRUCTURE_INVALID, f"Cannot read {SECRET}")


@activity.defn
@boundary.safe_activity
async def crashes(_: RunRef) -> None:
    raise ValueError(SECRET)


# --- spans ------------------------------------------------------------------------------------

@pytest.mark.parametrize("work,code", [(fails, "structure_invalid"), (crashes, "internal")])
async def test_a_failed_activity_leaves_codes_only(spans, caplog, work, code):
    with caplog.at_level(logging.INFO), pytest.raises(Exception) as stopped:
        await ActivityEnvironment().run(work, RunRef("t", RUN))
    assert SECRET not in str(stopped.value)
    found = spans.get_finished_spans()
    assert found and all(f"{s.context.trace_id:032x}" == RUN.replace("-", "") for s in found)
    assert found[-1].attributes["luna.code"] == code and found[-1].attributes["luna.run_id"] == RUN
    written = "".join(s.to_json() for s in found) + "".join(logs.JsonFormatter().format(r) for r in caplog.records)
    for word in ("salaries", "ana@", "Quarterly", "Cannot read"):
        assert word not in written
    assert not any(s.events for s in found)  # an exception event would quote its message


def test_only_listed_attributes_of_the_right_shape_are_kept():
    with pytest.raises(KeyError):
        telemetry.allowed({"file_name": "x"})
    assert telemetry.allowed({"code": SECRET, "run_id": "salaries", "route": "/api/v1/runs?q=ana", "model": "a b", "status": "200", "attempt": True}) == {}
    assert telemetry.allowed({"code": "internal", "run_id": RUN, "status": 200, "outcome": None}) == {"luna.code": "internal", "luna.run_id": RUN, "luna.status": 200}
    with pytest.raises(KeyError):
        telemetry.measure("luna.job.duration", 1, run_id=RUN)


def test_a_run_and_its_parts_form_one_trace(spans):
    with telemetry.span("activity", RUN, activity="plan_run"), telemetry.span("job", job="profile"):
        telemetry.past("model call", None, 1, 2, purpose="plan", model="openai/x", failed="timeout")
    telemetry.past("run", RUN, 1, 3, root=True, run_id=RUN)
    by_name = {s.name: s for s in spans.get_finished_spans()}
    root = by_name["run"]
    assert root.parent is None and root.end_time - root.start_time == 2_000_000_000
    assert by_name["activity"].parent.span_id == root.context.span_id
    assert by_name["model call"].parent.span_id == by_name["job"].context.span_id
    assert len({s.context.trace_id for s in by_name.values()}) == 1


def test_a_request_trace_has_the_id_people_see(spans):
    given = uuid.uuid4().hex
    with telemetry.request_span(given, "GET") as span:
        span.note(route="/api/v1/runs/{run_id}", status=500)
        span.fail("internal")
    seen = spans.get_finished_spans()[0]
    assert f"{seen.context.trace_id:032x}" == given and seen.parent is None and not seen.status.is_ok


def test_libraries_that_trace_themselves_reach_no_exporter(spans):
    from opentelemetry import trace

    with telemetry.span("activity", RUN), trace.get_tracer("some.library").start_as_current_span(SECRET):
        pass
    assert [s.name for s in spans.get_finished_spans()] == ["activity"]


def test_what_a_collector_receives(monkeypatch):
    received = {}

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            import gzip

            body = self.rfile.read(int(self.headers["content-length"]))
            received[self.path] = gzip.decompress(body) if self.headers.get("content-encoding") == "gzip" else body
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUNA_OTEL_URL", f"http://127.0.0.1:{server.server_port}/")
    settings.cache_clear()
    telemetry._telemetry.cache_clear()
    try:
        with telemetry.span("deliver", RUN, topic="start_run"):
            telemetry.measure("luna.component.up", 1, component="queue.ingest")
            telemetry.measure("luna.job.duration", 1.5, job="profile", outcome="ok")
        made = telemetry._telemetry()
        made.traces.force_flush()
        made.meters.force_flush()
        made.meters.shutdown()
    finally:
        telemetry._telemetry.cache_clear()
        server.shutdown()
    spans = ExportTraceServiceRequest.FromString(received["/v1/traces"]).resource_spans[0]
    assert {a.key: a.value.string_value for a in spans.resource.attributes} == {"service.name": "dataflowai-api"}
    assert spans.scope_spans[0].spans[0].trace_id.hex() == RUN.replace("-", "")
    metrics = ExportMetricsServiceRequest.FromString(received["/v1/metrics"]).resource_metrics[0].scope_metrics[0].metrics
    assert {m.name for m in metrics} == {"luna.component.up", "luna.job.duration"}


@pytest.mark.parametrize("url", ["collector:4318", "ftp://collector", "http://user:pass@collector", "http://collector/?key=1"])
def test_a_wrong_collector_address_stops_the_start(monkeypatch, url):
    monkeypatch.setenv("LUNA_OTEL_URL", url)
    with pytest.raises(RuntimeError):
        load_settings()


# --- logs -------------------------------------------------------------------------------------

def test_log_lines_say_which_request_or_run_they_belong_to():
    record = logging.LogRecord("luna.x", logging.INFO, "", 0, "something_happened", (), None)
    with logs.bound(request_id="r", run_id=None), logs.bound(run_id=RUN):
        line = json.loads(logs.JsonFormatter().format(record))
    assert line["request_id"] == "r" and line["run_id"] == RUN
    assert "run_id" not in json.loads(logs.JsonFormatter().format(record))


def test_a_delivery_leads_from_the_request_to_the_work_it_started(monkeypatch):
    from luna_api import dispatcher

    request = uuid.uuid4().hex
    item = {"id": 1, "topic": "start_run", "key": RUN, "attempts": 1, "created_at": datetime.now(UTC), "payload": {"request_id": request}}
    batches, answers, finished, lines = [[item], [item]], [OSError(SECRET), None], [], io.StringIO()

    def claim():
        if not batches:
            raise asyncio.CancelledError
        return batches.pop()

    async def deliver(_client, _item):
        if answer := answers.pop(0):
            raise answer

    monkeypatch.setattr(dispatcher, "_claim", claim)
    monkeypatch.setattr(dispatcher, "deliver", deliver)
    monkeypatch.setattr(dispatcher, "_finish", lambda _item, error: finished.append(error))
    handler = logging.StreamHandler(lines)
    handler.setFormatter(logs.JsonFormatter())
    monkeypatch.setattr(dispatcher.log, "handlers", [handler])
    monkeypatch.setattr(dispatcher.log, "level", logging.INFO)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(dispatcher.relay(None))
    said = [json.loads(line) for line in lines.getvalue().splitlines()]
    assert finished == ["OSError", None]
    assert [line["request_id"] for line in said] == [request] * 2 and [line["key"] for line in said] == [RUN] * 2
    assert SECRET not in lines.getvalue()


# --- the way into Temporal's dashboard --------------------------------------------------------

def test_the_web_server_lets_only_reads_through_to_temporal_and_only_after_asking():
    conf = (Path(__file__).parents[2] / "infra/docker/nginx.conf").read_text(encoding="utf-8")
    gate = re.search(r"location /temporal/ \{\n(.*?)\n  \}", conf, re.S).group(1)
    for rule in ("limit_except GET { deny all; }", "auth_request /temporal-access;", 'proxy_set_header Cookie "";', "proxy_hide_header Set-Cookie;"):
        assert rule in gate
    assert conf.count("proxy_pass http://temporal_ui") == 1 == gate.count("proxy_pass http://temporal_ui")
    assert "add_header" not in gate  # one here would drop every security header the server sets
    theirs, ours = re.search(r'map \$uri \$content_policy \{\n\s+\S+ "([^"]+)";\n\s+default "([^"]+)";', conf).groups()
    assert "unsafe" not in ours.split("script-src")[1].split(";")[0]
    assert "'self'" not in theirs and "/api" not in theirs
    assert all(source.endswith("/temporal/") for source in re.findall(r"\$http_host(\S+?)[ ;]", theirs + ";"))


# --- Temporal ---------------------------------------------------------------------------------

UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CODE = r"[a-z][a-z0-9_-]{0,39}"
SHAPES = {name: UUID for name in ("tenant_id", "run_id", "dataset_version_id", "command_id")} | {"digest": r"[0-9a-f]{64}"} | {
    name: CODE for name in ("id", "node_id", "kind", "queue", "parents", "phase", "state", "status", "outcome", "action", "error_code", "")}
REASONS = {"The run was stopped.", "The run could not continue.", "An earlier stage it depends on did not finish.", "The run's time budget was used up."}


def leaves(value, name=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item, name)
    elif isinstance(value, str):
        yield name, value


def payloads(value):
    if isinstance(value, dict):
        if "metadata" in value and isinstance(value.get("data"), str):
            yield json.loads(base64.b64decode(value["data"]))
        for item in value.values():
            yield from payloads(item)
    elif isinstance(value, list):
        for item in value:
            yield from payloads(item)


@pytest.mark.parametrize("history", sorted((Path(__file__).parents[1] / "replay/histories").glob("*.json")), ids=lambda p: p.stem)
def test_histories_hold_ids_and_codes_only(history):
    """Developers can read these in Temporal's dashboard."""
    seen = 0
    for payload in payloads(json.loads(history.read_text(encoding="utf-8"))):
        for name, text in leaves(payload):
            seen += 1
            # Histories made with a scripted run use one letter in place of an ID or a digest.
            assert text in REASONS if name == "reason" else re.fullmatch(SHAPES[name] + "|[a-z]", text), (name, text)
    assert seen


# --- scanner and checks -----------------------------------------------------------------------

@pytest.mark.parametrize("reply,published", [
    (b"ClamAV 1.5.5/28210/Sun Dec 13 06:26:32 2026\0", datetime(2026, 12, 13, 6, 26, 32, tzinfo=UTC)), (b"ClamAV 1.5.5\0", None)])
def test_signature_age_comes_from_the_scanner(reply, published):
    import socket

    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        with conn:
            conn.recv(64)
            conn.sendall(reply)

    threading.Thread(target=serve, daemon=True).start()
    assert scanner.signatures(f"127.0.0.1:{listener.getsockname()[1]}") == ("ClamAV 1.5.5", published)


async def test_a_check_reports_a_code_and_never_the_message():
    async def broken():
        raise OSError(SECRET)

    async def silent():
        raise health.Down("no_worker", {"workers": 0})

    assert (await health.check(broken)) == health.Checked("down", "no_answer")
    assert (await health.check(silent)) == health.Checked("down", "no_worker", None, {"workers": 0})


async def test_connections_that_are_turned_off_are_not_a_missing_connector(monkeypatch):
    assert "queue.connect" in health.checks(None)
    monkeypatch.setenv("LUNA_CONNECTOR_ALLOW", "")
    settings.cache_clear()
    assert (await health.check(health.checks(None)["queue.connect"])).state == "off"
    monkeypatch.setenv("LUNA_CONNECTOR_ALLOW", "*")
    settings.cache_clear()
    assert (await health.check(health.checks(None)["queue.connect"])).state == "down"  # no Temporal to ask here


@pytest.mark.parametrize("answer,ended", [("imported", ("committed", None)), (ErrorCode.SOURCE_LOGIN_FAILED, ("failed", "source_login_failed"))])
async def test_an_import_that_fails_without_raising_is_recorded_as_failed(monkeypatch, spans, answer, ended):
    from luna_activities import connect

    def run_import(_ref, _stop):
        if isinstance(answer, ErrorCode):
            raise LunaError(answer, SECRET)
        return answer

    kept = []
    monkeypatch.setattr(connect, "run_import", run_import)
    monkeypatch.setattr(connect, "_close", lambda *_: None)
    monkeypatch.setattr(boundary, "tx", contextlib.nullcontext)
    monkeypatch.setattr(boundary.worklog, "begin", lambda _conn, *about: kept.append(about[:3]) or "record")
    monkeypatch.setattr(boundary.worklog, "end", lambda _conn, record, outcome, code=None: kept.append((outcome, code)))
    result = await ActivityEnvironment().run(connect.import_source, ImportRef("t", RUN))
    assert result == ("failed" if ended[1] else "imported")
    assert kept == [("t", "import_source", RUN), ended]
    assert spans.get_finished_spans()[-1].attributes["luna.import_id"] == RUN
