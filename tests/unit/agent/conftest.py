from __future__ import annotations

import pytest

from luna_agent import planner


@pytest.fixture
def use_model(monkeypatch):
    """Make `propose_plan` build the given model for any hosted name."""

    def install(model):
        monkeypatch.setattr(planner, "build_model", lambda _settings: model)
        return model

    return install
