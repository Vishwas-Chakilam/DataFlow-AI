from __future__ import annotations

import pytest

from luna_platform.settings import seal_keys, settings


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    for name, value in {"LUNA_ENV": "local", "LUNA_AUTH_MODE": "local", "LUNA_DATABASE_URL": "postgresql://postgres:5432/x", "LUNA_S3_ENDPOINT": "http://storage:8333", "LUNA_S3_BUCKET": "luna",
                        "LUNA_S3_ACCESS_KEY": "x", "LUNA_S3_SECRET_KEY": "x", "LUNA_TEMPORAL_ADDRESS": "temporal:7233", "LUNA_SIGNING_KEY": "s" * 48, "LUNA_SEAL_KEY": f"{'ab' * 32},{'cd' * 32}"}.items():
        monkeypatch.setenv(name, value)
    settings.cache_clear()
    seal_keys.cache_clear()
    yield
    settings.cache_clear()
    seal_keys.cache_clear()
