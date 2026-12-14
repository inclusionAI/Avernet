"""Observe real worker concurrency, owner cancellation and cached key policy."""

from time import monotonic, sleep

from avernet_e2e.marker import e2e_case

from . import test_openapi_runtime as runtime_support
from .http_contract import expect_json

# Reuse the existing HTTP fixture objects without importing a conftest module.
bound_bot = runtime_support.bound_bot
runtime_key = runtime_support.runtime_key
TERMINAL_STATES = runtime_support.TERMINAL_STATES
wait_for_execution = runtime_support.wait_for_execution


def wait_cache_window(seconds):
    """Allow existing worker/key caches to expire; never change their settings."""
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        sleep(max(0, min(1, deadline - monotonic())))


@e2e_case(
    id="BAAS-GOLDEN-POLICY-001",
    suite="baas-runtime-policy-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/v1/system-configs",
        "GET /api/v1/system-configs/{conf_key}",
        "DELETE /api/v1/system-configs/{conf_key}",
        "POST /api/v1/bot-qpm",
        "GET /api/v1/bot-qpm/{bot_id}",
        "DELETE /api/v1/bot-qpm/{bot_id}",
        "POST /openapi/v1/runs",
        "GET /openapi/v1/runs/{run_id}",
        "POST /openapi/v1/runs/{run_id}/abort",
        "POST /api/v1/api-keys/{api_key_prefix}/allowed-bots/grant",
        "POST /api/v1/api-keys/{api_key_prefix}/allowed-bots/revoke",
        "PATCH /api/v1/api-keys/{api_key_prefix}/status",
        "POST /openapi/v1/messages",
    ],
    summary="Enforce qpm=1 against overlapping real Runs, abort the running owner, complete queued and recovery work, then revoke and restore cached grants",
)
def test_concurrency_abort_and_policy(
    bound_bot, runtime_key, simulator_baas, resource_registry, e2e_recorder
):
    backend, bot_id = bound_bot
    call, issue = runtime_key
    _, owner = issue("bot", bot_id)
    app_path, app_headers = issue("app", "policy-" + e2e_recorder.case_run_id)
    grant = {"bot_id": bot_id}
    qpm_path = "/api/v1/bot-qpm/" + bot_id

    def status(path):
        return call("GET", path, headers=owner)["status"]

    def start(message, *, session_id=None):
        result = call(
            "POST",
            "/openapi/v1/runs",
            headers=owner,
            json={
                "message": message,
                "metadata": {"session_id": session_id} if session_id else {},
            },
        )
        path = "/openapi/v1/runs/" + result["run_id"]

        def cleanup_run():
            if status(path) not in TERMINAL_STATES:
                call("POST", path + "/abort", headers=owner)
                backend.wait_until(
                    lambda: terminal(path), timeout=120, desc="Run cleanup"
                )

        resource_registry.register("Golden Run", path, cleanup_run)
        return path

    def terminal(path):
        row = call("GET", path, headers=owner)
        return row["status"] in TERMINAL_STATES, row

    def message(prompt):
        row = call(
            "POST",
            "/openapi/v1/messages",
            headers=app_headers,
            json={"bot_id": bot_id, "message": prompt},
        )
        path = "/openapi/v1/messages/" + row["message_id"]
        pending = True

        def cleanup_message():
            if pending:
                row = call("GET", path, headers=app_headers)
                if row["status"] not in TERMINAL_STATES:
                    call("POST", path + "/abort", headers=app_headers)

                    def message_terminal():
                        row = call("GET", path, headers=app_headers)
                        return row["status"] in TERMINAL_STATES, row

                    backend.wait_until(
                        message_terminal, timeout=120, desc="message cleanup"
                    )

        resource_registry.register("Golden message", path, cleanup_message)
        result = wait_for_execution(backend, call, path, app_headers)
        pending = False
        return result

    # Only this disposable Bot enters the QPM-enforcing queue dispatcher.
    route_key = "bot_run.dispatcher_route." + bot_id
    route_path = "/api/v1/system-configs/" + route_key
    missing_route = expect_json(simulator_baas("GET", route_path), 404)
    assert missing_route["detail"]["error_code"] == "CONFIG_NOT_FOUND"
    expect_json(
        simulator_baas(
            "POST",
            "/api/v1/system-configs",
            json={
                "conf_key": route_key,
                "conf_value": "QueueTaskMessageDispatcher",
                "name": "Golden policy temporary Bot route",
            },
        ),
        201,
    )

    def cleanup_route():
        expect_json(simulator_baas("DELETE", route_path))
        missing = expect_json(simulator_baas("GET", route_path), 404)
        assert missing["detail"]["error_code"] == "CONFIG_NOT_FOUND"

    resource_registry.register("Golden dispatcher route", route_key, cleanup_route)
    route = expect_json(simulator_baas("GET", route_path))["data"]
    e2e_recorder.expect(
        "temporary Bot queue route", route["conf_value"], "QueueTaskMessageDispatcher"
    )

    # This Bot was created by this test; a pre-existing QPM row is a failure,
    # rather than permission to overwrite someone else's configuration.
    absent = expect_json(simulator_baas("GET", qpm_path), 404)
    e2e_recorder.expect(
        "no previous QPM configuration",
        absent["detail"]["error_code"],
        "QPM_CONFIG_NOT_FOUND",
    )
    expect_json(
        simulator_baas("POST", "/api/v1/bot-qpm", json={"bot_id": bot_id, "qpm": 1}),
        201,
    )

    def cleanup_qpm():
        expect_json(simulator_baas("DELETE", qpm_path))
        missing = expect_json(simulator_baas("GET", qpm_path), 404)
        assert missing["detail"]["error_code"] == "QPM_CONFIG_NOT_FOUND"

    resource_registry.register("Golden QPM", bot_id, cleanup_qpm)
    row = expect_json(simulator_baas("GET", qpm_path))["data"]
    e2e_recorder.expect(
        "configured concurrency", (row["bot_id"], row["qpm"]), (bot_id, 1)
    )
    wait_cache_window(35)  # Current worker refresh interval is 30 seconds.
    first = start(
        "Use your shell tool to run `sleep 45`. Wait for the command to finish, then reply only LONG-DONE. Do not answer before it finishes."
    )

    def running():
        current = status(first)
        assert current not in TERMINAL_STATES, (
            "long Run finished before concurrency could be observed"
        )
        return current == "RUNNING", current

    backend.wait_until(running, timeout=30, desc="real long Run running")
    second = start("Reply only QUEUED-RECOVERED.")
    # Observe both on every sample. A single PENDING response is only admission.
    deadline = monotonic() + 8
    samples = 0
    while monotonic() < deadline:
        e2e_recorder.expect("first holds worker slot", status(first), "RUNNING")
        e2e_recorder.expect(
            "second cannot execute while slot occupied", status(second), "PENDING"
        )
        samples += 1
        sleep(1)
    e2e_recorder.expect("sustained concurrency observation", samples >= 5, True)
    aborted = call("POST", first + "/abort", headers=owner)
    e2e_recorder.expect("owner abort accepted", aborted["ok"], True)
    stopped = backend.wait_until(
        lambda: terminal(first), timeout=60, desc="owner abort terminal"
    )
    e2e_recorder.expect(
        "real owner terminal cancellation", stopped["status"], "ABORTED"
    )
    result = wait_for_execution(backend, call, second, owner)
    e2e_recorder.expect(
        "queued work recovers after release",
        result["result"]["content"].strip(),
        "QUEUED-RECOVERED",
    )
    # Observe beyond the long task's natural duration to catch terminal overwrite.
    wait_cache_window(46)
    e2e_recorder.expect("cancelled Run remains cancelled", status(first), "ABORTED")
    cancelled_session = stopped["session_id"]
    assert cancelled_session, "cancelled Run must expose its actual session"
    recovery = start("Reply only OWNER-RECOVERED.", session_id=cancelled_session)
    recovered = wait_for_execution(backend, call, recovery, owner)
    e2e_recorder.expect(
        "cancelled session can execute again",
        recovered["session_id"],
        cancelled_session,
    )
    e2e_recorder.expect(
        "owner can run after cancel",
        recovered["result"]["content"].strip(),
        "OWNER-RECOVERED",
    )

    call("POST", app_path + "/allowed-bots/grant", json=grant)
    warm = message("Reply only GRANT-WARMED.")
    e2e_recorder.expect(
        "valid granted key executes",
        warm["result"]["content"].strip(),
        "GRANT-WARMED",
    )
    call("POST", app_path + "/allowed-bots/revoke", json=grant)
    # Current API-key positive cache TTL is 60 seconds, across workers.
    wait_cache_window(65)
    denied = simulator_baas(
        "POST",
        "/openapi/v1/messages",
        headers=app_headers,
        json={"bot_id": bot_id, "message": "Must be denied"},
    )
    e2e_recorder.expect("valid key without Bot grant denied", denied.status_code, 403)
    e2e_recorder.expect(
        "grant denied business code", denied.json()["detail"]["code"], 40301
    )
    call("POST", app_path + "/allowed-bots/grant", json=grant)
    wait_cache_window(65)
    restored = message("Reply only GRANT-RESTORED.")
    e2e_recorder.expect(
        "restored grant executes",
        restored["result"]["content"].strip(),
        "GRANT-RESTORED",
    )
    call("PATCH", app_path + "/status", json={"action": "revoke"})
    wait_cache_window(65)
    invalid = simulator_baas(
        "POST",
        "/openapi/v1/messages",
        headers=app_headers,
        json={"bot_id": bot_id, "message": "Must be rejected"},
    )
    e2e_recorder.expect(
        "warmed revoked key rejected after cache TTL", invalid.status_code, 401
    )
    cold_path, cold_headers = issue("app", "cold-" + e2e_recorder.case_run_id)
    call("PATCH", cold_path + "/status", json={"action": "revoke"})
    cold = simulator_baas(
        "POST",
        "/openapi/v1/messages",
        headers=cold_headers,
        json={"bot_id": bot_id, "message": "Must be rejected"},
    )
    e2e_recorder.expect("cold revoked key rejected", cold.status_code, 401)
