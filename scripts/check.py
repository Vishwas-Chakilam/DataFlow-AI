"""Run the checks a change must pass. Independent checks run at the same time.

    python scripts/check.py [--e2e]

The conversation tests need a PostgreSQL database that may be erased, named by LUNA_TEST_DATABASE_URL.
Without it they do not run, and the output says so.

--e2e builds and starts a stack only for tests, on port 7390, so test data never reaches the one
people use. Remove it with LUNA_PROJECT=dataflow-test python scripts/luna.py reset.
The tests against real databases need throwaway servers: see tests/integration/servers.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "apps/web"
UV = ["uv", "run", "--no-sync"]
TEST_STACK = {"LUNA_PROJECT": "dataflow-test", "LUNA_PORT": "7390", "LUNA_URL": "http://127.0.0.1:7390", "LUNA_FAULT_INJECTION": "1"}
NPM = shutil.which("npm") or "npm"

FAST = {
    "ruff": (UV + ["ruff", "check", "."], ROOT),
    "import boundaries": (UV + ["lint-imports"], ROOT),
    "openapi is current": (UV + ["python", "scripts/export_openapi.py", "--check"], ROOT),
    "web types and build": ([NPM, "run", "build"], WEB),
    "web tests": ([NPM, "test", "--", "--run"], WEB),
}
UNIT = {
    "domain, platform, workflow": (UV + ["pytest", "-q", "tests/unit", "--ignore=tests/unit/analysis", "--ignore=tests/unit/models", "--ignore=tests/unit/agent", "--ignore=tests/unit/assistant"], ROOT),
    "agent": (UV + ["pytest", "-q", "tests/unit/agent"], ROOT),
    "model connection": (UV + ["pytest", "-q", "tests/unit/assistant"], ROOT),
    "analysis": (UV + ["pytest", "-q", "tests/unit/analysis"], ROOT),
    "models": (UV + ["pytest", "-q", "tests/unit/models"], ROOT),
    "replay": (UV + ["pytest", "-q", "tests/replay"], ROOT),
}
# Recovery kills workers and security changes quotas, so end-to-end files run one after another.
E2E = {n: (UV + ["pytest", "-q", f"tests/e2e/test_{n}.py"], ROOT) for n in ("accounts", "acceptance", "formats", "joins", "insights", "recovery", "security", "oidc", "connections", "memory_skills", "luna")}


def run(name: str, command: list[str], cwd: Path) -> bool:
    started = time.monotonic()
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=os.environ | TEST_STACK | {"PYTHONPATH": "packages"})
    ok = done.returncode == 0
    print(f"{'pass' if ok else 'FAIL'}  {name}  ({time.monotonic() - started:.0f}s)", flush=True)
    if not ok:
        print((done.stdout + done.stderr)[-3000:])
    return ok


def together(checks: dict, workers: int) -> bool:
    with ThreadPoolExecutor(workers) as pool:
        return all([f.result() for f in [pool.submit(run, n, c, d) for n, (c, d) in checks.items()]])


if __name__ == "__main__":
    passed = together(FAST, 3) & together(UNIT, 3)
    if os.environ.get("LUNA_TEST_DATABASE_URL"):
        passed &= run("conversations", UV + ["pytest", "-q", "tests/conversation"], ROOT)
    else:
        print("skip  conversations  (LUNA_TEST_DATABASE_URL is not set)")
    if "--e2e" in sys.argv:
        passed &= run("test stack", [sys.executable, "scripts/luna.py", "up"], ROOT) and all([run(f"e2e {n}", c, d) for n, (c, d) in E2E.items()])
    sys.exit(0 if passed else 1)
