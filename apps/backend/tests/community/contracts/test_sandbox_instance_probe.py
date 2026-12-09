"""Exercise the real route/DI with a no-network sandbox SDK execution seam."""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.api.sandbox_instance_probe import SandboxInstanceProbe
from agentclaw.community.core.access import admin_scopes
from agentclaw.community.kernel.device_dto import CommandResult
from agentclaw.community.plugin_api.sandbox_runtime import (
    SandboxRuntimeClient,
    SandboxRuntimeUnavailableError,
)
from agentclaw.community.plugin_api.tracer import TracerPlugin

ROUTE = "/api/system/health/sandbox-instance"
RAW_ID = "ARCA-SANDBOX-11111111-2222-3333-4444-555555555555"
SANDBOX = RAW_ID + "@2"
RELAY_READY = {
    "engine": "aicoding",
    "ready": True,
    "status": "ready",
    "process": {"engine": "aicoding", "running": True},
}
TRANSITIONS = [
    {},
    {"transition": None},
    {"transition": {"operation": "restarting", "phase": "restarting_process"}},
]


def result(payload, status=200):
    return CommandResult(stdout=json.dumps(payload) + f"\n{status:03d}")


@pytest.fixture
def probe_client(app_with_testing_modules, world, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset({"ops"}))
    runtime = world.get(SandboxRuntimeClient)
    execute = Mock(return_value=result(RELAY_READY))
    monkeypatch.setattr(runtime, "exec_command", execute)
    proxy = Mock(side_effect=AssertionError("probe must not use the HTTP proxy"))
    monkeypatch.setattr(runtime, "build_proxy_request", proxy)
    yield TestClient(app_with_testing_modules), execute
    proxy.assert_not_called()


def probe(client, *, actor="ops", sandbox=SANDBOX, env="prod"):
    return client.get(
        ROUTE, params={"sandbox_id": sandbox, "env": env}, cookies={"staff_id": actor}
    )


def test_internal_job_needs_no_user(probe_client, world, monkeypatch):
    _, execute = probe_client
    check = Mock(side_effect=AssertionError("no user authorization inside service"))
    monkeypatch.setattr(admin_scopes, "super_admin", check)
    report = world.get(SandboxInstanceProbe).probe(sandbox_id=SANDBOX)
    assert report.state == "ready"
    assert len(report.probe_id) == 32
    check.assert_not_called()
    assert execute.call_count == 1


@pytest.mark.parametrize(
    ("suffix", "tenant"), [("", 0), ("@0", 0), ("@1", 1), ("@2", 2)]
)
def test_sdk_routing_and_fixed_read_only_command(probe_client, suffix, tenant):
    client, execute = probe_client
    response = probe(client, sandbox=RAW_ID + suffix)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["sandbox_id"] == RAW_ID + suffix
    args = execute.call_args.kwargs
    assert args["sandbox_id"] == RAW_ID
    assert args["tenant_idx"] == tenant
    assert args["timeout_ms"] == 10_000
    assert args["cmd"] == (
        "curl --silent --show-error --noproxy '*' --max-time 5 "
        "--write-out '\\n%{http_code}' 'http://127.0.0.1:20003/api/engine/status'"
    )
    assert "--location" not in args["cmd"]


@pytest.mark.parametrize("transition", TRANSITIONS)
@pytest.mark.parametrize(
    ("engine", "label"),
    [("openclaw", "openclaw"), ("hermes", "hermes"), ("deepseek_harness", "deepseek")],
)
@pytest.mark.parametrize("running", [True, False, None, "true", 1])
def test_running_semantics_unchanged(probe_client, transition, engine, label, running):
    client, execute = probe_client
    execute.return_value = result(
        {"engine": engine, "process": {"running": running}, **transition}
    )
    report = probe(client).json()["engine"]
    expected = (
        "ready" if running is True else "not_ready" if running is False else "unknown"
    )
    assert report["state"] == expected
    assert report["engine"] == engine
    assert execute.call_count == 1


@pytest.mark.parametrize("transition", TRANSITIONS)
@pytest.mark.parametrize(
    "extra_fields",
    [{}, {"ready": True, "status": "ready"}, {"ready": False, "status": "starting"}],
)
@pytest.mark.parametrize("running", [True, False, None, "true", 1])
def test_aicoding_uses_running_without_requiring_readiness_fields(
    probe_client, transition, extra_fields, running
):
    client, execute = probe_client
    execute.return_value = result(
        {
            "engine": "aicoding",
            "process": {"running": running, "managed_process": False},
            **transition,
            **extra_fields,
        }
    )
    report = probe(client).json()["engine"]
    assert report["state"] == ("ready" if running is True else "unknown")
    assert report["engine"] == "aicoding"
    assert execute.call_count == 1


