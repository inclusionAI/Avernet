"""Per-request proxy for unmatched paths on InMemoryDeviceAdapterTransport.

The transport mocks a well-known set of engine-adapter paths in memory
(health, capabilities, skills, layout probe, and ``/api/cron*``) and
proxies everything else to the adapter URL resolved per-request from
``conn_info`` — per-device, matching the production transport contract.
A ``default_adapter_url`` on the constructor serves as a safety net when
``conn_info`` carries no address. Without either, the original
``"unhandled path"`` sentinel applies (test deployments).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest
from pytest import MonkeyPatch

from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)
from agentclaw.community.plugins.local.device_adapter_transport import (
    InMemoryDeviceAdapterTransport,
)

# ── Routing layer: cron guard + adapter URL resolution (invoke path) ──


@pytest.mark.asyncio
async def test_mocked_path_with_url_still_uses_memory():
    """A path the transport handles in memory (health) must never proxy,
    even when adapter resolution is possible."""
    conn_info = {"url": "http://127.0.0.1:1"}  # unroutable on purpose
    transport = InMemoryDeviceAdapterTransport()
    result = await transport.invoke(conn_info, "GET", "/health")
    assert result["status"] == "ok"


@pytest.mark.asyncio
async def test_non_cron_without_url_returns_unhandled():
    """A path outside /api/cron with no conn_info address and no default
    → the 404 sentinel, identical to the original."""
    transport = InMemoryDeviceAdapterTransport()
    result = await transport.invoke({}, "GET", "/api/sessions/cron_001/messages")
    assert result["success"] is False
    assert "unhandled path" in result["message"]
    assert result["error_code"] == 404


@pytest.mark.asyncio
async def test_cron_guard_lets_cron_paths_into_memory_store():
    """/api/cron GET with conn_info url → the in-memory cron store serves it
    (the guard lets only cron paths through to the store, NOT to the proxy)."""
    conn_info = {"url": "http://127.0.0.1:20011"}
    transport = InMemoryDeviceAdapterTransport()
    result = await transport.invoke(conn_info, "GET", "/api/cron")
    assert result["data"] == []


@pytest.mark.asyncio
async def test_cron_guard_blocks_sessions_runs_from_fake_data():
    """/api/sessions/{sid}/runs without a URL: must return the 404 sentinel,
    NOT fabricated run_001 history (the cron shape parser must not eat it)."""
    transport = InMemoryDeviceAdapterTransport()
    result = await transport.invoke({}, "GET", "/api/sessions/cron_001/runs")
    assert result["success"] is False
    assert result["error_code"] == 404
    assert "unhandled path" in result["message"]


@pytest.mark.asyncio
async def test_cron_guard_blocks_models_from_leaking_cron_list():
    """/api/models without a URL: must return the 404 sentinel, not a
    fabricated cron list that leaks in-memory store contents."""
    transport = InMemoryDeviceAdapterTransport()
    # Seed the cron store to prove the guard works
    await transport.invoke({"url": "http://127.0.0.1:20011"}, "POST",
                           "/api/cron", body={"name": "test"})
    result = await transport.invoke({"uuid": "AU2"}, "GET", "/api/models")
    assert result["success"] is False
    assert result["error_code"] == 404
    assert "unhandled path" in result["message"]


@pytest.mark.asyncio
async def test_opted_in_cron_and_skill_paths_proxy_to_runtime(monkeypatch):
    """Singlebox routes real runtime state instead of fabricating it."""
    captured = []

    async def mock_proxy(adapter_url, conn_info, method, path, body, params, timeout):
        captured.append((adapter_url, method, path, body))
        return {"success": True, "data": path, "message": None}

    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20010",
        proxy_cron=True,
        proxy_skills=True,
    )
    monkeypatch.setattr(transport, "_proxy", mock_proxy)

    await transport.invoke(
        {}, "POST", "/api/cron", body={"name": "bbs-browse-loop"}
    )
    await transport.invoke(
        {}, "POST", "/api/skills/mappings/apply", body={"mappings": []}
    )
    await transport.invoke({}, "POST", "/api/skills/layout/probe", body={})

    assert captured == [
        ("http://127.0.0.1:20010", "POST", "/api/cron", {"name": "bbs-browse-loop"}),
        ("http://127.0.0.1:20010", "POST", "/api/skills/mappings/apply", {"mappings": []}),
        ("http://127.0.0.1:20010", "POST", "/api/skills/layout/probe", {}),
    ]


@pytest.mark.asyncio
async def test_singlebox_transport_provider_enables_runtime_proxy(monkeypatch):
    """The composition root must select real cron and Skill projection paths."""
    from agentclaw.community.di.modules.infrastructure.singlebox.devices import (
        SingleboxDevicesModule,
    )

    monkeypatch.setenv("SINGLEBOX_ENGINE_ADAPTER_URL", "")
    transport = SingleboxDevicesModule().device_adapter_transport()
    assert isinstance(transport, InMemoryDeviceAdapterTransport)

    captured = []

    async def mock_proxy(adapter_url, conn_info, method, path, body, params, timeout):
        captured.append(path)
        return {"success": True, "data": path, "message": None}

    monkeypatch.setattr(transport, "_proxy", mock_proxy)
    await transport.invoke({"target": "127.0.0.1:20010"}, "GET", "/api/cron")
    await transport.invoke(
        {"target": "127.0.0.1:20010"}, "POST", "/api/skills/mappings/apply", body={}
    )
    assert captured == ["/api/cron", "/api/skills/mappings/apply"]


@pytest.mark.asyncio
async def test_binding_routed_cron_delegates_to_binding_transport_when_url_absent():
    """Opted-in cron paths routed by bind_id without url/target must delegate
    to the binding transport instead of falling through to empty memory."""
    delegated: list[tuple[dict, str, str, dict | None, dict | None, float | None]] = []

    class FakeBindingTransport:
        async def invoke(
            self, conn_info, method, path, body=None, params=None, *, timeout=None
        ):
            delegated.append((conn_info, method, path, body, params, timeout))
            return {"success": True, "data": [{"id": "job-1"}]}

    transport = InMemoryDeviceAdapterTransport(
        proxy_cron=True,
        binding_transport=FakeBindingTransport(),  # type: ignore[arg-type]
    )
    conn_info = {"bind_id": 42, "type": "baas", "engine_port": 20003}
    result = await transport.invoke(
        conn_info, "GET", "/api/cron", params={"x": "1"}, timeout=10.0
    )
    assert result == {"success": True, "data": [{"id": "job-1"}]}
    assert delegated == [(conn_info, "GET", "/api/cron", None, {"x": "1"}, 10.0)]


@pytest.mark.asyncio
async def test_binding_transport_not_used_for_bool_or_invalid_binding_id_or_disabled_proxy():
    """Invalid/bool bind_id or proxy_cron=False must stay in memory."""
    called = False

    class FakeBindingTransport:
        async def invoke(self, *args, **kwargs):
            nonlocal called
            called = True
            return {"success": True, "data": [{"id": "should-not-hit"}]}

    fake = FakeBindingTransport()
    # Invalid / boolean / missing binding ids stay in memory even with proxy_cron=True.
    t_enabled = InMemoryDeviceAdapterTransport(proxy_cron=True, binding_transport=fake)  # type: ignore[arg-type]
    for bad_conn in ({"bind_id": True}, {"bind_id": "not-an-int"}, {"bind_id": 0}, {}):
        res = await t_enabled.invoke(bad_conn, "GET", "/api/cron")
        assert res["data"] == []
    # proxy_cron=False stays in memory even with valid bind_id.
    t_disabled = InMemoryDeviceAdapterTransport(proxy_cron=False, binding_transport=fake)  # type: ignore[arg-type]
    res2 = await t_disabled.invoke({"bind_id": 7}, "GET", "/api/cron")
    assert res2["data"] == []
    assert called is False


@pytest.mark.asyncio
async def test_singlebox_transport_provider_wires_baas_binding_transport(monkeypatch):
    """When DI supplies BaasService, SingleboxDevicesModule wires
    CommunityDeviceAdapterTransport so bind_id-routed cron calls hit invoke_http."""
    from types import SimpleNamespace
    from agentclaw.community.di.modules.infrastructure.singlebox.devices import (
        SingleboxDevicesModule,
    )

    monkeypatch.setenv("SINGLEBOX_ENGINE_ADAPTER_URL", "")
    captured_kwargs: list[dict] = []

    class FakeBaasService:
        def invoke_http(self, **kwargs):
            captured_kwargs.append(kwargs)
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"success": True, "data": [{"name": "singlebox-cron"}]},
            )

    transport = SingleboxDevicesModule().device_adapter_transport(
        baas_service=FakeBaasService(),  # type: ignore[arg-type]
    )
    result = await transport.invoke(
        {"bind_id": 99, "engine_port": 20003, "device_affinity": "u1"},
        "GET",
        "/api/cron",
        timeout=10.0,
    )
    assert result == {"success": True, "data": [{"name": "singlebox-cron"}]}
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["bind_id"] == 99
    assert captured_kwargs[0]["path"] == "/api/cron"
    assert captured_kwargs[0]["method"] == "GET"


@pytest.mark.asyncio
async def test_opted_in_multipart_skill_package_forwards_to_adapter(
    monkeypatch: MonkeyPatch,
):
    """A real package upload must reach the engine, not a simulator digest."""
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert str(request.url) == "http://127.0.0.1:20010/api/skills/local/apply"
        assert request.headers["x-runtime-token"] == "token"
        assert b"bbs-browse.zip" in request.content
        assert b"skill_name" in request.content
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "skill_name": "bbs-browse",
                    "action": "created",
                    "content_digest": "sha256:test",
                    "target_path": "/runtime/skills-local/bbs-browse",
                },
            },
        )

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        proxy_skills=True,
        default_adapter_url="http://127.0.0.1:20010",
    )
    result = await transport.invoke_multipart(
        {"headers": {"x-runtime-token": "token"}},
        "/api/skills/local/apply",
        files={"file": ("bbs-browse.zip", b"package", "application/zip")},
        data={"skill_name": "bbs-browse", "layout": "POOL"},
    )
    assert result["data"]["skill_name"] == "bbs-browse"
    assert len(captured) == 1


# ── URL resolution from conn_info (per-request, per-device) ──


def test_resolve_loopback_target_wins_over_baas_invoke_http_url():
    """Singlebox: BaaS invoke-http is a stub (no proxy infra); the URL
    in conn_info points at it → PLATFORM_ERROR. A loopback target (the
    per-device adapter on its own port) must win for local deployments."""
    transport = InMemoryDeviceAdapterTransport()
    resolved = transport._resolve_adapter_url({
        "url": "http://127.0.0.1:8890/api/v1/bots/team_claw/BOT-x/invoke-http/20003",
        "target": "127.0.0.1:20015",
    })
    assert resolved == "http://127.0.0.1:20015"


def test_resolve_bracketed_ipv6_loopback_target_wins_over_baas_url():
    """A bracketed IPv6 loopback target classifies the same as 127.0.0.1
    (shared is_loopback_target) and wins over the BaaS facade URL."""
    transport = InMemoryDeviceAdapterTransport()
    resolved = transport._resolve_adapter_url({
        "url": "http://127.0.0.1:8890/api/v1/bots/team_claw/BOT-x/invoke-http/20003",
        "target": "[::1]:20015",
    })
    assert resolved == "http://[::1]:20015"


def test_resolve_remote_url_wins_over_non_loopback_target():
    """Production: a non-loopback target means the platform proxy infra
    exists; the BaaS invoke-http URL is the correct route."""
    transport = InMemoryDeviceAdapterTransport()
    resolved = transport._resolve_adapter_url({
        "url": "http://baas.example.com/api/v1/bots/team_claw/BOT-x/invoke-http/20003",
        "target": "10.42.0.1:20003",
    })
    assert resolved == "http://baas.example.com/api/v1/bots/team_claw/BOT-x/invoke-http/20003"


def test_resolve_adapter_url_prefers_url_without_target():
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://default.example.com"
    )
    resolved = transport._resolve_adapter_url({"url": "http://per-device.example.com"})
    assert resolved == "http://per-device.example.com"


def test_resolve_adapter_url_formats_target_as_http():
    transport = InMemoryDeviceAdapterTransport()
    resolved = transport._resolve_adapter_url({"target": "127.0.0.1:20012"})
    assert resolved == "http://127.0.0.1:20012"


def test_resolve_adapter_url_rejects_non_http_scheme():
    """Only full ``http(s)`` origins qualify; a value that merely starts
    with "http" (e.g. ``httpx://``) or a websocket URL falls through to
    the next resolution step instead of producing an unproxyable URL."""
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://fallback.example.com"
    )
    assert (
        transport._resolve_adapter_url({"url": "httpx://not-a-site"})
        == "http://fallback.example.com"
    )
    via_target = transport._resolve_adapter_url(
        {"url": "ws://127.0.0.1:20003", "target": "127.0.0.1:20012"}
    )
    assert via_target == "http://127.0.0.1:20012"


def test_resolve_adapter_url_falls_back_to_default():
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://fallback.example.com"
    )
    assert transport._resolve_adapter_url({}) == "http://fallback.example.com"


def test_resolve_adapter_url_none_when_no_resolution():
    transport = InMemoryDeviceAdapterTransport()
    assert transport._resolve_adapter_url({}) is None


# ── invoke() proxies non-cron paths with a resolvable URL ──


@pytest.mark.asyncio
async def test_invoke_proxies_and_returns_engine_json(monkeypatch: MonkeyPatch):
    """invoke() proxies a non-cron path with a resolvable URL and
    returns the engine adapter's response verbatim."""
    engine_response = {"success": True, "data": [], "message": None}

    async def mock_proxy(adapter_url, conn_info, method, path, body, params, timeout):
        assert path == "/api/sessions/cron_001/messages"
        return engine_response

    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    monkeypatch.setattr(transport, "_proxy", mock_proxy)
    result = await transport.invoke({}, "GET", "/api/sessions/cron_001/messages")
    assert result == engine_response


# ── _proxy() protocol error channel (raise, not return dict) ──


def _patch_httpx_async_client(monkeypatch: MonkeyPatch, handler) -> None:
    """Patch httpx.AsyncClient so any constructor within _proxy() gets a
    MockTransport wired to *handler*. Captures the pre-patch class to
    avoid self-referencing recursion."""
    original = httpx.AsyncClient

    def _client(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(handler))
        return original(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _client)


@pytest.mark.asyncio
async def test_proxy_404_raises_endpoint_not_found(monkeypatch: MonkeyPatch):
    """A 404 from the adapter raises DeviceAdapterEndpointNotFoundError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Not Found"})

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(DeviceAdapterEndpointNotFoundError):
        await transport._proxy(
            "http://127.0.0.1:20003", {}, "GET", "/api/sessions/unknown",
            None, None, None,
        )


@pytest.mark.asyncio
async def test_proxy_http_error_raises_status_error(monkeypatch: MonkeyPatch):
    """A 422 from the adapter raises DeviceAdapterHTTPStatusError with the
    exact status_code preserved."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "bad session id"})

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(DeviceAdapterHTTPStatusError) as exc_info:
        await transport._proxy(
            "http://127.0.0.1:20003", {}, "GET", "/api/sessions/cron_xxx",
            None, None, None,
        )
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_proxy_timeout_raises_timeout_error(monkeypatch: MonkeyPatch):
    """A read timeout raises DeviceAdapterTimeoutError (the relay maps it
    to a 504-type timeout, not a generic 502)."""

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated connection stall")

    _patch_httpx_async_client(monkeypatch, raise_timeout)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(DeviceAdapterTimeoutError):
        await transport._proxy(
            "http://127.0.0.1:20003", {}, "GET",
            "/api/sessions/cron_001/messages", None, None, None,
        )


@pytest.mark.asyncio
async def test_proxy_504_raises_timeout_error(monkeypatch: MonkeyPatch):
    """An HTTP 504 from the adapter raises DeviceAdapterTimeoutError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(504, json={"detail": "gateway timeout"})

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(DeviceAdapterTimeoutError, match="HTTP 504") as exc_info:
        await transport._proxy(
            "http://127.0.0.1:20003", {}, "GET",
            "/api/cron/t1/runs", None, None, None,
        )
    assert isinstance(exc_info.value, TimeoutError)


@pytest.mark.asyncio
async def test_proxy_multipart_504_raises_timeout_error(monkeypatch: MonkeyPatch):
    """An HTTP 504 on multipart proxy also raises DeviceAdapterTimeoutError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(504, json={"detail": "gateway timeout"})

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(DeviceAdapterTimeoutError, match="HTTP 504") as exc_info:
        await transport._proxy_multipart(
            "http://127.0.0.1:20003",
            {},
            "/api/skills/local/apply",
            files={"file": ("pkg.zip", b"zip", "application/zip")},
            data={"skill_name": "demo"},
        )
    assert isinstance(exc_info.value, TimeoutError)


@pytest.mark.asyncio
async def test_proxy_204_returns_wrapped_envelope(monkeypatch: MonkeyPatch):
    """A 204 (no content) returns a wrapped envelope dict — the JSON
    decode cannot crash on an empty body."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    result = await transport._proxy(
        "http://127.0.0.1:20003", {}, "GET", "/api/sessions",
        None, None, None,
    )
    assert result["success"] is True
    assert result["data"] is None


@pytest.mark.asyncio
async def test_proxy_200_json_returns_verbatim(monkeypatch: MonkeyPatch):
    """A 200 with a JSON payload returns the adapter response as-is."""
    engine_response = {"success": True, "data": [], "message": None}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=engine_response)

    _patch_httpx_async_client(monkeypatch, handler)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    result = await transport._proxy(
        "http://127.0.0.1:20003", {}, "GET",
        "/api/sessions/cron_001/messages", None, None, None,
    )
    assert result == engine_response


# ── Connection failures and per-device routing (invoke level) ──


@pytest.mark.asyncio
async def test_invoke_connect_refusal_raises_value_error(
    monkeypatch: MonkeyPatch,
):
    """A connection refusal surfaces as ValueError out of invoke() — the
    community-transport contract the relay maps uniformly — proving the
    guard propagates _proxy exceptions end to end."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _patch_httpx_async_client(monkeypatch, refuse)
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://127.0.0.1:20003"
    )
    with pytest.raises(ValueError) as exc_info:
        await transport.invoke({}, "GET", "/api/sessions/cron_001/messages")
    assert "unreachable" in str(exc_info.value)


