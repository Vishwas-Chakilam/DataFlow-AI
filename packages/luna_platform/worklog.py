"""Records of work outside a stage, and of requests to a model provider. Ids, codes and measurements only."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from luna_domain.planning import ModelCall

from . import telemetry


def begin(conn: Any, tenant_id: str, work: str, subject: str, attempt: int, worker: str, queue_seconds: float, run_id: str | None = None) -> str:
    """Start a record. One still open for the same work belongs to a worker that never reported back."""
    conn.execute("UPDATE work_attempts SET outcome = 'lost', finished_at = now() WHERE subject = %s AND tenant_id = %s AND work = %s AND outcome = 'started'",
                 (subject, tenant_id, work))
    record = str(uuid.uuid4())
    conn.execute("INSERT INTO work_attempts (id, tenant_id, work, subject, run_id, attempt, worker, queue_seconds) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                 (record, tenant_id, work, subject, run_id, attempt, worker, queue_seconds))
    return record


def end(conn: Any, record: str, outcome: str, code: str | None = None) -> None:
    conn.execute("UPDATE work_attempts SET outcome = %s, error_code = %s, finished_at = now() WHERE id = %s AND outcome = 'started'", (outcome, code, record))


def model_calls(conn: Any, tenant_id: str, purpose: str, model: str, calls: Iterable[ModelCall], run_id: str | None = None) -> None:
    """Keep what each request took and used. `model` is the configured provider and model name."""
    for call in calls:
        conn.execute(
            "INSERT INTO model_calls (tenant_id, run_id, purpose, model, outcome, error_code, seconds, input_tokens, output_tokens, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (tenant_id, run_id, purpose, model, "failed" if call.error_code else "ok", call.error_code, call.seconds, call.input_tokens, call.output_tokens, call.at))
        started = call.at.timestamp()
        telemetry.past("model call", run_id, started, started + call.seconds, failed=call.error_code, purpose=purpose, model=model,
                       run_id=run_id, input_tokens=call.input_tokens, output_tokens=call.output_tokens)
        telemetry.measure("luna.model_call.duration", call.seconds, purpose=purpose, model=model, outcome=call.error_code or "ok")
        for direction, tokens in (("input", call.input_tokens), ("output", call.output_tokens)):
            if tokens:
                telemetry.measure("luna.model_call.tokens", tokens, purpose=purpose, model=model, direction=direction)
