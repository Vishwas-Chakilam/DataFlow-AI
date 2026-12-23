"""Run one job function in a separate, resource-limited process.

The child gets files and parameters only: a minimal environment, no credentials and no
inherited descriptors. Memory is enforced by watching resident size, because address-space
limits break the memory-mapped allocators used by the data libraries.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from luna_domain.errors import ErrorCode, LunaError
from luna_domain.receipts import JobResult
from luna_platform import telemetry

POLL = 0.25

_PAGE_MB = os.sysconf("SC_PAGE_SIZE") / 1024**2 if hasattr(os, "sysconf") else 0.0
_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def _environment(work: Path) -> dict[str, str]:
    keep = {k: os.environ[k] for k in ("PATH", "PYTHONPATH", "LANG", "SYSTEMROOT") if k in os.environ}
    threads = os.environ.get("LUNA_JOB_THREADS", "2")
    return keep | {
        "HOME": str(work), "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
        "OMP_NUM_THREADS": threads, "OPENBLAS_NUM_THREADS": threads, "POLARS_MAX_THREADS": threads,
    }


def _resident_mb(session: int) -> float:
    """Memory of the job and of every process it started: they share the session the job was given."""
    total = 0.0
    for folder in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError, ValueError, IndexError):  # a process may end while it is being read
            if int((folder / "stat").read_text().rsplit(")", 1)[1].split()[3]) == session:
                total += int((folder / "statm").read_text().split()[1]) * _PAGE_MB
    return total


async def run_job(
    job: str, work: Path, spec: dict[str, Any], *, timeout_seconds: int, memory_mb: int,
    on_progress: Callable[[float, str], Awaitable[None]],
) -> tuple[dict[str, Any], dict[str, float]]:
    with telemetry.span("job", job=job) as span, telemetry.timed("luna.job.duration", job=job):
        result, usage = await _run_job(job, work, spec, timeout_seconds=timeout_seconds, memory_mb=memory_mb, on_progress=on_progress)
        span.note(peak_memory_mb=usage["peak_memory_mb"])
    telemetry.measure("luna.job.peak_memory", usage["peak_memory_mb"], job=job)
    return result, usage


async def _run_job(
    job: str, work: Path, spec: dict[str, Any], *, timeout_seconds: int, memory_mb: int,
    on_progress: Callable[[float, str], Awaitable[None]],
) -> tuple[dict[str, Any], dict[str, float]]:
    (work / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (work / "out").mkdir()
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "luna_worker.job", job, str(work), str(timeout_seconds),
        cwd=work, env=_environment(work), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name == "posix",
    )
    peak, last = 0.0, None
    waiter = asyncio.create_task(process.wait())
    try:
        while not waiter.done():
            await asyncio.wait({waiter}, timeout=POLL)
            peak = max(peak, _resident_mb(process.pid))
            if peak > memory_mb:
                raise LunaError(ErrorCode.RESOURCE_EXHAUSTED, f"This stage needed more than its {memory_mb} MB memory limit.")
            if time.monotonic() - started > timeout_seconds:
                raise LunaError(ErrorCode.JOB_TIMEOUT, f"This stage did not finish within {timeout_seconds} seconds.")
            with contextlib.suppress(OSError, ValueError):
                now = json.loads((work / "progress.json").read_text())
                if now != last:
                    last = now
                    await on_progress(float(now["fraction"]), str(now["code"])[:60])
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, _KILL)
                else:
                    process.kill()
            await waiter
    usage = {"seconds": round(time.monotonic() - started, 2), "peak_memory_mb": round(peak, 1)}
    try:
        outcome = json.loads((work / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise LunaError(ErrorCode.JOB_CRASHED, "This stage stopped unexpectedly.") from None
    if "error" in outcome:
        raise LunaError(ErrorCode(outcome["error"]["code"]), outcome["error"]["message"])
    return outcome["result"], usage


def parse_result(raw: dict[str, Any]) -> JobResult:
    return JobResult.model_validate(raw)
