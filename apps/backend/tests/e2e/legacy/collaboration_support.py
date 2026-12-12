"""Legacy collaboration contracts, verified through real HTTP handlers."""

import pytest


@pytest.fixture
def local_api(legacy_signed_api):
    invoke, owner = legacy_signed_api

    def call(method, path, status=200, *, raw=False, include_user_id=True, **kwargs):
        response = invoke(
            method, path, status, raw=True, include_user_id=include_user_id, **kwargs
        )
        if raw:
            return response
        payload = response.json()
        if status < 300:
            assert payload["code"] in (200000, 201000, 202000, 204000)
        return payload.get("data")

    return call, owner


@pytest.fixture
def api(legacy_api):
    def call(method, path, expected_status=200, *, body=None, **query):
        status, payload = legacy_api(method, path, body=body, query=query)
        assert status == expected_status, (
            f"{method} {path}: expected {expected_status}, got {status}"
        )
        if status < 300:
            assert payload["code"] in (200000, 201000, 202000, 204000)
        return payload.get("data")

    return call


@pytest.fixture
def runtime_guard(sim_api, resource_registry, e2e_recorder):
    from tests.e2e.legacy.bot_support import track_personal_baas

    return track_personal_baas(sim_api, resource_registry, e2e_recorder)


@pytest.fixture
def bot_path(runtime_guard, sim_api, resource_registry, e2e_recorder):
    from tests.e2e.legacy.bot_support import track_legacy_bot

    require_owner_baseline(sim_api, e2e_recorder)
    status, _, bot_id = sim_api.create_bot_with_manifest(name_prefix="p3a")
    if bot_id:
        runtime_guard.add(bot_id)
        track_legacy_bot(sim_api, resource_registry, bot_id)
    e2e_recorder.expect("manifest accepted", status, 202)
    e2e_recorder.expect("bot provisioned", sim_api.wait_bot_terminal(bot_id), "READY")
    return f"/openapi/v1/bots/{bot_id}"


def require_owner_baseline(sim_api, e2e_recorder):
    # The owner's earliest Bot is protected by the public deletion contract.
    status, payload = sim_api.request(
        "GET", "/openapi/v1/bots", query={"user_id": sim_api.staff_id}
    )
    assert status == 200
    if not payload["data"]["items"]:
        reason = (
            "A pre-existing owner Bot is required so the disposable Bot is deletable"
        )
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)


@pytest.fixture
def task_route_ready(legacy_api, e2e_recorder):
    """Check routing before creating resources that need this legacy surface."""
    status, payload = legacy_api(
        "GET", "/api/v1/collaboration/tasks/todo-template-capabilities"
    )
    if status != 200 or not isinstance(payload, dict) or payload.get("code") != 200000:
        reason = f"Legacy task route preflight failed: HTTP {status}; expected Backend capabilities envelope"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert payload["data"]["supported_schema_versions"]
