"""The instance probe uses the real route and DI with a no-network HTTP seam."""

from typing import Annotated
from unittest.mock import Mock, call

import httpx
import pytest
from agentclaw.community.api.sandbox_instance_probe import SandboxInstanceProbe
from agentclaw.community.core.access import admin_scopes
from agentclaw.community.kernel.device_dto import ProxyRequest
from agentclaw.community.plugin_api.http_client import QUALIFIER_GENERAL, HttpClient
from agentclaw.community.plugin_api.sandbox_runtime import (
    SandboxRuntimeClient,
    SandboxRuntimeUnavailableError,
)
from agentclaw.community.plugin_api.tracer import TracerPlugin
from agentclaw.community.plugins.http_client import HttpxClient
from fastapi.testclient import TestClient

ROUTE = "/api/system/health/sandbox-instance"
SANDBOX = "ARCA-SANDBOX-11111111-2222-3333-4444-555555555555@2"
STATUS = "/api/engine/status"
RELAY_READY = {
    "engine": "aicoding",
    "relayNew": True,
    "process": {"running": True, "managed_process": False, "engine": "aicoding"},
    "ready": True,
    "status": "ready",
    "active_connections": 0,
}

TRANSITION_FIELDS = [
    pytest.param({}, id="omitted"),
    pytest.param({"transition": None}, id="null"),
    pytest.param(
        {"transition": {"operation": "restarting", "phase": "restarting_process"}},
        id="in-progress",
    ),
]


@pytest.fixture
def probe_client(app_with_testing_modules, world, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "prod")
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset({"ops"}))
    runtime = world.get(SandboxRuntimeClient)
    build = Mock(
        side_effect=lambda **kwargs: ProxyRequest(
            url=f"https://runtime.test/{kwargs['sandbox_id']}{kwargs['api_path']}",
            headers={"x-proxypass-token": "test-token"},
        )
    )
    monkeypatch.setattr(runtime, "build_proxy_request", build)
    http = world.get(Annotated[HttpClient, QUALIFIER_GENERAL])
    return TestClient(app_with_testing_modules), http, build


def _probe(client, *, actor="ops", sandbox=SANDBOX, env="prod"):
    return client.get(
        ROUTE, params={"sandbox_id": sandbox, "env": env}, cookies={"staff_id": actor}
    )


def test_backend_job_can_probe_without_a_user_or_request(
    probe_client, world, monkeypatch
):
    _, http, build = probe_client
    admin_check = Mock(
        side_effect=AssertionError("internal probe must not check a user role")
    )
    monkeypatch.setattr(admin_scopes, "super_admin", admin_check)
    http.set_response("get", httpx.Response(200, json=RELAY_READY))

    observation = world.get(SandboxInstanceProbe).probe(sandbox_id=SANDBOX)

    assert observation.state == "ready"
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)
    admin_check.assert_not_called()


@pytest.mark.parametrize("transition_fields", TRANSITION_FIELDS)
@pytest.mark.parametrize("include_relay_marker", [True, False], ids=["marker", "no-marker"])
def test_aicoding_uses_exact_routing_id_and_one_relay_status_request(
    probe_client, transition_fields, include_relay_marker
):
    client, http, build = probe_client
    payload = {**RELAY_READY, **transition_fields}
    if not include_relay_marker:
        del payload["relayNew"]
    http.set_response("get", httpx.Response(200, json=payload))
    response = _probe(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert response.headers["cache-control"] == "no-store"
    assert body["sandbox_id"] == SANDBOX
    assert body["env"] == "prod"
    assert len(body["engine"].pop("probe_id")) == 32
    assert body["engine"].pop("trace_id") is None
    assert body["engine"] == {
        "state": "ready",
        "reason": "relay_reports_ready",
        "engine": "aicoding",
        "source": "aicoding_relay",
        "upstream_http_status": None,
    }
    assert "test-token" not in response.text
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)
    [request] = http.calls_to("get")
    assert request.args == (f"https://runtime.test/{SANDBOX}{STATUS}",)
    assert request.kwargs["timeout"] == 5.0


