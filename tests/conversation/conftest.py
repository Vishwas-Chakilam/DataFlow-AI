from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

URL = os.environ.get("LUNA_TEST_DATABASE_URL", "")
ROOT = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(items):
    if not URL:
        for item in items:
            if "conversation" in item.path.parts:
                item.add_marker(pytest.mark.skip(reason="LUNA_TEST_DATABASE_URL is not set"))


@pytest.fixture(scope="session", autouse=True)
def installation(tmp_path_factory):
    if not URL:
        yield None
        return
    os.environ |= {
        "LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": URL, "LUNA_S3_ENDPOINT": "http://storage:8333", "LUNA_S3_BUCKET": "luna", "LUNA_S3_ACCESS_KEY": "test",
        "LUNA_S3_SECRET_KEY": "test", "LUNA_TEMPORAL_ADDRESS": "temporal:7233", "LUNA_SIGNING_KEY": "s" * 48, "LUNA_SEAL_KEY": "ab" * 32, "LUNA_ALLOWED_HOSTS": "testserver",
        "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("packages", "apps/worker", "apps/api")),
    }
    import psycopg

    from luna_platform import assistant_memory
    from luna_platform import storage as module
    from luna_platform.db import pool
    from luna_platform.migrate import apply
    from luna_platform.settings import seal_keys, settings

    from .world import Folder

    for cached in (settings, seal_keys, pool, module.storage):
        cached.cache_clear()
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    apply(ROOT / "db/migrations")
    assistant_memory.connect(None)  # a test that needs memory connects its own
    folder = Folder(tmp_path_factory.mktemp("files"))
    patch = pytest.MonkeyPatch()
    for name in ("luna_platform.storage", "luna_platform.reads", "luna_activities.intake", "luna_activities.nodes", "luna_activities.runs", "luna_abilities.work", "luna_activities.models"):
        patch.setattr(f"{name}.storage", lambda: folder)
    if os.name == "nt":  # the Windows build of Polars does not know one of its own flags; the product runs on Linux
        from luna_activities import supervisor

        usual = supervisor._environment
        patch.setattr(supervisor, "_environment", lambda work: usual(work) | {"POLARS_SKIP_CPU_CHECK": "1"})
    yield folder
    patch.undo()
    pool().close()


@pytest.fixture(scope="session")
async def world(installation):
    from luna_domain.contracts import DataContract, PredictionContract

    from .world import World, sales

    made = World()
    made.tenant("acme")
    made.tenant("other")
    owner = made.person("admin")
    version = await made.upload(owner, sales(), "orders.csv")
    await made.upload(made.person("admin", "other"), sales(200), "elsewhere.csv", "other")
    made.run_id = await made.complete(owner, version, DataContract(event_id_column="order_id", units={"amount": "EUR"}), PredictionContract(
        prediction_unit="one order", target_column="status", positive_label="overdueish", negative_labels=["paidish"], prediction_time_column="issued", feature_columns=["region", "industry", "amount"]))
    return made


@pytest.fixture(scope="session")
def tools(installation):
    """The tools service, as it runs in its container."""
    from luna_abilities.service import AT_ONCE, Service, handle

    service = Service("tools", ("tool",), handle, AT_ONCE)
    thread = threading.Thread(target=service.serve, daemon=True)
    thread.start()
    yield service
    service.stop.set()
    thread.join(timeout=10)
