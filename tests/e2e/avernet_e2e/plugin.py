"""Shared pytest fixtures for Code-First E2E suites."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

import pytest

from avernet_e2e.marker import E2ECaseMeta
from avernet_e2e.recorder import E2ERecorder, ResourceRegistry
from avernet_e2e.sim_client import SimApiClient


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "e2e_case(meta): Avernet Code-First E2E case metadata",
    )


@pytest.fixture
def resource_registry() -> Iterator[ResourceRegistry]:
    """Function-scoped LIFO resource registry for automatic cleanup."""
    registry = ResourceRegistry()
    yield registry


@pytest.fixture
def e2e_recorder(
    request: pytest.FixtureRequest,
    resource_registry: ResourceRegistry,
) -> Iterator[E2ERecorder]:
    """Provide structured redacted recorder and flush result.json on teardown."""
    mark = request.node.get_closest_marker("e2e_case")
    meta: E2ECaseMeta | None = mark.kwargs.get("meta") if mark else None
    recorder = E2ERecorder(
        case_id=meta.id if meta else request.node.name,
        layer=meta.layer if meta else "service-api",
        suite=meta.suite if meta else "",
        covers=meta.covers if meta else (),
    )
    yield recorder
    cleanup_report = resource_registry.cleanup_all()
    artifact_dir = os.environ.get("E2E_ARTIFACT_DIR", "").strip()
    if artifact_dir:
        recorder.write_result(Path(artifact_dir), cleanup_report=cleanup_report)
    if cleanup_report["status"] == "FAIL":
        failed = [
            f"{item['kind']} {item['resource_id']}"
            for item in cleanup_report["items"]
            if item["status"] == "FAIL"
        ]
        pytest.fail("E2E cleanup failed for: " + ", ".join(failed), pytrace=False)


@pytest.fixture
def sim_api(
    e2e_recorder: E2ERecorder,
    resource_registry: ResourceRegistry,
) -> SimApiClient:
    """Simulator OpenAPI client; skips cleanly when SIM_GATEWAY_URL is unset."""
    gateway = os.environ.get("SIM_GATEWAY_URL", "").strip()
    if not gateway:
        e2e_recorder.mark_not_run("SIM_GATEWAY_URL not configured")
        pytest.skip("SIM_GATEWAY_URL not configured; simulator E2E skipped")
    try:
        client = SimApiClient.from_env(
            registry=resource_registry,
            run_id=e2e_recorder.case_run_id,
        )
        client.login()
    except Exception as exc:
        e2e_recorder.mark_blocked(f"Simulator login preflight failed: {exc}")
        raise
    return client