@pytest.mark.parametrize(
    ("process_status", "expected", "reason"),
    [
        ({"process": {"running": True}}, "ready", "openclaw_probe_passed"),
        ({"process": {"running": False}}, "not_ready", "openclaw_probe_not_passed"),
        ({}, "unknown", "invalid_openclaw_process_status"),
        ({"process": {"running": "false"}}, "unknown", "invalid_openclaw_process_status"),
        ({"process": {"running": 0}}, "unknown", "invalid_openclaw_process_status"),
    ],
)
@pytest.mark.parametrize("transition_fields", TRANSITION_FIELDS)
def test_openclaw_uses_only_engine_status(
    probe_client, process_status, expected, reason, transition_fields
):
    client, http, build = probe_client
    payload = {"engine": "openclaw", **process_status, **transition_fields}
    http.set_response("get", httpx.Response(200, json=payload))

    response = _probe(client)

    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert report["state"] == expected
    assert report["reason"] == reason
    assert report["engine"] == "openclaw"
    assert report["source"] == "adapter_engine_status"
    assert report["upstream_http_status"] is None
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)
    assert len(http.calls_to("get")) == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ({"engine": "aicoding", "process": {"running": True}}, "unknown"),
        (
            {**RELAY_READY, "process": {"engine": "aicoding", "running": "true"}},
            "unknown",
        ),
        ({**RELAY_READY, "ready": False}, "unknown"),
        ({"engine": "another_engine", "transition": None}, "unsupported"),
        ({"status": "ready"}, "unknown"),
    ],
)
def test_inconclusive_runtime_does_not_fall_back_to_another_probe(
    probe_client, status, expected
):
    client, http, build = probe_client
    http.set_response("get", httpx.Response(200, json=status))
    response = _probe(client)
    assert response.status_code == 200, response.text
    assert response.json()["engine"]["state"] == expected
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)


@pytest.mark.parametrize(
    ("upstream", "reason", "http_status"),
    [
        (httpx.Response(401, text="private response"), "http_error", 401),
        (httpx.Response(404), "http_error", 404),
        (httpx.Response(200, text="invalid JSON"), "invalid_response", 200),
        (httpx.Response(200, json=[]), "invalid_response", 200),
    ],
)
def test_upstream_http_error_or_invalid_body_is_unknown(
    probe_client, upstream, reason, http_status, caplog
):
    client, http, _ = probe_client
    http.set_response("get", upstream)
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert (report["state"], report["reason"], report["upstream_http_status"]) == (
        "unknown",
        reason,
        http_status,
    )
    assert f"sandbox_probe.non_ready sandbox_id={SANDBOX}" in caplog.text
    assert f"reason={reason} http_status={http_status}" in caplog.text
    assert "private response" not in response.text + caplog.text


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("unreachable"), "request_failed"),
        (RuntimeError("closed pool"), "transport_unavailable"),
    ],
)
def test_transport_failure_stops_at_first_hop(probe_client, error, reason, caplog):
    client, http, build = probe_client

    def fail(*_args, **_kwargs):
        raise error

    http.set_override("get", fail)
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert (report["state"], report["reason"]) == ("unknown", reason)
    assert f"sandbox_probe.non_ready sandbox_id={SANDBOX}" in caplog.text
    assert f"reason={reason}" in caplog.text
    assert report["upstream_http_status"] is None
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)


def test_proxy_setup_failure_suppresses_sensitive_error(probe_client, caplog):
    client, http, build = probe_client
    build.side_effect = ValueError("synthetic-signing-secret")
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert (report["state"], report["reason"]) == ("unknown", "proxy_setup_failed")
    assert not http.calls_to("get")
    assert f"sandbox_probe.proxy_setup_failed sandbox_id={SANDBOX}" in caplog.text
    assert "exception_type=ValueError" in caplog.text
    assert "synthetic-signing-secret" not in caplog.text + response.text


