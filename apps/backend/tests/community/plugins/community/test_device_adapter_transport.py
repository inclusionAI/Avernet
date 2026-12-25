"""BaaS-backed community engine adapter transport tests."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from agentclaw.community.core.service_bot.services.baas_service import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasServiceError,
    BaasTransientServiceError,
    HttpConnectionInfo,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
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
    baas.invoke_http.side_effect = BaasServiceError("no active device")

    with pytest.raises(ValueError, match="resolve adapter connection"):
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/test"
            )
        )


@pytest.mark.parametrize(
    "exc",
    [
        BaasNoActiveDevicesError(status_code=503),
        BaasBotNotFoundError("BaaS bot not found: bot-1"),
    ],
)
def test_invoke_preserves_structured_baas_offline_errors(exc):
    transport, baas = _transport()
    baas.invoke_http.side_effect = exc

    with pytest.raises(type(exc)):
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/cron"
            )
        )


def test_invoke_maps_baas_transient_error_to_value_error():
    transport, baas = _transport()
    baas.invoke_http.side_effect = BaasTransientServiceError("502 bad gateway")

    with pytest.raises(ValueError, match="resolve adapter connection"):
        asyncio.run(
            transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/cron"
            )
        )


def test_invoke_runs_in_adapter_io_pool_via_timed_thread():
    import threading
    from time import perf_counter

    from agentclaw.community.utils import runtime_list_timing as timing

    observed_threads: list[str] = []
    transport, baas = _transport()

    def invoke_http(**kwargs):
        observed_threads.append(threading.current_thread().name)
        return _response(200, {"success": True, "data": []})

    baas.invoke_http.side_effect = invoke_http

    async def exercise():
        timeline = timing.Timeline(started=perf_counter())
        token = timing.current.set(timeline)
        try:
            res = await transport.invoke(
                conn_info={"binding_id": 1}, method="GET", path="/api/cron"
            )
            return res, timeline.points
        finally:
            timing.current.reset(token)

    result, points = asyncio.run(exercise())
    assert result == {"success": True, "data": []}
    assert len(observed_threads) == 1
    assert observed_threads[0].startswith("adapter-io")
    assert [p.split(":", 1)[0] for p in points] == [
        "transport.submit",
        "transport.start",
        "transport.done",
        "transport.resume",
    ]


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
    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)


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
    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)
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
