"""End-to-end transport-to-service tests for HTTP 504 timeout mapping in cron relay."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.cron.errors import CronApiTimeoutError
from agentclaw.community.core.cron.services.cron_relay import CronRelayService
from agentclaw.community.core.cron.services.cron_runtime_targets import (
    CRON_READ_TIMEOUT_SECONDS,
    CRON_WRITE_TIMEOUT_SECONDS,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)
from agentclaw.community.plugins.community.device_adapter_transport import (
    CommunityDeviceAdapterTransport,
)


def _make_service_with_http_response(
    *,
    method: str,
    path: str,
    status_code: int,
    payload: object,
) -> CronRelayService:
    baas = MagicMock()
    baas.invoke_http.return_value = httpx.Response(
        status_code,
        json=payload,
        request=httpx.Request(method, f"https://proxy.example{path}"),
    )
    transport = CommunityDeviceAdapterTransport(baas)
    return CronRelayService(
        bot_repository=MagicMock(),
        bot_provider=MagicMock(),
        device_provider=MagicMock(),
        transport=transport,
        resolver=MagicMock(),
        template_repo=MagicMock(),
        publish_repo=MagicMock(),
        runtime_bindings=MagicMock(),
        collaborators=MagicMock(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "expected_timeout"),
    [
        ("GET", CRON_READ_TIMEOUT_SECONDS),
        ("POST", CRON_WRITE_TIMEOUT_SECONDS),
    ],
)
async def test_invoke_transport_maps_adapter_504_to_cron_api_timeout_error(
    method: str,
    expected_timeout: float,
) -> None:
    """Transport translates HTTP 504 to DeviceAdapterTimeoutError; service maps TimeoutError."""
    svc = _make_service_with_http_response(
        method=method,
        path="/api/cron/t1/runs",
        status_code=504,
        payload={"detail": "Cron history request timed out"},
    )

    with pytest.raises(CronApiTimeoutError) as exc_info:
        await svc._invoke_transport(
            {"binding_id": 1},
            method=method,
            path="/api/cron/t1/runs",
            body=None,
            params=None,
        )

    err = exc_info.value
    assert err.error_code == 504
    assert isinstance(err.__cause__, DeviceAdapterTimeoutError)
    assert f"{expected_timeout:g}s" in str(err)
    assert "/api/cron/t1/runs" in str(err)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 500, 502, 503])
async def test_invoke_transport_re_raises_non_504_adapter_http_status_error(
    status_code: int,
) -> None:
    """Non-504/404 HTTP errors stay DeviceAdapterHTTPStatusError and never become 504."""
    svc = _make_service_with_http_response(
        method="GET",
        path="/api/cron/t1/runs",
        status_code=status_code,
        payload={"detail": "upstream failure"},
    )

    with pytest.raises(DeviceAdapterHTTPStatusError) as exc_info:
        await svc._invoke_transport(
            {"binding_id": 1},
            method="GET",
            path="/api/cron/t1/runs",
            body=None,
            params=None,
        )

    assert exc_info.value.status_code == status_code


@pytest.mark.asyncio
async def test_invoke_transport_re_raises_endpoint_not_found_error() -> None:
    """HTTP 404 from the adapter stays DeviceAdapterEndpointNotFoundError."""
    svc = _make_service_with_http_response(
        method="GET",
        path="/api/cron/t1",
        status_code=404,
        payload={"detail": "Task not found"},
    )

    with pytest.raises(DeviceAdapterEndpointNotFoundError) as exc_info:
        await svc._invoke_transport(
            {"binding_id": 1},
            method="GET",
            path="/api/cron/t1",
            body=None,
            params=None,
        )

    assert exc_info.value.status_code == 404
