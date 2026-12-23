"""Measure concurrent descriptive runs on the running stack and print a JSON record.

    uv run python tests/load/bench.py [--runs 4] [--mb 5]

Reports what happened at the stated load on this machine. It does not extrapolate.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/fixtures"), str(ROOT / "tests/e2e")]

from client import Luna  # noqa: E402
from generate import generate  # noqa: E402


def widen(source: Path, target: Path, megabytes: float) -> int:
    """Repeat the synthetic invoices with fresh IDs until the file reaches the requested size."""
    header, *rows = source.read_text(encoding="utf-8").splitlines()
    rows = [r for r in rows if r.count(",") >= header.count(",")]
    written, copy = 0, 0
    with target.open("w", encoding="utf-8", newline="") as out:
        out.write(header + "\n")
        while out.tell() < megabytes * 1024 * 1024:
            out.write("\n".join(r.replace("EVT-", f"EVT{copy}-", 1) for r in rows) + "\n")
            written, copy = written + len(rows), copy + 1
    return written


def watch(luna: Luna, run_id: str, delays: list[float]) -> None:
    """Record how long each committed stage event takes to reach a browser-like client."""
    with luna.raw("GET", f"/runs/{run_id}/events", headers={"Accept": "text/event-stream"}, timeout=1200) as response:
        kind = ""
        for line in response:
            text = line.decode().strip()
            if text.startswith("event: "):
                kind = text[7:]
                if kind == "end":
                    return
            elif text.startswith("data: ") and kind == "run":
                event = json.loads(text[6:])
                if event["type"] == "node.state":
                    delays.append((datetime.now(UTC) - datetime.fromisoformat(event["created_at"])).total_seconds())


def percentile(values: list[float], q: float) -> float:
    return round(sorted(values)[min(len(values) - 1, int(q * len(values)))], 3)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=4)
    parser.add_argument("--mb", type=float, default=5)
    args = parser.parse_args()
    luna = Luna()
    with tempfile.TemporaryDirectory() as folder:
        generate(Path(folder))
        path = Path(folder) / "bench.csv"
        rows = widen(Path(folder) / "invoices.csv", path, args.mb)
        size = path.stat().st_size
        started = time.time()
        version = luna.upload(luna.project("Benchmark"), path)
        intake = time.time() - started
    assert version["status"] == "ready", version["error_message"]
    delays: list[float] = []
    contract = {"event_id_column": "event_id", "order_column": "ingested_at"}
    started = time.time()
    runs = [luna.start(version["id"], data_contract=contract) for _ in range(args.runs)]
    watchers = [threading.Thread(target=watch, args=(luna, r, delays)) for r in runs]
    for thread in watchers:
        thread.start()
    finished = [luna.wait(r, timeout=1200) for r in runs]
    wall = time.time() - started
    for thread in watchers:
        thread.join(30)
    seconds = [(datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds() for r in finished]
    stages: dict[str, dict[str, float]] = {}
    for run in finished:
        for node in run["nodes"]:
            metrics, seen = node["receipt"]["metrics"], stages.setdefault(node["kind"], {"max_seconds": 0, "max_memory_mb": 0})
            seen["max_seconds"] = max(seen["max_seconds"], metrics["seconds"])
            seen["max_memory_mb"] = max(seen["max_memory_mb"], metrics["peak_memory_mb"])
    waits = [a["queue_seconds"] for r in runs for a in luna.get(f"/runs/{r}/attempts") if a["queue_seconds"] is not None]
    print(json.dumps({
        "load": {"concurrent_runs": args.runs, "file_mb": round(size / 1024**2, 1), "rows": rows, "columns": 19},
        "host": {"cpus": os.cpu_count(), "system": platform.system()}, "all_completed": all(r["status"] == "completed" for r in finished),
        "intake_seconds": round(intake, 1), "wall_seconds": round(wall, 1), "run_seconds_median": round(statistics.median(seconds), 1),
        "run_seconds_max": round(max(seconds), 1), "event_visibility_p95_seconds": percentile(delays, 0.95), "events_measured": len(delays),
        "queue_wait_p95_seconds": percentile(waits, 0.95), "stages": stages,
    }, indent=2))


if __name__ == "__main__":
    main()
