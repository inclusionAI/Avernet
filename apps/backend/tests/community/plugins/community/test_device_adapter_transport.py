"""BaaS-backed community engine adapter transport tests."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    HttpConnectionInfo,
)
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterNotReadyError,
    DeviceAdapterTimeoutError,
)
from agentclaw.community.plugins.community.device_adapter_transport import (
    CommunityDeviceAdapterTransport,
)


def _response(status: int, payload: object) -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request("POST", "https://proxy.example/api/sessions"),
    )


def _transport(response: httpx.Response | None = None):
    baas = MagicMock()
    if response is not None:
        baas.invoke_http.return_value = response
    return CommunityDeviceAdapterTransport(baas), baas


def test_invoke_routes_through_baas_with_binding_context():
    transport, baas = _transport(
        _response(200, {"success": True, "data": {"id": "s-1"}})
    )

    result = asyncio.run(
        transport.invoke(
            conn_info={
                "binding_id": 17,
                "engine_port": 20003,
                "tenant": "tenant-a",
                "device_affinity": "user-1",
                "device_uuid": "device-1",
            },
            method="POST",
            path="/api/sessions",
            body={"title": "test"},
            params={"stage": "draft"},
            timeout=10.0,
        )
    )

    assert result == {"success": True, "data": {"id": "s-1"}}
    baas.invoke_http.assert_called_once_with(
        bind_id=17,
        port=20003,
        path="/api/sessions",
        method="POST",
        json={"title": "test"},
        params={"stage": "draft"},
        tenant="tenant-a",
        device_affinity="user-1",
        device_uuid="device-1",
        auth_header="x-proxypass-token",
        timeout=10.0,
    )


def test_invoke_accepts_legacy_bind_id_alias():
    transport, baas = _transport(_response(200, {"success": True}))

    asyncio.run(
        transport.invoke(
            conn_info={"bind_id": 23}, method="GET", path="/api/engine/status"
        )
    )

    assert baas.invoke_http.call_args.kwargs["bind_id"] == 23


def test_invoke_multipart_forwards_replayable_package_and_provider_header():
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/api/skills/local/apply",
        token="token-1",
        target="ARCA_device@0:20003",
    )
    response = _response(200, {"success": True, "data": {"action": "created"}})
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.post.return_value = response

    with patch(
        "agentclaw.community.plugins.community.device_adapter_transport.httpx.Client",
        return_value=client,
    ):
        result = asyncio.run(
            transport.invoke_multipart(
                {"binding_id": 17, "engine_port": 20003},
                "/api/skills/local/apply",
                files={"file": ("weather.zip", b"zip", "application/zip")},
                data={"skill_name": "weather", "layout": "LEGACY"},
                headers={"x-target-bot-id": "bot-1"},
            )
        )

    assert result["success"] is True
    assert client.post.call_args.kwargs["files"]["file"][1] == b"zip"
    assert client.post.call_args.kwargs["data"] == {
        "skill_name": "weather",
        "layout": "LEGACY",
    }
    assert client.post.call_args.kwargs["headers"] == {
        "x-target-bot-id": "bot-1",
        "x-proxypass-token": "token-1",
    }


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, DeviceAdapterHTTPStatusError),
        (404, DeviceAdapterEndpointNotFoundError),
        (500, DeviceAdapterHTTPStatusError),
        (502, DeviceAdapterHTTPStatusError),
        (503, DeviceAdapterHTTPStatusError),
        (504, DeviceAdapterTimeoutError),
    ],
)
def test_invoke_maps_http_statuses(status, expected):
    transport, _ = _transport(_response(status, {"detail": "failed"}))

    with pytest.raises(expected) as caught:
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/test"
            )
        )

    if status == 504:
        assert isinstance(caught.value, TimeoutError)
        assert "HTTP 504" in str(caught.value)
    elif expected is DeviceAdapterHTTPStatusError:
        assert caught.value.status_code == status


@pytest.mark.parametrize(
    ("payload", "standard_route_missing"),
    [
        ({"detail": "Not Found"}, True),
        ({"detail": "skill source not found"}, False),
    ],
)
def test_404_retains_structured_route_missing_evidence(payload, standard_route_missing):
    transport, _ = _transport(_response(404, payload))

    with pytest.raises(DeviceAdapterEndpointNotFoundError) as caught:
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/test"
            )
        )

    assert caught.value.standard_route_missing is standard_route_missing


# 下游 engine adapter 在 Arca 沙箱已回收/不存在时以 HTTP 500 + 结构化信封回包：
# {"success":false,"message":"报错类型: 沙箱信息前置校验失败, 原始信息:
# sandbox info not exist","code":"11-50003",...}。按 core/devices/services/README.md
# 的边界契约，transport 边界把它翻译为 provider-neutral 的 DeviceOfflineError，
# 让聚合层与其它 caller 统一走 device_unavailable 降级，避免在 cron core 硬编码
# provider 专属 code 并消除 5xx ERROR 噪音。
_SANDBOX_NOT_EXIST_BODY = {
    "success": False,
    "message": "报错类型: 沙箱信息前置校验失败, 原始信息: sandbox info not exist",
    "code": "11-50003",
    "data": None,
}


def test_invoke_maps_sandbox_unavailable_500_to_device_offline():
    transport, _ = _transport(_response(500, dict(_SANDBOX_NOT_EXIST_BODY)))

    with pytest.raises(DeviceOfflineError) as caught:
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/cron"
            )
        )

    # 翻译为 provider-neutral DeviceOfflineError，且保留原文供诊断。
    assert "sandbox info not exist" in str(caught.value)


def test_is_runtime_sandbox_unavailable_response_envelope():
    """只有 success False + 精确 code 11-50003 + message 含 sandbox info not exist
    才认定沙箱已回收/不存在；任意一项缺失或非结构化信封均 fail-closed。"""
    from agentclaw.community.plugins.community.device_adapter_transport import (
        is_runtime_sandbox_unavailable_response,
    )

    import json

    full = json.dumps(dict(_SANDBOX_NOT_EXIST_BODY))
    assert is_runtime_sandbox_unavailable_response(full) is True
    # message 大小写变体仍按归一后匹配，避免上游措辞漂移静默失效。
    assert (
        is_runtime_sandbox_unavailable_response(
            json.dumps(
                {
                    "success": False,
                    "message": "原始信息: Sandbox Info Not Exist",
                    "code": "11-50003",
                }
            )
        )
        is True
    )
    # fail-closed：任意一项缺失或非结构化信封均不认定，避免裸子串误判无关 500。
    assert is_runtime_sandbox_unavailable_response(
        json.dumps({"success": False, "message": "sandbox info not exist"})
    ) is False  # 缺 code
    assert is_runtime_sandbox_unavailable_response(
        json.dumps({"success": False, "code": "11-50003"})
    ) is False  # 缺 message
    assert is_runtime_sandbox_unavailable_response(
        json.dumps(
            {"success": True, "message": "sandbox info not exist", "code": "11-50003"}
        )
    ) is False  # success 非 False
    assert (
        is_runtime_sandbox_unavailable_response(
            '{"detail":"upstream 11-50003 sandbox info not exist failure"}'
        )
        is False
    )  # 非结构化信封
    assert is_runtime_sandbox_unavailable_response("not-json-body") is False


def test_invoke_keeps_device_adapter_error_for_other_500_bodies():
    """无结构化沙箱信封的 500 仍按 DeviceAdapterHTTPStatusError 上抛，保留 ERROR 可见性。"""
    transport, _ = _transport(_response(500, {"detail": "internal error"}))

    with pytest.raises(DeviceAdapterHTTPStatusError) as caught:
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/cron"
            )
        )

    assert caught.value.status_code == 500


def test_invoke_maps_explicit_timeout():
    transport, baas = _transport()
    baas.invoke_http.side_effect = httpx.ReadTimeout(
        "slow", request=httpx.Request("GET", "https://proxy.example/api/test")
    )

    with pytest.raises(DeviceAdapterTimeoutError):
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1},
                method="GET",
                path="/api/test",
                timeout=1.0,
            )
        )


def test_invoke_maps_default_timeout():
    """httpx.TimeoutException must raise DeviceAdapterTimeoutError even when no explicit timeout is passed."""
    transport, baas = _transport()
    baas.invoke_http.side_effect = httpx.ReadTimeout(
        "slow", request=httpx.Request("GET", "https://proxy.example/api/test")
    )

    with pytest.raises(DeviceAdapterTimeoutError):
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1},
                method="GET",
                path="/api/test",
            )
        )


def test_invoke_maps_baas_resolution_error():
    transport, baas = _transport()
    raw_detail = "dummy-raw-baas-detail"
    baas.invoke_http.side_effect = BaasServiceError(raw_detail)

    with pytest.raises(ValueError, match="resolve adapter connection") as caught:
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/test"
            )
        )
    assert type(caught.value) is ValueError
    assert raw_detail not in str(caught.value)
    assert "exc_type=BaasServiceError" in str(caught.value)


def _transient_read_timeout() -> BaasTransientServiceError:
    err = BaasTransientServiceError("dummy-raw-timeout-detail")
    err.__cause__ = httpx.ReadTimeout("dummy-raw-timeout-detail")
    return err


@pytest.mark.parametrize("method_name", ["invoke", "invoke_multipart", "stream"])
@pytest.mark.parametrize(
    ("baas_error", "expected_exc_type"),
    [
        (BaasNoActiveDevicesError(status_code=404), "BaasNoActiveDevicesError"),
        (BaasNoDevicesFoundError("dummy-no-devices-detail"), "BaasNoDevicesFoundError"),
        (BaasBotNotFoundError("dummy-bot-not-found-detail"), "BaasBotNotFoundError"),
    ],
)
def test_transport_maps_baas_not_ready_errors_without_leaking_text(
    method_name, baas_error, expected_exc_type
):
    transport, baas = _transport()
    baas.invoke_http.side_effect = baas_error
    baas.get_http_info.side_effect = baas_error

    async def _call():
        if method_name == "invoke":
            return await transport.invoke({"binding_id": 1}, "GET", "/api/test")
        if method_name == "invoke_multipart":
            return await transport.invoke_multipart(
                {"binding_id": 1}, "/upload", files={}, data={}
            )
        return await transport.stream({"binding_id": 1}, "GET", "/stream")

    with pytest.raises(DeviceAdapterNotReadyError) as caught:
        asyncio.run(_call())

    assert isinstance(caught.value, ValueError)
    assert f"exc_type={expected_exc_type}" in str(caught.value)
    assert "dummy-" not in str(caught.value)
    assert "NO_ACTIVE_DEVICES" not in str(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("method_name", ["invoke", "invoke_multipart", "stream"])
@pytest.mark.parametrize(
    ("baas_error_factory", "expected_exc_type"),
    [
        (lambda: BaasTransientServiceError("dummy-502-body"), "BaasTransientServiceError"),
        (lambda: BaasTransientServiceError("dummy-connect-error"), "BaasTransientServiceError"),
        (_transient_read_timeout, "BaasTransientServiceError"),
        (lambda: BaasServiceError("dummy-generic-error"), "BaasServiceError"),
    ],
)
def test_transport_maps_baas_transient_and_generic_errors_to_sanitized_value_error(
    method_name, baas_error_factory, expected_exc_type
):
    transport, baas = _transport()
    baas_error = baas_error_factory()
    baas.invoke_http.side_effect = baas_error
    baas.get_http_info.side_effect = baas_error

    async def _call():
        if method_name == "invoke":
            return await transport.invoke({"binding_id": 1}, "GET", "/api/test")
        if method_name == "invoke_multipart":
            return await transport.invoke_multipart(
                {"binding_id": 1}, "/upload", files={}, data={}
            )
        return await transport.stream({"binding_id": 1}, "GET", "/stream")

    with pytest.raises(ValueError) as caught:
        asyncio.run(_call())

    assert type(caught.value) is ValueError
    assert not isinstance(caught.value, DeviceAdapterTimeoutError)
    assert not isinstance(caught.value, DeviceAdapterNotReadyError)
    assert f"exc_type={expected_exc_type}" in str(caught.value)
    assert "dummy-" not in str(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("method_name", ["invoke", "invoke_multipart", "stream"])
def test_transport_sanitizes_direct_connect_errors(method_name):
    transport, baas = _transport()
    raw_detail = "https://internal.example/path?marker=dummy-connect-detail"
    connect_err = httpx.ConnectError(raw_detail)
    baas.invoke_http.side_effect = connect_err
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/path", token="dummy", target="device"
    )
    sync_client = MagicMock()
    sync_client.__enter__.return_value = sync_client
    sync_client.post.side_effect = connect_err
    async_client = MagicMock()
    async_client.send = AsyncMock(side_effect=connect_err)
    async_client.aclose = AsyncMock()

    async def _call():
        if method_name == "invoke":
            return await transport.invoke({"binding_id": 1}, "GET", "/api/test")
        if method_name == "invoke_multipart":
            with patch("httpx.Client", return_value=sync_client):
                return await transport.invoke_multipart(
                    {"binding_id": 1}, "/upload", files={}, data={}
                )
        with patch("httpx.AsyncClient", return_value=async_client):
            return await transport.stream({"binding_id": 1}, "GET", "/stream")

    with pytest.raises(ValueError) as caught:
        asyncio.run(_call())

    assert type(caught.value) is ValueError
    assert "exc_type=ConnectError" in str(caught.value)
    assert raw_detail not in str(caught.value)
    assert caught.value.__cause__ is None
    if method_name == "stream":
        async_client.aclose.assert_awaited_once()


@pytest.mark.parametrize("timeout", [None, 1.0])
def test_invoke_multipart_maps_timeout(timeout):
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/upload", token="token-1", target="device"
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.side_effect = httpx.ReadTimeout("slow")

    with (
        patch("httpx.Client", return_value=client),
        pytest.raises(DeviceAdapterTimeoutError, match="POST /upload") as caught,
    ):
        asyncio.run(
            transport.invoke_multipart(
                {"binding_id": 1}, "/upload", files={}, data={}, timeout=timeout
            )
        )
    assert caught.value.__cause__ is None


def test_invoke_multipart_maps_http_504_to_timeout_error():
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/upload", token="token-1", target="device"
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.post.return_value = _response(504, {"detail": "gateway timeout"})

    with (
        patch("httpx.Client", return_value=client),
        pytest.raises(DeviceAdapterTimeoutError, match="HTTP 504") as caught,
    ):
        asyncio.run(
            transport.invoke_multipart(
                {"binding_id": 1}, "/upload", files={}, data={}
            )
        )
    assert isinstance(caught.value, TimeoutError)
    assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)


def test_invoke_multipart_maps_sandbox_unavailable_500_to_device_offline():
    """``invoke_multipart`` 与 ``invoke`` 共用 ``_map_status_error``，下游沙箱已
    回收/不存在时同样把确定性 500 信封翻译为 provider-neutral ``DeviceOfflineError``，
    而非 ``DeviceAdapterHTTPStatusError`` 一路上抛落 ERROR。封 README "invoke /
    invoke_multipart 经此翻译" 的真实 seam 回归。"""
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/api/skills/local/apply",
        token="token-1",
        target="device",
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.post.return_value = _response(500, dict(_SANDBOX_NOT_EXIST_BODY))

    with (
        patch("httpx.Client", return_value=client),
        pytest.raises(DeviceOfflineError) as caught,
    ):
        asyncio.run(
            transport.invoke_multipart(
                {"binding_id": 1, "engine_port": 20003},
                "/api/skills/local/apply",
                files={"file": ("weather.zip", b"zip", "application/zip")},
                data={"skill_name": "weather"},
            )
        )
    # 翻译为 provider-neutral DeviceOfflineError 且保留原文供诊断。
    assert "sandbox info not exist" in str(caught.value)
    assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)