@pytest.mark.asyncio
async def test_invoke_routes_each_device_to_its_own_adapter(
    monkeypatch: MonkeyPatch,
):
    """Per-device routing proof, end to end: two devices with different
    addresses land on two different adapter origins, with the request
    path, query and per-device headers passed through verbatim
    (a single global fallback URL would fail this test)."""
    captured = []

    def capture(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"success": True, "data": [], "message": None})

    _patch_httpx_async_client(monkeypatch, capture)
    transport = InMemoryDeviceAdapterTransport()
    await transport.invoke(
        {"url": "http://127.0.0.1:9901/", "headers": {"x-proxypass-token": "tokenA"}},
        "GET",
        "/api/sessions/dev-1/messages",
        params={"limit": 2},
    )
    await transport.invoke(
        {"target": "127.0.0.1:9902"},
        "GET",
        "/api/sessions/dev-2/messages",
    )

    assert len(captured) == 2
    assert (
        str(captured[0].url)
        == "http://127.0.0.1:9901/api/sessions/dev-1/messages?limit=2"
    )
    assert captured[0].headers["x-proxypass-token"] == "tokenA"
    assert str(captured[1].url) == "http://127.0.0.1:9902/api/sessions/dev-2/messages"
    assert "x-proxypass-token" not in captured[1].headers


