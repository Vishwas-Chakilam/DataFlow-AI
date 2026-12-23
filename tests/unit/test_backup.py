"""Which services a backup stops and a restore starts. No Docker: the commands are recorded, the Compose file is real."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import backup  # noqa: E402

SERVICES = yaml.safe_load((ROOT / "infra/compose/compose.yml").read_text(encoding="utf-8"))["services"]
WRITERS = {name for name, s in SERVICES.items() if "LUNA_DATABASE_URL" in s.get("environment", {})} - backup.ONE_SHOT


class Docker:
    def __init__(self, services):
        self.services, self.calls = services, []

    def __call__(self, command, **options):
        words = command[len(backup.BASE):] if command[:len(backup.BASE)] == backup.BASE else command
        self.calls.append((words, options.get("input")))
        out = "\n".join(self.services) if words[:2] == ["config", "--services"] else "0" if "psql" in words else ""
        return subprocess.CompletedProcess(command, 0, stdout=out)

    def named(self, word):
        return [set(words[1:]) for words, _ in self.calls if words[0] == word]

    def first(self, word):
        return next(i for i, (words, _) in enumerate(self.calls) if word in words)


@pytest.fixture
def docker(monkeypatch):
    fake = Docker([*SERVICES, "added-later"])
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.delenv("LUNA_RESTORE_SERVICES", raising=False)
    return fake


def test_the_exceptions_are_real_services_that_cannot_write():
    assert set(SERVICES) >= backup.NOT_WRITERS and {"agent", "tools", "connector", "memory", "api"} <= WRITERS
    assert not WRITERS & backup.NOT_WRITERS


def test_a_backup_stops_and_starts_everything_that_writes(docker, tmp_path):
    backup.create(tmp_path / "b")
    stopped, started = docker.named("stop")[0], docker.named("start")[0]
    assert stopped == started == WRITERS | {"added-later"}
    assert docker.first("stop") < docker.first("pg_dump") < docker.first("start")


@pytest.mark.parametrize("ledger", [b'[{"tenant_id": "t"}]', None])
def test_a_restore_takes_access_away_before_it_starts_anything(docker, tmp_path, ledger, capsys):
    for volume in backup.VOLUMES:
        (tmp_path / f"{volume}.tar").touch()
    (tmp_path / "database.dump").touch()
    (tmp_path / "manifest.json").write_text(json.dumps({"files": {}}))
    listed = tmp_path / "ledger.json"
    if ledger:
        listed.write_bytes(ledger)
    backup.restore(tmp_path, listed if ledger else None)
    last = docker.calls[-1][0]
    assert last[0] == "up" and set(SERVICES) - backup.ONE_SHOT | {"added-later"} <= set(last) and not backup.ONE_SHOT & set(last)
    assert docker.first("pg_restore") < docker.first("migrate") < docker.first("reapply") < len(docker.calls) - 1
    assert docker.calls[docker.first("reapply")][1] == (ledger or b"[]")
    assert ("No list of deletions" in capsys.readouterr().out) == (ledger is None)