def test_invoke_multipart_keeps_device_adapter_error_for_other_500_bodies():
    """无结构化沙箱信封的 500 在 multipart 路径上仍按 DeviceAdapterHTTPStatusError
    上抛，保留 ERROR 可见性，与 invoke 路径口径一致。"""
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/upload", token="token-1", target="device"
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.post.return_value = _response(500, {"detail": "internal error"})

    with (
        patch("httpx.Client", return_value=client),
        pytest.raises(DeviceAdapterHTTPStatusError) as caught,
    ):
        asyncio.run(
            transport.invoke_multipart(
                {"binding_id": 1}, "/upload", files={}, data={}
            )
        )
    assert caught.value.status_code == 500


@pytest.mark.parametrize("timeout", [None, 1.0])
def test_stream_maps_timeout_and_closes_client(timeout):
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/stream", token="token-1", target="device"
    )
    client = MagicMock()
    client.send = AsyncMock(side_effect=httpx.ReadTimeout("slow"))
    client.aclose = AsyncMock()

    with (
        patch("httpx.AsyncClient", return_value=client),
        pytest.raises(DeviceAdapterTimeoutError, match="POST /stream") as caught,
    ):
        asyncio.run(
            transport.stream({"binding_id": 1}, "POST", "/stream", timeout=timeout)
        )
    assert caught.value.__cause__ is None
    client.aclose.assert_awaited_once()


