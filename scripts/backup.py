"""Consistent backup and restore of the local stack: database, files and orchestration history.

    python scripts/backup.py create  DIR
    python scripts/backup.py restore DIR [--deletions LEDGER.json]
    python scripts/backup.py ledger  FILE     save the current deletion ledger outside the backup

Writers stop during both, so the three stores agree with each other. Restore only into an empty
stack; choose it with LUNA_PROJECT. After a restore everybody signs in again and open one-time
links no longer work. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from luna import COMPOSE, ENV, PROJECT, start  # noqa: E402

BASE = ["docker", "compose", "-p", PROJECT, "--env-file", str(ENV), "-f", str(COMPOSE)]
# Everything else in the Compose file counts as a writer, so a new service is stopped and started without being named here.
ONE_SHOT = {"migrate", "api-image"}  # these run once and end
NOT_WRITERS = ONE_SHOT | {"postgres", "storage", "temporal", "web", "scanner"}
VOLUMES = {"storage": "/data", "temporal": "/data"}
HELPER = "postgres:17-alpine@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"


def compose(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([*BASE, *args], check=True, **kwargs)


def services() -> set[str]:
    return set(compose("config", "--services", capture_output=True, text=True).stdout.split())


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def archive(volume: str, target: Path | None, source: Path | None) -> None:
    """Copy a volume out to, or in from, a tar file through standard streams."""
    mount = f"{PROJECT}_{volume}:/v"
    command = ["docker", "run", "--rm", "-i", "--network", "none", "-v", mount, HELPER, "tar"]
    if target:
        with target.open("wb") as out:
            subprocess.run([*command, "-C", "/v", "-cf", "-", "."], stdout=out, check=True)
    elif source:
        with source.open("rb") as data:
            subprocess.run([*command, "-C", "/v", "-xf", "-"], stdin=data, check=True)


def ledger(path: Path) -> None:
    with path.open("wb") as out:
        compose("run", "--rm", "--no-deps", "-T", "dispatcher", "python", "-m", "luna_platform.deletions", "export", stdout=out)


def create(folder: Path) -> None:
    folder.mkdir(parents=True)
    started = time.time()
    writers = sorted(services() - NOT_WRITERS)
    compose("stop", *writers)
    try:
        with (folder / "database.dump").open("wb") as out:
            compose("exec", "-T", "postgres", "pg_dump", "-U", "luna", "-d", "luna", "-Fc", stdout=out)
        compose("stop", *VOLUMES)
        for volume in VOLUMES:
            archive(volume, folder / f"{volume}.tar", None)
    finally:
        compose("up", "-d", "--wait", *VOLUMES)
        compose("start", *writers)
    files = {p.name: digest(p) for p in sorted(folder.iterdir())}
    (folder / "manifest.json").write_text(json.dumps({"created_at": int(started), "seconds": round(time.time() - started), "files": files}, indent=2), encoding="utf-8")
    print("It holds connection passwords and keys only in encrypted form. Keep LUNA_CONNECTION_KEYS and LUNA_SEAL_KEY from infra/compose/.env somewhere else: without them they cannot be used.")
    print(f"Backup written in {time.time() - started:.0f}s, writers stopped throughout.")


def restore(folder: Path, deletions: Path | None) -> None:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        if digest(folder / name) != expected:
            sys.exit(f"{name} does not match the backup manifest. Nothing was changed.")
    started = time.time()
    compose("up", "-d", "--wait", "postgres")
    tables = compose("exec", "-T", "postgres", "psql", "-U", "luna", "-d", "luna", "-Atc",
                     "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'", capture_output=True, text=True).stdout.strip()
    if tables != "0":
        sys.exit(f"The stack “{PROJECT}” already holds data. Restore into an empty one by setting LUNA_PROJECT.")
    compose("create", *VOLUMES)
    for volume in VOLUMES:
        archive(volume, None, folder / f"{volume}.tar")
    with (folder / "database.dump").open("rb") as data:
        compose("exec", "-T", "postgres", "pg_restore", "-U", "luna", "-d", "luna", "--no-owner", "--exit-on-error", stdin=data)
    compose("up", "-d", "--wait", *VOLUMES)
    # Before anything can read or serve the restored data. An older backup first needs today's tables.
    compose("run", "--rm", "--no-deps", "-T", "migrate")
    compose("run", "--rm", "--no-deps", "-T", "dispatcher", "python", "-m", "luna_platform.deletions", "reapply", input=deletions.read_bytes() if deletions else b"[]")
    wanted = os.environ.get("LUNA_RESTORE_SERVICES", "").split() or sorted(services() - ONE_SHOT)
    if start(*wanted):
        sys.exit("The data is restored, but not every service is running.")
    print(f"Restored and healthy in {time.time() - started:.0f}s. Everybody has to sign in again.")
    if not deletions:
        print("No list of deletions was given. Deleted data, accounts that were turned off, and earlier roles and passwords are as they were in the backup.")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["create", folder]:
            create(Path(folder))
        case ["restore", folder]:
            restore(Path(folder), None)
        case ["restore", folder, "--deletions", path]:
            restore(Path(folder), Path(path))
        case ["ledger", path]:
            ledger(Path(path))
        case _:
            sys.exit(__doc__)
