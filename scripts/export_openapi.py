"""Write packages/contracts/openapi.json. CI fails if the committed file is stale."""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for folder in ("packages", "apps/api"):
    sys.path.insert(0, str(ROOT / folder))
for name in ("DATABASE_URL", "S3_ENDPOINT", "S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY", "TEMPORAL_ADDRESS"):
    os.environ.setdefault(f"LUNA_{name}", "unused")
os.environ |= {"LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_SIGNING_KEY": "x" * 32}

from luna_api.main import app  # noqa: E402

target = ROOT / "packages/contracts/openapi.json"
text = json.dumps(app.openapi(), indent=1, sort_keys=True) + "\n"
if "--check" in sys.argv:
    sys.exit(0 if target.read_text(encoding="utf-8") == text else "openapi.json is stale; run scripts/export_openapi.py")
target.write_text(text, encoding="utf-8", newline="\n")
print(len(app.openapi()["paths"]), "paths")