def test_stream_uses_baas_http_info_and_closes():
    transport, baas = _transport()
    baas.get_http_info.return_value = HttpConnectionInfo(
        http_url="https://proxy.example/api/chat/stream",
        token="token-1",
        target="ARCA_device@0:20003",
    )
    response = MagicMock()
    response.status_code = 200
    response.headers = {"content-type": "text/event-stream"}
    response.aclose = AsyncMock()

    async def chunks():
        yield b"one"
        yield b"two"

    response.aiter_bytes.side_effect = chunks
    client = MagicMock()
    client.build_request.return_value = httpx.Request(
        "POST", "https://proxy.example/api/chat/stream"
    )
    client.send = AsyncMock(return_value=response)
    client.aclose = AsyncMock()

    async def exercise_stream():
        with patch("httpx.AsyncClient", return_value=client):
            stream = await transport.stream(
                conn_info={"binding_id": 9, "engine_port": 20003},
                method="POST",
                path="/api/chat/stream",
                body={"message": "hello"},
            )
            body = [chunk async for chunk in stream.body]
            await stream.close()
            return stream, body

    stream, body = asyncio.run(exercise_stream())

    assert stream.status_code == 200
    assert body == [b"one", b"two"]
    baas.get_http_info.assert_called_once_with(
        bind_id=9,
        port=20003,
        path="/api/chat/stream",
        tenant=None,
        device_affinity=None,
        device_uuid=None,
    )
    client.build_request.assert_called_once_with(
        method="POST",
        url="https://proxy.example/api/chat/stream",
        json={"message": "hello"},
        params=None,
        headers={"x-proxypass-token": "token-1"},
    )
    response.aclose.assert_awaited_once()
    client.aclose.assert_awaited_once()