def test_profile_without_arca_is_unsupported(probe_client):
    client, http, build = probe_client
    build.side_effect = SandboxRuntimeUnavailableError("not enabled")
    response = _probe(client)
    assert response.status_code == 200, response.text
    assert response.json()["engine"]["state"] == "unsupported"
    assert not http.calls_to("get")


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"actor": "ordinary-user"}, 403),
        ({"env": "pre"}, 400),
        ({"sandbox": "ARCA-SANDBOX-x/../health"}, 422),
        ({"sandbox": "bot-id"}, 422),
    ],
)
def test_refusals_never_request_a_runtime(probe_client, kwargs, code, caplog):
    client, http, build = probe_client
    response = _probe(client, **kwargs)
    assert response.status_code == code, response.text
    if code == 400:
        assert f"sandbox_probe.environment_mismatch sandbox_id={SANDBOX}" in caplog.text
    build.assert_not_called()
    assert not http.calls_to("get")


def test_httpx_probe_does_not_follow_upstream_redirect(
    probe_client, world, monkeypatch
):
    client, _, build = probe_client
    transport = HttpxClient(base_url="")
    world.injector.binder.bind(Annotated[HttpClient, QUALIFIER_GENERAL], to=transport)
    requests = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "runtime.test":
            return httpx.Response(
                302, headers={"Location": "https://other.test/health"}
            )
        return httpx.Response(200, json=RELAY_READY)

    # Exercise the real pooled client and its redirect defaults. Substitute
    # only the network transport, so no real destination can be contacted.
    init = httpx.Client.__init__

    def init_without_network(self, *args, **kwargs):
        init(self, *args, **kwargs, transport=httpx.MockTransport(upstream))

    monkeypatch.setattr(httpx.Client, "__init__", init_without_network)
    try:
        response = _probe(client)
    finally:
        transport.close()

    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert (report["state"], report["reason"], report["upstream_http_status"]) == (
        "unknown",
        "http_error",
        302,
    )
    [request] = requests
    assert str(request.url) == f"https://runtime.test/{SANDBOX}{STATUS}"
    assert request.headers["x-proxypass-token"] == "test-token"
    assert build.call_count == 1


@pytest.mark.parametrize(
    "status_fields",
    [
        {},
        {"process": None},
        {"process": {}},
        {"process": {"running": False}},
        {"process": {"running": "true"}},
        {"process": {"running": 1}},
    ],
)
def test_claude_code_skips_gateway_unless_status_reports_running(probe_client, status_fields):
    client, http, build = probe_client
    http.set_response(
        "get",
        httpx.Response(200, json={"engine": "claude_code", "transition": None, **status_fields}),
    )

    response = _probe(client)

    assert response.status_code == 200, response.text
    observation = response.json()["engine"]
    assert observation["state"] == "unknown"
    assert observation["reason"] == "claude_code_running_unconfirmed"
    assert observation["engine"] == "claude_code"
    assert observation["source"] == "adapter_engine_status"
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)
    assert len(http.calls_to("get")) == 1


@pytest.mark.parametrize(
    ("health", "expected"),
    [
        (
            httpx.Response(200, json={"ok": True}),
            ("ready", "claude_code_gateway_alive", None),
        ),
        (
            httpx.Response(200, json={"ok": "true"}),
            ("unknown", "invalid_gateway_health", None),
        ),
        (
            httpx.Response(200, json={"ok": False}),
            ("unknown", "invalid_gateway_health", None),
        ),
        (httpx.Response(404), ("unknown", "http_error", 404)),
        (httpx.ReadTimeout("slow"), ("unknown", "timeout", None)),
    ],
)
@pytest.mark.parametrize("transition_fields", TRANSITION_FIELDS)
def test_claude_code_probes_gateway_liveness_on_same_sandbox(
    probe_client, health, expected, transition_fields
):
    client, http, build = probe_client
    responses = iter(
        [
            httpx.Response(
                200,
                json={
                    "engine": "claude_code",
                    "active_connections": 0,
                    "process": {
                        "running": True,
                        "managed_process": False,
                        "engine": "claude_code",
                    },
                    **transition_fields,
                },
            ),
            health,
        ]
    )

    def upstream(*_args, **_kwargs):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    http.set_override("get", upstream)
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert report["engine"] == "claude_code"
    assert report["source"] == "claude_code_gateway"
    assert (
        report["state"],
        report["reason"],
        report["upstream_http_status"],
    ) == expected
    assert build.call_args_list == [
        call(sandbox_id=SANDBOX, api_path=STATUS, port=20003),
        call(sandbox_id=SANDBOX, api_path="/health", port=18900),
    ]


