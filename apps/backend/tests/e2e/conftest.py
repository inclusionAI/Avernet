"""Expose shared avernet_e2e fixtures for apps/backend OpenAPI E2E tests."""

from __future__ import annotations

import sys
import time

from pathlib import Path

import jwt
import pytest

_ROOT_E2E_DIR = str(Path(__file__).resolve().parents[4] / "tests" / "e2e")
if _ROOT_E2E_DIR not in sys.path:
    sys.path.insert(0, _ROOT_E2E_DIR)

from avernet_e2e.sim_client import BotAuthorizationRequired  # noqa: E402
from avernet_e2e.recorder import AssertionRecord  # noqa: E402
from avernet_e2e.plugin import (  # noqa: E402, F401
    e2e_recorder,
    pytest_configure,
    resource_registry,
    sim_api,
)

__all__ = ["e2e_recorder", "pytest_configure", "resource_registry", "sim_api"]


_CASE_RECORDER = pytest.StashKey()


@pytest.fixture(autouse=True)
def _attach_recorder(request, e2e_recorder):
    # funcargs may still be incomplete when a dependent setup fixture raises.
    request.node.stash[_CASE_RECORDER] = e2e_recorder


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when not in ("setup", "call") or not report.failed:
        return
    recorder = item.stash.get(_CASE_RECORDER, None)
    if recorder is None or recorder.blocked_reason or recorder.not_run_reason:
        return
    if call.excinfo.errisinstance(BotAuthorizationRequired):
        recorder.mark_blocked(str(call.excinfo.value))
        return
    if all(check.passed for check in recorder.assertions):
        # A timeout or schema error may escape before expect() receives a value.
        # Record only the exception type so response bodies cannot enter evidence.
        recorder.assertions.append(
            AssertionRecord(
                id=f"{report.when} completed",
                passed=False,
                expected="success",
                actual=call.excinfo.typename,
            )
        )


@pytest.fixture
def bot_path(sim_api, e2e_recorder):
    status, _, bot_id = sim_api.create_bot_with_manifest(name_prefix="journey")
    e2e_recorder.expect("manifest accepted", status, 202)
    e2e_recorder.expect("bot provisioned", sim_api.wait_bot_terminal(bot_id), "READY")
    return f"/openapi/v1/bots/{bot_id}"


@pytest.fixture
def api(sim_api):
    def call(method, route, status=200, *, body=None, **query):
        actual, envelope = sim_api.request(
            method, route, query={"user_id": sim_api.staff_id, **query}, body=body
        )
        assert actual == status, f"{method} {route}: expected {status}, got {actual}"
        return envelope.get("data")

    return call


@pytest.fixture
def listed_item(api):
    """Find a resource by identity in a paginated Simulator collection."""

    def find(path, field, value, **query):
        page = 1
        while True:
            result = api("GET", path, page=page, page_size=50, **query)
            for item in result["items"]:
                if item[field] == value:
                    return item
            if not result["items"] or page * 50 >= result["total"]:
                pytest.fail(f"{field}={value!r} absent from {path}")
            page += 1

    return find


@pytest.fixture
def track(resource_registry, api):
    def register(kind, route, *, read_path=None, before_delete=None, **query):
        def remove():
            if before_delete:
                before_delete()
            api("DELETE", route, **query)
            api("GET", read_path or route, 404, **query)

        resource_registry.register(kind, route, remove)

    return register


@pytest.fixture(scope="session")
def signing_key():
    import secrets

    return secrets.token_urlsafe(48)


@pytest.fixture(scope="session")
def backend_client(signing_key):
    import os
    from fastapi.testclient import TestClient

    variable_name = "AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE"
    previous_key = os.environ.get(variable_name)
    os.environ[variable_name] = signing_key
    previous = os.environ.get("DEPLOY_PROFILE")
    os.environ["DEPLOY_PROFILE"] = "test"
    try:
        from agentclaw.community.adapters.http.app import app

        with TestClient(app) as client:
            yield client
    finally:
        if previous_key is None:
            os.environ.pop(variable_name, None)
        else:
            os.environ[variable_name] = previous_key
        if previous is None:
            os.environ.pop("DEPLOY_PROFILE", None)
        else:
            os.environ["DEPLOY_PROFILE"] = previous