@pytest.mark.parametrize("process", [None, {}, [], "running"])
def test_aicoding_without_running_stays_unknown(probe_client, process):
    client, execute = probe_client
    execute.return_value = result({"engine": "aicoding", "process": process})
    report = probe(client).json()["engine"]
    assert report["state"] == "unknown"
    assert report["reason"] == "relay_readiness_unconfirmed"
    assert execute.call_count == 1


@pytest.mark.parametrize("running", [False, None, "true", 1])
def test_claude_short_circuits_on_unconfirmed_running(probe_client, running):
    client, execute = probe_client
    execute.return_value = result(
        {"engine": "claude_code", "process": {"running": running}}
    )
    report = probe(client).json()["engine"]
    assert report["reason"] == "claude_code_running_unconfirmed"
    assert execute.call_count == 1


@pytest.mark.parametrize(
    ("health", "state", "reason", "status"),
    [
        (result({"ok": True}), "ready", "claude_code_gateway_alive", None),
        (result({"ok": False}), "unknown", "invalid_gateway_health", None),
        (result({"ok": "true"}), "unknown", "invalid_gateway_health", None),
        (result({}, 404), "unknown", "http_error", 404),
        (CommandResult(exit_code=28), "unknown", "timeout", None),
        (RuntimeError("synthetic-secret"), "unknown", "sdk_execution_failed", None),
    ],
)
def test_claude_second_hop_same_sdk_instance(
    probe_client, health, state, reason, status, caplog
):
    caplog.set_level("INFO")
    client, execute = probe_client
    execute.side_effect = [
        result({"engine": "claude_code", "process": {"running": True}}),
        health,
    ]
    report = probe(client).json()["engine"]
    assert (report["state"], report["reason"], report["upstream_http_status"]) == (
        state,
        reason,
        status,
    )
    assert report["source"] == "claude_code_gateway"
    assert execute.call_count == 2
    for item in execute.call_args_list:
        assert item.kwargs["sandbox_id"] == RAW_ID
        assert item.kwargs["tenant_idx"] == 2
    assert "127.0.0.1:18900/health" in execute.call_args.kwargs["cmd"]
    validations = [
        r.getMessage()
        for r in caplog.records
        if "stage=target_validation outcome=passed" in r.getMessage()
    ]
    assert len(validations) == 2
    assert all(f"probe_id={report['probe_id']}" in line for line in validations)


@pytest.mark.parametrize(
    ("execution", "reason", "status"),
    [
        (CommandResult(exit_code=28), "timeout", None),
        (CommandResult(status="FAILED", error="synthetic-secret", exit_code=28), "timeout", None),
        (CommandResult(status="TIMEOUT", error="synthetic-secret"), "timeout", None),
        (CommandResult(status="TIMED_OUT"), "timeout", None),
        (TimeoutError("synthetic-secret"), "timeout", None),
        (CommandResult(exit_code=7), "request_failed", None),
        (CommandResult(exit_code=127), "request_failed", None),
        (CommandResult(error="synthetic-secret"), "sdk_execution_failed", None),
        (CommandResult(status="FAILED"), "sdk_execution_failed", None),
        (RuntimeError("synthetic-secret"), "sdk_execution_failed", None),
        (CommandResult(stdout=""), "invalid_response", None),
        (CommandResult(stdout="{}\n000"), "invalid_response", None),
        (CommandResult(stdout="{}\n200\n"), "invalid_response", None),
        (CommandResult(stdout="not-json\n200"), "invalid_response", 200),
        (result([]), "invalid_response", 200),
        (result({}, 302), "http_error", 302),
        (result({}, 500), "http_error", 500),
    ],
)
def test_execution_failures_never_become_not_ready(
    probe_client, execution, reason, status, caplog
):
    client, execute = probe_client
    if isinstance(execution, Exception):
        execute.side_effect = execution
    else:
        execute.return_value = execution
    response = probe(client)
    report = response.json()["engine"]
    assert (report["state"], report["reason"], report["upstream_http_status"]) == (
        "unknown",
        reason,
        status,
    )
    assert f"sandbox_probe.non_ready sandbox_id={SANDBOX}" in caplog.text
    assert "synthetic-secret" not in caplog.text + response.text
    assert execute.call_count == 1


