"""Pytest fixtures for BCSFuse Simulator black-box E2E tests."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

_ROOT_E2E = str(Path(__file__).resolve().parents[5] / "tests" / "e2e")
if _ROOT_E2E not in sys.path:
    sys.path.insert(0, _ROOT_E2E)

pytest_plugins = ["avernet_e2e.plugin"]


@pytest.fixture(scope="session", autouse=True)
def setup_test_environment() -> Iterator[None]:
    """Shadow parent unit-test env mutation for black-box Simulator runs."""
    yield


@pytest.fixture(scope="function", autouse=True)
def reset_stores_before_test() -> Iterator[None]:
    """Shadow parent in-process store reset for black-box Simulator runs."""
    yield


@pytest.fixture(autouse=True)
def qdrant_server_environment() -> Iterator[None]:
    """Shadow parent Qdrant fixture for black-box Simulator runs."""
    yield


@pytest.fixture
def bcsfuse_sim_client(e2e_recorder) -> Iterator[httpx.Client]:
    """HTTP client bound to SIM_BCSFUSE_URL; skips cleanly when unset."""
    base_url = os.environ.get("SIM_BCSFUSE_URL", "").strip().rstrip("/")
    if not base_url:
        e2e_recorder.mark_not_run(
            "SIM_BCSFUSE_URL is not configured for Simulator E2E"
        )
        pytest.skip("SIM_BCSFUSE_URL is not configured for Simulator E2E")

    headers: dict[str, str] = {}
    token = (
        os.environ.get("SIM_BCSFUSE_AUTH_TOKEN", "").strip()
        or os.environ.get("BCSFUSE_AUTH_TOKEN", "").strip()
    )
    if token:
        headers["Authorization"] = f"Bearer {token}"

    with httpx.Client(
        base_url=base_url,
        headers=headers,
        trust_env=False,
        timeout=15.0,
    ) as client:
        yield client