@pytest.mark.asyncio
async def test_cron_binding_precedes_global_url_and_never_retries_on_another_device(monkeypatch):
    binding = AsyncMock()
    binding.invoke.side_effect = [
        {"data": [{"id": "job-1"}]},
        {"data": [{"id": "job-2"}]},
        DeviceAdapterTimeoutError("unavailable"),
    ]
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://default", proxy_cron=True, binding_transport=binding,
    )
    proxy = AsyncMock(return_value={"data": [{"id": "wrong-device"}]})
    monkeypatch.setattr(transport, "_proxy", proxy)

    for i, key in enumerate(("bind_id", "binding_id"), 1):
        info = {key: i if i == 1 else str(i)}
        result = await transport.invoke(info, "GET", "/api/cron")
        assert result["data"] == [{"id": f"job-{i}"}]
        assert binding.invoke.await_args.args[0] == info
    with pytest.raises(DeviceAdapterTimeoutError):
        await transport.invoke({"binding_id": 1}, "GET", "/api/cron/job-1")
    proxy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("conn_info", "path", "expected"), [
    ({"bind_id": 1, "target": "127.0.0.1:20010", "url": "http://proxy"}, "/api/cron", "http://127.0.0.1:20010"),
    ({"binding_id": 1, "url": "http://device"}, "/api/cron", "http://device"),
    ({}, "/api/cron", "http://default"),
    ({"bind_id": 1.5}, "/api/cron", "http://default"),
    ({"binding_id": True}, "/api/cron", "http://default"),
    ({"bind_id": "bad"}, "/api/cron", "http://default"),
    ({"bind_id": 1}, "/api/skills/layout/probe", "http://default"),
])
async def test_cron_explicit_url_and_non_binding_routes(monkeypatch, conn_info, path, expected):
    binding = AsyncMock()
    transport = InMemoryDeviceAdapterTransport(
        default_adapter_url="http://default", proxy_cron=True, proxy_skills=True,
        binding_transport=binding,
    )
    proxy = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(transport, "_proxy", proxy)
    await transport.invoke(conn_info, "GET", path)
    assert proxy.await_args.args[0] == expected
    binding.invoke.assert_not_awaited()
