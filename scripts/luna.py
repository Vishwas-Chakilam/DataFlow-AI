"""Run the local stack. Standard library only.

    python scripts/luna.py up              build, start, wait until healthy, print the address
    python scripts/luna.py link            print the link for the first admin again
    python scripts/luna.py organization    print a link for a further organization and its admin
    python scripts/luna.py password EMAIL  print a link to set a new password
    python scripts/luna.py down            stop; keeps data
    python scripts/luna.py reset           stop and delete this stack's data
    python scripts/luna.py status | logs [service]

LUNA_PROJECT and LUNA_PORT choose another stack beside this one.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "infra/compose/compose.yml"
ENV = ROOT / "infra/compose/.env"
PROJECT = os.environ.get("LUNA_PROJECT", "luna-agent")
ADDRESS = f"http://localhost:{os.environ.get('LUNA_PORT', '7380')}"
CHECKED = {"web", "api", "scanner", "postgres", "storage", "temporal"}  # the services with a health check in compose.yml
ACCOUNTS = {"link": "setup-link", "organization": "new-organization", "password": "reset"}


def ensure_env() -> None:
    """Create the local secrets, or add those a newer version needs. A secret that exists is never changed."""
    wanted = {"LUNA_DB_PASSWORD": 24, "LUNA_S3_ACCESS_KEY": 24, "LUNA_S3_SECRET_KEY": 24, "LUNA_SIGNING_KEY": 24, "LUNA_CONNECTION_KEYS": 32, "LUNA_SEAL_KEY": 32}
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    known = {line.partition("=")[0].strip() for line in text.splitlines()}
    missing = [n for n in wanted if n not in known]
    if not missing:
        return
    if text and not text.endswith("\n"):
        text += "\n"
    ENV.write_text(text + "".join(f"{n}={secrets.token_hex(wanted[n])}\n" for n in missing), encoding="utf-8")
    ENV.chmod(0o600)
    print("Added new local secrets to infra/compose/.env. Keep this file safe and apart from your backups: LUNA_CONNECTION_KEYS and LUNA_SEAL_KEY open the stored passwords and keys.")


def compose(*args: str) -> int:
    return subprocess.call(["docker", "compose", "-p", PROJECT, "--env-file", str(ENV), "-f", str(COMPOSE), *args])


def start(*names: str) -> int:
    """Start services and return once they work. Some versions of Compose refuse to wait for a service without a health check, so those are watched here."""
    checked = [n for n in names if n in CHECKED]
    code = compose("up", "--detach", *names)
    if checked and not code:
        code = compose("up", "--detach", "--wait", "--wait-timeout", "300", *checked)
    missing, deadline = set(names), time.time() + 60
    while not code and time.time() < deadline:
        before = missing
        done = subprocess.run(["docker", "compose", "-p", PROJECT, "--env-file", str(ENV), "-f", str(COMPOSE), "ps", "--services", "--status", "running"], stdout=subprocess.PIPE, text=True)
        missing = set(names) - set(done.stdout.split())
        if not missing and not before:  # seen twice, so it is not one that starts and stops again and again
            return 0
        time.sleep(3)
    if not code:
        print(f"Not running: {', '.join(sorted(missing)) or 'a service that keeps stopping'}. See: python scripts/luna.py logs", file=sys.stderr)
    return code or 1


def one_time_link(command: str, *rest: str) -> int:
    """Ask the running server for a one-time link. It is printed here only, and never logged."""
    done = subprocess.run(["docker", "compose", "-p", PROJECT, "--env-file", str(ENV), "-f", str(COMPOSE), "exec", "-T", "api",
                           "python", "-m", "luna_platform.accounts", ACCOUNTS[command], *rest], stdout=subprocess.PIPE, text=True)
    token = done.stdout.strip()
    if token:
        what = {"link": "Create your admin account", "organization": "Create the organization and its admin", "password": "Set a new password"}[command]
        print(f"\n{what} with this link. It works once, for 24 hours:\n\n  {ADDRESS}/join#{token}\n")
    elif done.returncode == 0:
        print(f"Someone already has an account. Sign in at {ADDRESS}, or ask an admin for an invitation.")
    return done.returncode


def main() -> int:
    command, *rest = sys.argv[1:] or ["help"]
    if command not in ("up", "down", "reset", "status", "logs", *ACCOUNTS):
        print(__doc__)
        return 2
    ensure_env()
    if command == "up":
        code = compose("up", "--detach", "--build", *rest) or start("web", "api", "orchestrator", "worker", "trainer", "connector", "memory", "dispatcher", "scanner", "agent", "tools")
        if code == 0:
            print(f"\nDataFlowAI is ready: {ADDRESS}")
            return one_time_link("link")
        return code
    if command in ACCOUNTS:
        return one_time_link(command, *rest)
    if command == "down":
        return compose("down")
    if command == "reset":
        return compose("down", "--volumes")
    if command == "status":
        return compose("ps", "--all")
    return compose("logs", "--tail", "200", *rest)


if __name__ == "__main__":
    sys.exit(main())
