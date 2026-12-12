"""Deterministic wall time for the existing synthetic-epoch hosting fixtures."""

import pytest

from engine.community.core.dws_hosting import execution


@pytest.fixture(autouse=True)
def executor_clock(monkeypatch):
    # Runtime and expiry tests inject their own advancing clock explicitly.
    monkeypatch.setattr(execution, "_now_ms", lambda: 250_000)
