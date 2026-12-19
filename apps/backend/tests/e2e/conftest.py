"""Expose shared avernet_e2e fixtures for apps/backend OpenAPI E2E tests."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import jwt
import pytest

from tests.community.framework.fixtures import app_with_testing_modules, world  # noqa: F401

if (
    _ROOT_E2E_DIR := str(Path(__file__).resolve().parents[4] / "tests" / "e2e")
) not in sys.path:
    sys.path.insert(0, _ROOT_E2E_DIR)

from avernet_e2e.plugin import (
    e2e_recorder,
    pytest_configure,
    resource_registry,
    sim_api,
)
from avernet_e2e.recorder import AssertionRecord
from avernet_e2e.sim_client import BotAuthorizationRequired, ensure_owner_baseline_bot

from tests.e2e.simulator_data import (  # noqa: F401
    collaboration_context,
    disabled_import_rule,
    gateway_app_key,
    governed_catalog,
    initialization_skill,
    routing_rule,
    simulator_data,
    trace_id,
)
from tests.e2e.task_projection_fixtures import (  # noqa: F401
    completed_collaboration,
    completed_todo,
    projection_snapshot,
)

__all__ = ["e2e_recorder", "pytest_configure", "resource_registry", "sim_api"]


_CASE_RECORDER = pytest.StashKey()


@pytest.fixture(autouse=True)
def _attach_recorder(request):
    mark = request.node.get_closest_marker("e2e_case")
    try:
        if mark and mark.kwargs["meta"].layer == "service-api":
            # Keep each ASGI client and database alive until recorded cleanup runs.
            request.getfixturevalue("backend_client")
    finally:
        # Also capture fixture failures before pytest has populated funcargs.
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
def golden_bot_path(request, sim_api, e2e_recorder):
    ensure_owner_baseline_bot(sim_api, e2e_recorder)
    return request.getfixturevalue("bot_path")


@pytest.fixture
def api(sim_api):
    def call(method, route, expected_status=200, *, body=None, **query):
        actual, envelope = sim_api.request(
            method, route, query={"user_id": sim_api.staff_id, **query}, body=body
        )
        assert actual == expected_status, (
            f"{method} {route}: expected {expected_status}, got {actual}"
        )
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


@pytest.fixture
def simulator_space(api, sim_api, track):
    root = "/openapi/v1/bots/spaces"
    space = api(
        "POST",
        root + "/create",
        201,
        body={"space_name": "E2E-" + sim_api.run_id, "skipSC": True},
    )
    path = f"{root}/{space['space_id']}"
    track("space", path, read_path=path + "/members")
    return space["space_id"], path


@pytest.fixture(scope="session")
def signing_key():
    import secrets

    return secrets.token_urlsafe(48)


@pytest.fixture
def asgi_environment(signing_key, tmp_path, request):
    import os

    values = {
        "AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE": signing_key,
        "DEPLOY_PROFILE": "test",
        "AIDESKTOP_ROOT": str(tmp_path),
    }
    mark = request.node.get_closest_marker("e2e_case")
    if mark and mark.kwargs["meta"].id.startswith("BACKEND-LEGACY-MCP-"):
        import json

        catalog = tmp_path / "mcp-catalog.json"
        catalog.write_text(
            json.dumps(
                {
                    "servers": [
                        {
                            "serverCode": "p2c.remote",
                            "name": "P2C Remote",
                            "runMode": "REMOTE",
                            "networkType": "INTERNET",
                            "tenant": "default",
                            "endpoint": "http://127.0.0.1:9/mcp",
                            "transportProtocol": "STREAMABLE_HTTP",
                            "endpoints": [
                                {
                                    "env": "PROD",
                                    "networkType": "INTERNET",
                                    "transportProtocol": "STREAMABLE_HTTP",
                                    "url": "http://127.0.0.1:9/mcp",
                                }
                            ],
                            "tools": [
                                {
                                    "name": "echo",
                                    "inputSchema": {
                                        "type": "object",
                                        "properties": {"extInfo": {"type": "string"}},
                                    },
                                }
                            ],
                        }
                    ]
                }
            )
        )
        values["SINGLEBOX_ACCEPTANCE_MCP_FIXTURE_FILE"] = str(catalog)
    previous = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@pytest.fixture
def backend_client(request, asgi_environment):
    from agentclaw.community.di.config import SecretNamesConfig
    from agentclaw.community.plugin_api.secret_resolver import SecretResolver
    from agentclaw.community.utils.gateway_principal_config import (
        init_principal_verifier_config,
    )
    from fastapi.testclient import TestClient

    app = request.getfixturevalue("app_with_testing_modules")
    injector = app.state.injector
    init_principal_verifier_config(
        injector.get(SecretResolver),
        injector.get(SecretNamesConfig).gateway_principal_signing_key,
        strict=True,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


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
        files=None,
        data=None,
        application=None,
        query=None,
        headers=None,
        include_user_id=True,
        expected_code=None,
        raw=False,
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
            headers={**(headers or {}), "X-Avernet-Principal": token},
            params={**({"user_id": actor} if include_user_id else {}), **(query or {})},
            json=body,
            files=files,
            data=data,
        )
        assert status is None or response.status_code == status, (
            f"{method} {path}: expected {status}, got {response.status_code}"
        )
        if raw:
            return response
        envelope = response.json()
        if expected_code is not None:
            e2e_recorder.expect("public response code", envelope["code"], expected_code)
        return envelope.get("data")

    return call, owner


def _binary_client(sim_api, registry, base_url):
    from urllib.parse import urlsplit

    import httpx

    client = httpx.Client(
        base_url=base_url,
        headers={"Origin": sim_api.referer_url, "Referer": sim_api.referer_url},
        params={"user_id": sim_api.staff_id},
        timeout=60,
    )

    def close():
        client.close()
        assert client.is_closed

    # Recorded HTTP cleanup runs before its transport closes.
    registry.register("binary HTTP transport", base_url, close)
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
    return client


@pytest.fixture
def binary_api(sim_api, resource_registry):
    return _binary_client(sim_api, resource_registry, sim_api.gateway_url)


@pytest.fixture
def legacy_binary_api(sim_api, resource_registry):
    return _binary_client(sim_api, resource_registry, sim_api.legacy_base_url)


@pytest.fixture
def track_service_bot(sim_api, resource_registry):
    def register(bot_path):
        def remove():
            query = {"user_id": sim_api.staff_id}

            def delete_draft():
                # Conversion can still hold the resource lock after the draft appears.
                status, _ = sim_api.request(
                    "DELETE", bot_path + "/lifecycle", query=query
                )
                if status == 409:
                    return False, status
                assert status in (200, 404), f"delete service lifecycle: HTTP {status}"
                return True, status

            sim_api.wait_until(delete_draft, timeout=60, desc="service draft deletion")
            status, _ = sim_api.request("GET", bot_path, query=query)
            assert status == 404, f"deleted service bot readback: HTTP {status}"

        resource_registry.register("service bot", bot_path, remove)

    return register


@pytest.fixture
def service_bot(sim_api, track_service_bot, e2e_recorder):
    import os

    status, envelope = sim_api.request(
        "POST",
        "/openapi/v1/bots",
        query={"user_id": sim_api.staff_id},
        body={
            "bot_name": "publish-" + sim_api.run_id,
            "bot_desc": "Publication policy",
            "engine": "openclaw",
            "bot_type": "service",
            "cluster_name": os.environ.get("SIM_CLUSTER_NAME", "ACRA"),
        },
    )
    data = envelope.get("data") if isinstance(envelope, dict) else None
    bot_id = data.get("bot_id") if isinstance(data, dict) else None
    # The create endpoint can return an owned retry handle with HTTP 500.
    retained = (
        status == 500 and isinstance(data, dict) and data.get("retryable") is True
    )
    if isinstance(bot_id, str) and bot_id and (status == 201 or retained):
        track_service_bot(f"/openapi/v1/bots/{bot_id}")
    e2e_recorder.expect("service Bot created", status, 201)
    assert isinstance(bot_id, str) and bot_id, (
        "service Bot creation did not return an identifier"
    )
    return f"/openapi/v1/bots/{bot_id}"


@pytest.fixture
def baseline(e2e_recorder):
    """Read the identifiers of dedicated Simulator resources for a journey."""
    import os

    def required(name, *, default=None):
        value = os.environ.get(name, default)
        if not value:
            reason = f"{name} must identify the Simulator baseline for this case"
            e2e_recorder.mark_blocked(reason)
            pytest.fail(reason)
        return value

    return required


@pytest.fixture
def legacy_api(sim_api):
    """Return status and the complete legacy payload, including errors/text."""

    def call(method, path, *, body=None, query=None):
        return sim_api.request(
            method,
            path,
            body=body,
            query={"user_id": sim_api.staff_id, **(query or {})},
        )

    return call


@pytest.fixture
def legacy_signed_api(signed_api):
    """Bind LocalAuth to the signed actor independently of spoofable queries."""
    signed_call, owner = signed_api

    def call(
        method,
        path,
        status=200,
        *,
        actor=owner,
        body=None,
        query=None,
        data=None,
        files=None,
        headers=None,
        raw=False,
        include_user_id=None,
    ):
        actor_headers = {
            key: value
            for key, value in (headers or {}).items()
            if key.lower() != "x-user-id"
        }
        response = signed_call(
            method,
            path,
            status,
            actor=actor,
            body=body,
            query=query,
            headers={**actor_headers, "x-user-id": actor},
            data=data,
            files=files,
            raw=True,
            include_user_id=(
                not path.startswith("/api/spaces")
                if include_user_id is None
                else include_user_id
            ),
        )
        if raw:
            return response
        try:
            payload = response.json()
        except ValueError:
            payload = response.text
        return response.status_code, payload

    return call, owner
