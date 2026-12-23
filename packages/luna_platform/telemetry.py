"""Traces and metrics, sent by OTLP over HTTP to LUNA_OTEL_URL and nowhere else. Without it, nothing is recorded.

A run's trace has the run's own id, and a request's trace has the request id people see on an error,
so either can be looked up directly. Only the attributes listed here can be recorded, each with the
shape it must have: a file name, column, value, email or prompt has no attribute to travel in.
The SDK's global providers stay unset on purpose, so libraries that trace themselves reach no exporter.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import time
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from functools import lru_cache
from typing import Any
from uuid import UUID

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NonRecordingSpan, SpanContext, SpanKind, Status, StatusCode, TraceFlags

from .settings import settings

log = logging.getLogger("luna.telemetry")

_CODE = re.compile(r"[a-z][a-z0-9_.]{0,59}")
_ID = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")
_ROUTE = re.compile(r"/[a-z0-9_/{}.-]{0,150}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_METHOD = re.compile(r"[A-Z]{3,7}")
ATTRIBUTES: Mapping[str, re.Pattern[str] | type] = {
    "run_id": _ID, "request_id": _ID, "dataset_version_id": _ID, "import_id": _ID, "check_id": _ID, "firing_id": _ID, "trigger_id": _ID,
    "activity": _CODE, "stage": _CODE, "job": _CODE, "work": _CODE, "topic": _CODE, "outcome": _CODE, "code": _CODE,
    "component": _CODE, "purpose": _CODE, "direction": _CODE, "queue": _CODE,
    "route": _ROUTE, "method": _METHOD, "model": _MODEL,
    "status": int, "attempt": int, "input_tokens": int, "output_tokens": int, "queue_seconds": float, "peak_memory_mb": float,
}
# name -> (kind, unit, buckets)
_FAST = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
_SLOW = (0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 900, 1800)
METRICS: Mapping[str, tuple[str, str, tuple[float, ...] | None]] = {
    "luna.request.duration": ("histogram", "s", _FAST),
    "luna.activity.duration": ("histogram", "s", _SLOW),
    "luna.activity.wait": ("histogram", "s", _SLOW),
    "luna.job.duration": ("histogram", "s", _SLOW),
    "luna.job.peak_memory": ("histogram", "MB", (64, 128, 256, 384, 512, 768, 1024, 1536, 2048)),
    "luna.delivery.delay": ("histogram", "s", _SLOW),
    "luna.run.duration": ("histogram", "s", (5, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)),
    "luna.model_call.duration": ("histogram", "s", _SLOW),
    "luna.model_call.tokens": ("counter", "{token}", None),
    "luna.component.up": ("gauge", "1", None),
    "luna.deliveries.waiting": ("gauge", "{item}", None),
    "luna.storage.disk_free": ("gauge", "By", None),
    "luna.scanner.signature_age": ("gauge", "s", None),
}

_forced: ContextVar[tuple[int, int] | None] = ContextVar("luna_forced_ids", default=None)


class _Ids(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        forced = _forced.get()
        return forced[0] if forced else super().generate_trace_id()

    def generate_span_id(self) -> int:
        forced = _forced.get()
        return forced[1] if forced else super().generate_span_id()


class Telemetry:
    def __init__(self, service: str, exporter: SpanExporter | None, reader: MetricReader | None, *, batch: bool = True):
        resource = Resource({"service.name": f"dataflowai-{service}"})  # never the host's name
        self.tracer = self.meter = None
        self._instruments: dict[str, Any] = {}
        if exporter:
            self.traces = TracerProvider(sampler=ALWAYS_ON, resource=resource, id_generator=_Ids(), shutdown_on_exit=True)
            self.traces.add_span_processor(BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter))
            self.tracer = self.traces.get_tracer("luna")
        if reader:
            self.meters = MeterProvider([reader], resource=resource)
            self.meter = self.meters.get_meter("luna")

    def instrument(self, name: str) -> Any:
        if name not in self._instruments:
            kind, unit, buckets = METRICS[name]
            assert self.meter
            self._instruments[name] = (
                self.meter.create_histogram(name, unit, explicit_bucket_boundaries_advisory=buckets) if kind == "histogram"
                else getattr(self.meter, f"create_{kind}")(name, unit))
        return self._instruments[name]


_service = "api"


def configure(service: str) -> None:
    """Name this process. Called once at start, before the first span."""
    global _service
    _service = service


@lru_cache(maxsize=1)
def _telemetry() -> Telemetry:
    url = settings().otel_url
    if not url:
        return Telemetry(_service, None, None)
    logging.getLogger("opentelemetry").setLevel(logging.ERROR)  # one line for each batch that is lost, not one for each retry
    return Telemetry(_service, OTLPSpanExporter(endpoint=f"{url}/v1/traces", timeout=5),
                     PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{url}/v1/metrics", timeout=5), 30_000))


def allowed(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Refuses unknown names loudly, because that is a mistake in our code, and drops a value of the wrong shape."""
    kept = {}
    for name, value in attributes.items():
        shape = ATTRIBUTES[name]
        if value is None:
            continue
        if isinstance(shape, re.Pattern):
            if shape.fullmatch(str(value)):
                kept[f"luna.{name}"] = str(value)
        elif isinstance(value, int | float) and not isinstance(value, bool):
            kept[f"luna.{name}"] = shape(value)
    return kept


