"""Run BaaS public contracts against real ASGI or the Simulator HTTP service."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

_ROOT_E2E = str(Path(__file__).resolve().parents[5] / "tests" / "e2e")
if _ROOT_E2E not in sys.path:
    sys.path.insert(0, _ROOT_E2E)

from avernet_e2e import plugin  # noqa: E402
from avernet_e2e.recorder import AssertionRecord  # noqa: E402

e2e_recorder = plugin.e2e_recorder
resource_registry = plugin.resource_registry
pytest_configure = plugin.pytest_configure
_CASE_RECORDER = pytest.StashKey()


@pytest.fixture(scope="session")
def baas_api() -> Iterator[TestClient]:
    config_vars = {
        "SOFAPY_CONFIG_PATH": str(Path(__file__).resolve().parents[3] / "configs"),
        "SOFAPY_CONFIG_OVERLAY": "it-sqlite",
        "COMMUNITY_DEPLOY": "",
        "SERVER_ENV": "",
        "BAAS_DEPLOY_TENANT": "",
        "REAL_SERVER_ENV": "",
        "DEPLOY_ENV": "local",
    }
    previous = {key: os.environ.get(key) for key in config_vars}
    os.environ.update(config_vars)
    from secbaas.community.config import reset_config

    try:
        reset_config()
        from secbaas.community.adapters.web.app import create_app

        with TestClient(create_app()) as client:
            yield client
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        reset_config()


@pytest.fixture(scope="session")
def simulator_transport() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=httpx.Timeout(90, connect=5), trust_env=False) as client:
        yield client


@pytest.fixture
def simulator_baas(simulator_transport, e2e_recorder):
    base_url = os.environ.get("SIM_BAAS_URL", "").strip().rstrip("/")
    gateway_url = os.environ.get("SIM_GATEWAY_URL", "").strip().rstrip("/")
    if not base_url or not gateway_url:
        e2e_recorder.mark_not_run("SIM_BAAS_URL and SIM_GATEWAY_URL are required")
        pytest.skip("SIM_BAAS_URL and SIM_GATEWAY_URL are required")

    def call(method, path, *, gateway=False, **kwargs):
        host = gateway_url if gateway else base_url
        return simulator_transport.request(method, host + path, **kwargs)

    return call


@pytest.fixture(autouse=True)
def _attach_recorder(request):
    mark = request.node.get_closest_marker("e2e_case")
    if mark is None:
        return
    try:
        fixture = (
            "baas_api"
            if mark.kwargs["meta"].layer == "service-api"
            else "simulator_transport"
        )
        # Keep the transport alive through cleanup and evidence emission.
        request.getfixturevalue(fixture)
    finally:
        request.node.stash[_CASE_RECORDER] = request.getfixturevalue("e2e_recorder")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when not in ("setup", "call") or not report.failed:
        return
    recorder = item.stash.get(_CASE_RECORDER, None)
    if recorder is None or recorder.blocked_reason or recorder.not_run_reason:
        return
    if all(check.passed for check in recorder.assertions):
        recorder.assertions.append(
            AssertionRecord(
                id=f"{report.when} completed",
                passed=False,
                expected="success",
                actual=call.excinfo.typename,
            )
        )
