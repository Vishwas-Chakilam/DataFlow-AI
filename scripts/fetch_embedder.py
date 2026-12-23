"""Download the sentence model Luna's memory uses, and refuse any file that is not exactly the expected one.

    python scripts/fetch_embedder.py /opt/embedder

Runs while the worker image is built. Nothing is downloaded when the product runs.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ABOUT = Path(__file__).resolve().parent.parent / "packages/luna_models/embedder.json"


def fetch(target: Path) -> None:
    about = json.loads(ABOUT.read_text(encoding="utf-8"))
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in about["files"].items():
        done = target / name
        if done.is_file() and hashlib.sha256(done.read_bytes()).hexdigest() == expected["sha256"]:
            print(name, "already present")
            continue
        url = f"{about['source']}/resolve/{about['revision']}/{expected['path']}"
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read(expected["bytes"] + 1)
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
            sys.exit(f"{name}: the downloaded file is not the expected one. Nothing was kept.")
        done.write_bytes(data)
        print(name, len(data), "bytes, checksum verified")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    fetch(Path(sys.argv[1]))
