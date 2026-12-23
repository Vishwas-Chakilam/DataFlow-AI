"""Error and heartbeat handling at the activity boundary.

Exceptions from parsers and drivers can quote cell values or connection strings. Only a stable
code and a pre-written safe message ever leave an activity.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from luna_domain.errors import ErrorCode, LunaError
from luna_platform import telemetry, worklog
from luna_platform.db import tx
from luna_platform.logs import bound

log = logging.getLogger("luna.activity")
SUBJECTS = ("run_id", "dataset_version_id", "import_id", "check_id", "firing_id", "trigger_id")  # what an activity may be about


def safe_error(exc: BaseException) -> ApplicationError:
    if isinstance(exc, LunaError):
        # Temporal keeps this text, and a message can name a column. The reason itself is stored with the run.
        return ApplicationError(str(exc.code), type=str(exc.code), non_retryable=not exc.retryable)
    return ApplicationError("Something went wrong while running this stage.", type=str(ErrorCode.INTERNAL))


def safe_activity(fn):
    """Convert every failure to a coded error with no chained cause."""

    @functools.wraps(fn)
    async def wrapper(*args):
        ids = {name: getattr(args[0], name) for name in SUBJECTS if hasattr(args[0], name)} if args else {}
        with bound(**ids), _observed(next(iter(ids.values()), None), ids):
            return await contained(*args)

    async def contained(*args):
        try:
            async with heartbeating():
                return await fn(*args)
        except ApplicationError:
            raise
        except Exception as exc:
            info = activity.info()
            log.warning(
                "activity_failed",
                extra={"luna": {
                    "activity": info.activity_type, "attempt": info.attempt, "workflow_id": info.workflow_id,
                    "exception": type(exc).__name__, "code": str(getattr(exc, "code", "internal")),
                }},
            )
            raise safe_error(exc) from None

    return wrapper


def queued_seconds() -> float:
    """How long this attempt waited for a free worker. The pause before a repeat is not part of it."""
    info = activity.info()
    return max(0.0, (info.started_time - info.current_attempt_scheduled_time).total_seconds())


@contextlib.contextmanager
def _observed(trace_of: str | None, ids: dict[str, str]):
    """A span, metrics and one log line for each attempt."""
    info, started, waited = activity.info(), time.monotonic(), queued_seconds()
    queue = info.task_queue.removeprefix("luna-")
    telemetry.measure("luna.activity.wait", waited, queue=queue)
    code = None
    try:
        with telemetry.span("activity", trace_of, activity=info.activity_type, attempt=info.attempt, queue=queue, queue_seconds=waited, **ids):
            yield
    except BaseException as exc:
        code = telemetry.code_of(exc)
        raise
    finally:
        seconds = time.monotonic() - started
        telemetry.measure("luna.activity.duration", seconds, activity=info.activity_type, outcome=code or "ok")
        log.info("activity_ended", extra={"luna": {"activity": info.activity_type, "attempt": info.attempt, "seconds": round(seconds, 3), "code": code}})


@dataclass
class Work:
    """Set error_code when work failed for a reason that was handled, so nothing is raised."""

    error_code: str | None = None


@contextlib.asynccontextmanager
async def recorded(work: str, tenant_id: str, subject: str, run_id: str | None = None) -> AsyncIterator[Work]:
    """Keep a record of work outside a stage, for the run timeline and the System page."""
    def write(do: Any, *args: Any) -> Any:
        with tx() as conn:
            return do(conn, *args)

    record = await asyncio.to_thread(write, worklog.begin, tenant_id, work, subject, activity.info().attempt, os.environ.get("HOSTNAME", "worker"), queued_seconds(), run_id)
    done = Work()
    try:
        yield done
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(write, worklog.end, record, "cancelled", "cancelled"))
        raise
    except Exception as exc:
        await asyncio.to_thread(write, worklog.end, record, "failed", telemetry.code_of(exc))
        raise
    await asyncio.to_thread(write, worklog.end, record, "failed" if done.error_code else "committed", done.error_code)


@contextlib.asynccontextmanager
async def heartbeating(interval: float = 3.0) -> AsyncIterator[None]:
    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(interval)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