@pytest.fixture
def signed_api(backend_client, signing_key, e2e_recorder):
    owner = "owner-" + e2e_recorder.case_run_id

    def call(
        method,
        path,
        status=200,
        *,
        actor=owner,
        body=None,
        application=None,
        query=None,
        include_user_id=True,
        expected_code=None,
    ):
        now = int(time.time())
        principals = [
            {
                "type": "user",
                "subject": {"id": actor, "username": actor + "@example.test"},
            }
        ]
        if application:
            principals.append(
                {
                    "type": "app",
                    "tenant": "avernet",
                    "app": {
                        "app_id": application,
                        "app_name": "E2E",
                        "owners": actor,
                        "tenant": "avernet",
                    },
                }
            )
        token = jwt.encode(
            {
                "iss": "gateway",
                "aud": "backend",
                "iat": now,
                "exp": now + 60,
                "principals": principals,
            },
            signing_key,
            algorithm="HS256",
        )
        response = backend_client.request(
            method,
            path,
            headers={"X-Avernet-Principal": token},
            params={**({"user_id": actor} if include_user_id else {}), **(query or {})},
            json=body,
        )
        assert response.status_code == status, (
            f"{method} {path}: expected {status}, got {response.status_code}"
        )
        envelope = response.json()
        if expected_code is not None:
            e2e_recorder.expect("public response code", envelope["code"], expected_code)
        return envelope.get("data")

    return call, owner


@pytest.fixture
def binary_api(sim_api):
    import httpx
    from urllib.parse import urlsplit

    with httpx.Client(
        base_url=sim_api.gateway_url,
        headers={"Origin": sim_api.referer_url, "Referer": sim_api.referer_url},
        params={"user_id": sim_api.staff_id},
        timeout=60,
    ) as client:
        login = client.get(
            sim_api.referer_url + "/_dev/login",
            params={
                "next": str(urlsplit(sim_api.referer_url).port or 12009),
                "staff_id": sim_api.staff_id,
                "nick_name": sim_api.nick_name,
            },
            follow_redirects=True,
        )
        login.raise_for_status()
        yield client


@pytest.fixture
def track_service_bot(sim_api, resource_registry):
    def register(bot_path):
        def remove():
            query = {"user_id": sim_api.staff_id}
            status, _ = sim_api.request("DELETE", bot_path + "/lifecycle", query=query)
            assert status in (200, 404), f"delete service lifecycle: HTTP {status}"
            status, _ = sim_api.request("GET", bot_path, query=query)
            assert status == 404, f"deleted service bot readback: HTTP {status}"

        resource_registry.register("service bot", bot_path, remove)

    return register


@pytest.fixture
def service_bot(api, sim_api, track_service_bot):
    import os

    bot = api(
        "POST",
        "/openapi/v1/bots",
        201,
        body={
            "bot_name": "publish-" + sim_api.run_id,
            "bot_desc": "Publication policy",
            "engine": "openclaw",
            "bot_type": "service",
            "cluster_name": os.environ.get("SIM_CLUSTER_NAME", "ACRA"),
        },
    )
    path = f"/openapi/v1/bots/{bot['bot_id']}"
    track_service_bot(path)
    return path


@pytest.fixture
def baseline(e2e_recorder):
    """Read the identifiers of dedicated Simulator resources for a journey."""
    import os

    def required(name):
        value = os.environ.get(name)
        if not value:
            reason = f"{name} must identify the Simulator baseline for this case"
            e2e_recorder.mark_blocked(reason)
            pytest.fail(reason)
        return value

    return required
