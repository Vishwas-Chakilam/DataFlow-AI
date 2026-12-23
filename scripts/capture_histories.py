"""Save workflow histories from the local stack as replay fixtures.

    uv run python scripts/capture_histories.py name=run-<uuid> ...

Histories already hold only opaque IDs. Worker host names are blanked as well.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "tests/replay/histories"
COMPOSE = ["docker", "compose", "-p", os.environ.get("LUNA_PROJECT", "luna-agent"), "--env-file", str(ROOT / "infra/compose/.env"), "-f", str(ROOT / "infra/compose/compose.yml")]


def scrub(value):
    if isinstance(value, dict):
        return {k: ("worker" if k in ("identity", "lastWorkerIdentity") else scrub(v)) for k, v in value.items()}
    return [scrub(v) for v in value] if isinstance(value, list) else value


TARGET.mkdir(parents=True, exist_ok=True)
for pair in sys.argv[1:]:
    name, workflow_id = pair.split("=")
    shown = subprocess.run([*COMPOSE, "exec", "-T", "temporal", "temporal", "workflow", "show", "--workflow-id", workflow_id, "--output", "json"],
                           capture_output=True, text=True, encoding="utf-8", check=True).stdout
    events = scrub(json.loads(shown))["events"]
    (TARGET / f"{name}.json").write_text(json.dumps({"events": events}, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(name, len(events), "events")