def test_missing_runtime_is_unsupported(probe_client):
    client, execute = probe_client
    execute.side_effect = SandboxRuntimeUnavailableError("not available")
    assert probe(client).json()["engine"]["state"] == "unsupported"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"actor": "ordinary-user"}, 403),
        ({"env": "pre"}, 400),
        ({"sandbox": "ARCA-SANDBOX-x/../health"}, 422),
        ({"sandbox": "bot-id"}, 422),
    ],
)
def test_route_refusals_do_not_execute(probe_client, kwargs, code):
    client, execute = probe_client
    assert probe(client, **kwargs).status_code == code
    execute.assert_not_called()


def test_internal_invalid_id_does_not_execute(probe_client, world):
    _, execute = probe_client
    report = world.get(SandboxInstanceProbe).probe(sandbox_id="x; touch /tmp/unsafe")
    assert report.reason == "invalid_sandbox_id"
    execute.assert_not_called()


def test_trace_correlates_abnormal_log(probe_client, world, monkeypatch, caplog):
    client, execute = probe_client
    monkeypatch.setattr(
        world.get(TracerPlugin), "current_trace_id", lambda: "test-trace"
    )
    execute.return_value = result(
        {
            "engine": "openclaw",
            "process": {"running": False},
            "private": "synthetic-secret",
        }
    )
    report = probe(client).json()["engine"]
    assert report["trace_id"] == "test-trace"
    assert f"probe_id={report['probe_id']}" in caplog.text
    assert f"sandbox_id={SANDBOX}" in caplog.text
    assert "synthetic-secret" not in caplog.text


def test_trace_failure_does_not_block_probe(probe_client, world, monkeypatch, caplog):
    client, _ = probe_client
    monkeypatch.setattr(
        world.get(TracerPlugin),
        "current_trace_id",
        Mock(side_effect=RuntimeError("synthetic-secret")),
    )
    report = probe(client).json()["engine"]
    assert report["state"] == "ready"
    assert report["trace_id"] is None
    assert "sandbox_probe.trace_unavailable" in caplog.text
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize(
    ("execution", "stage", "reason"),
    [
        (RuntimeError("synthetic-secret"), "sdk_execute", "sdk_execution_failed"),
        (
            CommandResult(exit_code=7, stderr="synthetic-secret"),
            "command_exit",
            "request_failed",
        ),
        (
            CommandResult(stdout="synthetic-secret"),
            "http_status_parse",
            "invalid_response",
        ),
        (CommandResult(stdout="synthetic-secret\n500"), "http_status", "http_error"),
        (
            CommandResult(stdout="synthetic-secret\n200"),
            "json_decode",
            "invalid_response",
        ),
        (result([]), "json_object", "invalid_response"),
    ],
)
def test_validation_log_identifies_failure_stage(
    probe_client, execution, stage, reason, caplog
):
    client, execute = probe_client
    if isinstance(execution, Exception):
        execute.side_effect = execution
    else:
        execute.return_value = execution
    report = probe(client).json()["engine"]
    assert report["reason"] == reason
    lines = [
        r.getMessage()
        for r in caplog.records
        if "sandbox_probe.validation_failed" in r.getMessage()
    ]
    assert len(lines) == 1
    assert f"sandbox_id={SANDBOX}" in lines[0]
    assert f"probe_id={report['probe_id']}" in lines[0]
    if isinstance(execution, Exception):
        sdk_lines = [
            r.getMessage()
            for r in caplog.records
            if "sandbox_probe.sdk_execution_failed" in r.getMessage()
        ]
        assert len(sdk_lines) == 1
        assert f"probe_id={report['probe_id']}" in sdk_lines[0]
    assert f"stage={stage} outcome=failed reason={reason}" in lines[0]
    assert "synthetic-secret" not in caplog.text


def test_success_validation_logs_routing_and_execution(probe_client, caplog):
    caplog.set_level("INFO")
    client, _ = probe_client
    report = probe(client).json()["engine"]
    assert report["state"] == "ready"
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith(
            ("sandbox_probe.validation ", "sandbox_probe.execution_result ")
        )
    ]
    assert len(lines) == 3
    assert all(f"probe_id={report['probe_id']}" in line for line in lines)
    assert "tenant_idx=2" in caplog.text
    assert "stage=target_validation outcome=passed transport=sdk" in caplog.text
    assert (
        "exit_code=0 sdk_error_present=False stdout_present=True stderr_present=False"
        in caplog.text
    )
    assert (
        "stage=response_validation outcome=passed http_status=200 json_object=true"
        in caplog.text
    )