@pytest.mark.parametrize("transition_fields", TRANSITION_FIELDS)
@pytest.mark.parametrize(("engine", "label"), [("hermes", "hermes"), ("deepseek_harness", "deepseek")])
@pytest.mark.parametrize(
    ("process", "state", "reason"),
    [
        ({"running": True, "managed_process": False}, "ready", "{label}_reports_running"),
        ({"running": False}, "not_ready", "{label}_reports_not_running"),
        ({}, "unknown", "invalid_{label}_process_status"),
        ({"running": "false"}, "unknown", "invalid_{label}_process_status"),
    ],
)
def test_weak_running_report_uses_only_status(
    probe_client, engine, label, process, state, reason, transition_fields
):
    client, http, build = probe_client
    http.set_response(
        "get",
        httpx.Response(200, json={"engine": engine, "process": process, **transition_fields}),
    )
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert (report["state"], report["reason"]) == (state, reason.format(label=label))
    assert report["engine"] == engine
    assert report["source"] == "adapter_engine_status"
    build.assert_called_once_with(sandbox_id=SANDBOX, api_path=STATUS, port=20003)
    assert len(http.calls_to("get")) == 1


def test_probe_trace_id_matches_abnormal_log(probe_client, world, monkeypatch, caplog):
    client, http, _ = probe_client
    tracer = world.get(TracerPlugin)
    monkeypatch.setattr(tracer, "current_trace_id", lambda: "test-backend-trace")
    http.set_response(
        "get",
        httpx.Response(
            200,
            json={
                "engine": "openclaw",
                "transition": None,
                "process": {"running": False},
                "private": "synthetic-secret-body",
            },
        ),
    )
    response = _probe(client)
    assert response.status_code == 200, response.text
    report = response.json()["engine"]
    assert report["trace_id"] == "test-backend-trace"
    assert report["state"] == "not_ready"
    logs = [
        record.getMessage()
        for record in caplog.records
        if "sandbox_probe.non_ready" in record.getMessage()
    ]
    assert len(logs) == 1
    assert f"probe_id={report['probe_id']}" in logs[0]
    assert f"sandbox_id={SANDBOX}" in logs[0]
    assert "trace_id=test-backend-trace" in logs[0]
    assert "reason=openclaw_probe_not_passed" in logs[0]
    assert "synthetic-secret-body" not in logs[0]
    assert "test-token" not in logs[0]


def test_trace_failure_is_logged_with_sandbox_id(probe_client, world, monkeypatch, caplog):
    client, http, _ = probe_client
    http.set_response("get", httpx.Response(200, json=RELAY_READY))

    def bad_trace():
        raise RuntimeError("synthetic-trace-secret")

    monkeypatch.setattr(world.get(TracerPlugin), "current_trace_id", bad_trace)
    report = _probe(client).json()["engine"]
    assert report["state"] == "ready"
    assert report["trace_id"] is None
    assert f"sandbox_probe.trace_unavailable sandbox_id={SANDBOX}" in caplog.text
    assert f"probe_id={report['probe_id']} exception_type=RuntimeError" in caplog.text
    assert "synthetic-trace-secret" not in caplog.text


def test_unexpected_probe_error_logs_sandbox_id_and_propagates(probe_client, world, caplog):
    _, http, _ = probe_client

    def fail(*_args, **_kwargs):
        raise ValueError("synthetic-transport-secret")

    http.set_override("get", fail)
    with pytest.raises(ValueError):
        world.get(SandboxInstanceProbe).probe(sandbox_id=SANDBOX)

    assert f"sandbox_probe.unexpected_error sandbox_id={SANDBOX}" in caplog.text
    assert "exception_type=ValueError" in caplog.text
    assert "synthetic-transport-secret" not in caplog.text
