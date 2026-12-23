"""Run one piece of training in its own process, so a crash, a hang or a memory spike costs that model only."""

from __future__ import annotations

import multiprocessing
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ISOLATE = True  # tests that replace a library function turn this off
POLL = 0.1


class Stopped(Exception):
    """One model did not finish. The message is safe to show."""


def resident_mb(pid: int) -> float:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def _child(pipe: Any, work: Callable[..., Any], arguments: tuple) -> None:
    from .winlibs import prepare

    prepare()
    from threadpoolctl import threadpool_limits

    try:
        with threadpool_limits(1):  # sums split over threads differ in the last digit, and so would the model file
            pipe.send(("done", work(*arguments)))
    except MemoryError:
        pipe.send(("stopped", "It needed more memory than this run allows."))
    except Exception:  # library messages may quote data
        pipe.send(("stopped", "This model could not be fitted to the data."))


def call(work: Callable[..., Any], *arguments: Any, seconds: float, memory_mb: float) -> Any:
    """The result of `work(*arguments)`, or Stopped. `memory_mb` covers this process and its child together."""
    if not ISOLATE:
        try:
            return work(*arguments)
        except MemoryError:
            raise Stopped("It needed more memory than this run allows.") from None
        except Exception:
            raise Stopped("This model could not be fitted to the data.") from None
    spawn = multiprocessing.get_context("spawn")  # a forked copy would inherit the locks of busy number libraries
    ours, theirs = spawn.Pipe(duplex=False)
    child = spawn.Process(target=_child, args=(theirs, work, arguments), daemon=True)
    started, finished = time.monotonic(), False
    child.start()
    theirs.close()
    try:
        while not ours.poll(POLL):
            if time.monotonic() - started > seconds:
                raise Stopped("It did not finish within its share of the time allowed.")
            if resident_mb(child.pid) + resident_mb(os.getpid()) > memory_mb:
                raise Stopped("It needed more memory than this run allows.")
        status, value = ours.recv()
        finished = True
    except EOFError:
        raise Stopped("It stopped unexpectedly.") from None
    finally:
        ours.close()
        child.join(2 if finished else 0)
        if child.is_alive():
            child.kill()
            child.join()
    if status == "stopped":
        raise Stopped(value)
    return value
