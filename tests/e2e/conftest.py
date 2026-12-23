"""End-to-end fixtures. They run against a stack of their own: python scripts/check.py --e2e starts it"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/fixtures"), str(ROOT / "tests/e2e")]

from client import COMPOSE, Luna  # noqa: E402
from generate import generate  # noqa: E402


def compose(*args: str, check: bool = True, timeout: int = 90) -> str:
    done = subprocess.run([*COMPOSE, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and done.returncode:
        raise AssertionError(done.stderr[-600:])
    return done.stdout


def sql(statement: str) -> str:
    return compose("exec", "-T", "postgres", "psql", "-U", "luna", "-d", "luna", "-At", "-c", statement).strip()


@pytest.fixture(scope="session")
def data(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("fixtures")
    generate(folder)
    return folder


@pytest.fixture(scope="session")
def contract(data) -> dict:
    return json.loads((data / "invoices.contract.json").read_text())


@pytest.fixture(scope="session")
def expected(data) -> dict:
    return json.loads((data / "invoices.expected.json").read_text())


@pytest.fixture(scope="session")
def luna() -> Luna:
    return Luna()


@pytest.fixture(scope="module")
def invoices(luna, data) -> dict:
    version = luna.upload(luna.project(), data / "invoices.csv")
    assert version["status"] == "ready", version
    return version
