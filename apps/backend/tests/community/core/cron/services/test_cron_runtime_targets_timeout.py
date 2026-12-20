"""Unit tests for HTTP 504 timeout mapping in CronRuntimeTargetMixin._invoke_transport."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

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
)


def _make_service(transport: MagicMock) -> CronRelayService:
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
    """Adapter HTTP 504 maps to CronApiTimeoutError with preserved cause and deadline."""
    upstream_504 = DeviceAdapterHTTPStatusError(
        504,
        '{"detail":"Cron history request timed out"}',
    )
    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=upstream_504)
    svc = _make_service(transport)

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
    assert err.__cause__ is upstream_504
    assert f"{expected_timeout:g}s" in str(err)
    assert "/api/cron/t1/runs" in str(err)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 404, 500, 502, 503])
async def test_invoke_transport_re_raises_non_504_adapter_http_status_error(
    status_code: int,
) -> None:
    """Non-504 DeviceAdapterHTTPStatusError must propagate untouched, never become 504."""
    upstream_err = DeviceAdapterHTTPStatusError(status_code, "upstream failure")
    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=upstream_err)
    svc = _make_service(transport)

    with pytest.raises(DeviceAdapterHTTPStatusError) as exc_info:
        await svc._invoke_transport(
            {"binding_id": 1},
            method="GET",
            path="/api/cron/t1/runs",
            body=None,
            params=None,
        )

    assert exc_info.value is upstream_err
    assert exc_info.value.status_code == status_code


@pytest.mark.asyncio
async def test_invoke_transport_re_raises_endpoint_not_found_error() -> None:
    """404 DeviceAdapterEndpointNotFoundError must propagate untouched."""
    not_found = DeviceAdapterEndpointNotFoundError('{"detail":"Task not found"}')
    transport = MagicMock()
    transport.invoke = AsyncMock(side_effect=not_found)
    svc = _make_service(transport)

    with pytest.raises(DeviceAdapterEndpointNotFoundError) as exc_info:
        await svc._invoke_transport(
            {"binding_id": 1},
            method="GET",
            path="/api/cron/t1",
            body=None,
            params=None,
        )

    assert exc_info.value is not_found
