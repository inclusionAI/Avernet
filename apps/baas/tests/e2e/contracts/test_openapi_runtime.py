"""Exercise BaaS OpenAPI with a disposable Backend-bound Bot."""

from uuid import uuid4

import pytest
from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import BotAuthorizationRequired, SimApiClient

from .http_contract import bearer, expect_json

KEYS = "/api/v1/api-keys"
TERMINAL_STATES = {"COMPLETED", "FAILED", "TIME_OUT", "ABORTED"}


@pytest.fixture
def bound_bot(simulator_baas, resource_registry, e2e_recorder):
    backend = SimApiClient.from_env(
        registry=resource_registry, run_id=e2e_recorder.case_run_id
    )
    try:
        backend.login()
        inventory_status, inventory = backend.request(
            "GET",
            "/openapi/v1/bots",
            query={"user_id": backend.staff_id, "page_size": 1},
        )
        assert inventory_status == 200, (
            f"Backend Bot inventory returned {inventory_status}"
        )
        if not inventory["data"]["items"]:
            e2e_recorder.mark_blocked(
                "The test owner needs a baseline Bot before creating a deletable Bot"
            )
            pytest.skip("Backend protects the first Bot of an owner from deletion")
        status, _, bot_id = backend.create_bot_with_manifest(name_prefix="baas-openapi")
        assert status == 202 and bot_id, f"Backend Bot creation returned {status}"
        assert backend.wait_bot_terminal(bot_id) == "READY"
    except BotAuthorizationRequired:
        e2e_recorder.mark_blocked("Simulator requires interactive Passport consent")
        pytest.skip("Simulator requires interactive Passport consent")
    return backend, f"{bot_id}:{backend.staff_id}"


@pytest.fixture
def runtime_key(simulator_baas, resource_registry):
    def call(method, path, **kwargs):
        envelope = expect_json(simulator_baas(method, path, **kwargs))
        assert envelope["code"] == 0, f"{method} {path} returned a business error"
        return envelope["data"]

    def issue(key_type, app_id):
        key = call(
            "POST",
            f"{KEYS}/{key_type}",
            json={"app_id": app_id, "key_name": "e2e-" + uuid4().hex[:10]},
        )
        prefix = key["api_key_prefix"]
        path = f"{KEYS}/{prefix}"

        def revoke():
            # Revoke is a state transition: repeating it on REVOKED returns 400.
            # Keep the final readback even when business steps already revoked it.
            if call("GET", path)["status"] != "REVOKED":
                assert (
                    call("PATCH", path + "/status", json={"action": "revoke"})["status"]
                    == "REVOKED"
                )
            assert call("GET", path)["status"] == "REVOKED"

        resource_registry.register("API key", prefix, revoke)
        return path, bearer(key["api_key"])

    return call, issue


def wait_for_execution(backend, call, path, headers):
    def poll():
        result = call("GET", path, headers=headers)
        return result["status"] in TERMINAL_STATES, result["status"]

    assert (
        backend.wait_until(poll, timeout=120, desc="BaaS execution terminal state")
        == "COMPLETED"
    )
    return call("GET", path, headers=headers)


@e2e_case(
    id="BAAS-MSG-001",
    layer="simulator",
    suite="baas-openapi",
    state="ready",
    covers=[
        "POST /api/v1/api-keys/app",
        "POST /api/v1/api-keys/{api_key_prefix}/allowed-bots/grant",
        "PATCH /api/v1/api-keys/{api_key_prefix}/status",
        "GET /api/v1/api-keys/{api_key_prefix}",
        "POST /openapi/v1/messages",
        "GET /openapi/v1/messages/{message_id}",
        "GET /openapi/v1/sessions/{session_id}/messages",
    ],
    summary="Deliver a message to a bound Bot and reconcile its terminal result with session history",
)
def test_message_result_matches_session(
    bound_bot, runtime_key, resource_registry, e2e_recorder
):
    backend, bot_id = bound_bot
    call, issue = runtime_key
    key_path, headers = issue("app", "e2e-" + e2e_recorder.case_run_id)
    call("POST", key_path + "/allowed-bots/grant", json={"bot_id": bot_id})
    prompt = f"Reply briefly. Test reference {e2e_recorder.case_run_id}."
    accepted = call(
        "POST",
        "/openapi/v1/messages",
        headers=headers,
        json={"bot_id": bot_id, "message": prompt},
    )
    message_id = accepted["message_id"]
    assert message_id
    result = wait_for_execution(
        backend, call, f"/openapi/v1/messages/{message_id}", headers
    )
    e2e_recorder.expect("message correlation", result["message_id"], message_id)
    e2e_recorder.expect(
        "message output is present", bool(result["result"]["content"]), True
    )
    session_id = result["session_id"]
    assert session_id
    history = call(
        "GET",
        f"/openapi/v1/sessions/{session_id}/messages",
        headers=headers,
        params={"bot_id": bot_id},
    )
    e2e_recorder.expect("session correlation", history["session_id"], session_id)
    e2e_recorder.expect(
        "submitted text is in history",
        any(
            prompt in message["content"]
            for message in history["messages"]
            if message.get("content")
        ),
        True,
    )


@e2e_case(
    id="BAAS-RUN-001",
    layer="simulator",
    suite="baas-openapi",
    state="ready",
    covers=[
        "POST /api/v1/api-keys/bot",
        "PATCH /api/v1/api-keys/{api_key_prefix}/status",
        "GET /api/v1/api-keys/{api_key_prefix}",
        "POST /openapi/v1/runs",
        "GET /openapi/v1/runs/{run_id}",
        "POST /openapi/v1/runs/{run_id}/abort",
    ],
    summary="Complete a Run under its issuing key and hide its result and abort operation from a second valid key",
)
def test_run_result_is_scoped_to_issuing_key(
    bound_bot, runtime_key, simulator_baas, resource_registry, e2e_recorder
):
    backend, bot_id = bound_bot
    call, issue = runtime_key
    _, owner = issue("bot", bot_id)
    _, other = issue("bot", bot_id)

    accepted = call(
        "POST",
        "/openapi/v1/runs",
        headers=owner,
        json={"message": "Reply briefly with the word READY."},
    )
    run_id = accepted["run_id"]
    assert run_id
    path = f"/openapi/v1/runs/{run_id}"
    result = wait_for_execution(backend, call, path, owner)
    e2e_recorder.expect("Run correlation", result["run_id"], run_id)
    e2e_recorder.expect(
        "Run output is present", bool(result["result"]["content"]), True
    )
    for method, route in (("GET", path), ("POST", path + "/abort")):
        denied = expect_json(simulator_baas(method, route, headers=other))
        e2e_recorder.expect(
            method + " is hidden from another valid Key",
            (denied["code"], denied.get("data")),
            (60001, None),
        )
    e2e_recorder.expect(
        "owner Run remains terminal",
        call("GET", path, headers=owner)["status"],
        "COMPLETED",
    )