def _root_id(trace_id: int) -> int:
    return int.from_bytes(hashlib.sha256(trace_id.to_bytes(16)).digest()[:8]) or 1


def _trace_id(value: str) -> int | None:
    try:
        return UUID(value).int or None
    except ValueError:
        return None


def _parent(trace_of: str | None) -> Any:
    """Inside another span, stay in its trace. Otherwise join the trace named by a run, request or file id."""
    if trace.get_current_span().get_span_context().is_valid:
        return None
    number = _trace_id(trace_of) if trace_of else None
    if number is None:
        return None
    return trace.set_span_in_context(NonRecordingSpan(SpanContext(number, _root_id(number), True, TraceFlags(TraceFlags.SAMPLED))), otel_context.Context())


class Span:
    def __init__(self, span: trace.Span | None):
        self._span = span

    def note(self, **attributes: Any) -> None:
        if self._span:
            self._span.set_attributes(allowed(attributes))

    def fail(self, code: str) -> None:
        if self._span:
            self._span.set_attributes(allowed({"code": code}))
            self._span.set_status(Status(StatusCode.ERROR))


def code_of(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "job_timeout"
    if not isinstance(exc, Exception):
        return "cancelled"
    code = str(getattr(exc, "code", None) or getattr(exc, "type", None) or "internal")  # LunaError, or Temporal's ApplicationError
    return code if _CODE.fullmatch(code) else "internal"


@contextlib.contextmanager
def span(name: str, trace_of: str | None = None, **attributes: Any) -> Iterator[Span]:
    """`name` is fixed text from our code. An exception is recorded as its stable code, never as its message."""
    tracer = _telemetry().tracer
    if tracer is None:
        allowed(attributes)  # a wrong name fails in every environment, not only where tracing is on
        yield Span(None)
        return
    with tracer.start_as_current_span(name, context=_parent(trace_of), attributes=allowed(attributes),
                                      record_exception=False, set_status_on_exception=False) as current:
        wrapped = Span(current)
        try:
            yield wrapped
        except BaseException as exc:
            wrapped.fail(code_of(exc))
            raise


@contextlib.contextmanager
def request_span(request_id: str, method: str) -> Iterator[Span]:
    """The first span of a request's own trace, whose id is the request id."""
    tracer, number = _telemetry().tracer, _trace_id(request_id)
    if tracer is None or number is None:
        yield Span(None)
        return
    token = _forced.set((number, _root_id(number)))
    current = tracer.start_span("request", context=otel_context.Context(), kind=SpanKind.SERVER, attributes=allowed({"method": method, "request_id": request_id}))
    _forced.reset(token)
    with trace.use_span(current, end_on_exit=True, record_exception=False, set_status_on_exception=False):
        yield Span(current)


def past(name: str, trace_of: str | None, started: float, ended: float, *, root: bool = False, failed: str | None = None, **attributes: Any) -> None:
    """A span for something that already happened. `root` makes it the one its whole trace hangs from."""
    tracer = _telemetry().tracer
    kept = allowed(attributes)
    if tracer is None:
        return
    number = _trace_id(trace_of) if trace_of else None
    token = _forced.set((number, _root_id(number))) if root and number else None
    try:
        made = tracer.start_span(name, context=otel_context.Context() if root else _parent(trace_of), start_time=int(started * 1e9), attributes=kept)
    finally:
        if token:
            _forced.reset(token)
    if failed:
        Span(made).fail(failed)
    made.end(int(max(started, ended) * 1e9))


def measure(name: str, value: float, **attributes: Any) -> None:
    kind, _, _ = METRICS[name]
    if any(a.endswith("_id") for a in attributes):
        raise KeyError("an id would make one series per run")
    kept = allowed(attributes)
    telemetry = _telemetry()
    if telemetry.meter is None:
        return
    instrument = telemetry.instrument(name)
    {"histogram": lambda: instrument.record(value, kept), "counter": lambda: instrument.add(value, kept), "gauge": lambda: instrument.set(value, kept)}[kind]()


@contextlib.contextmanager
def timed(metric: str, **attributes: Any) -> Iterator[None]:
    started = time.monotonic()
    outcome = "ok"
    try:
        yield
    except BaseException as exc:
        outcome = code_of(exc)
        raise
    finally:
        measure(metric, time.monotonic() - started, outcome=outcome, **attributes)
