"""Restart conflict semantics stay bounded to the daemon's restart operation."""

import pytest

from agentclaw.community.core.engine_runtime.errors import EngineRestartConflictError, EngineUpstreamError
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)

from .test_relay import BOT, OWNER, _Transport, _relay


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [
    (DeviceAdapterHTTPStatusError(409, "connections in use"), EngineRestartConflictError),
    (DeviceAdapterHTTPStatusError(500, "failed"), EngineUpstreamError),
    (DeviceAdapterTimeoutError("deadline"), DeviceAdapterTimeoutError),
    (ValueError("connection interrupted"), EngineUpstreamError),
])
async def test_restart_transport_failures(failure, expected):
    transport = _Transport(raises=failure)
    with pytest.raises(expected):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="POST",
            path="/api/engine/restart", body={"force": False},
        )
    assert transport.calls == [("POST", "/api/engine/restart")]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/engine/restart"), ("POST", "/api/sessions"),
])
async def test_other_operations_do_not_promote_upstream_409(method, path):
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=_Transport(raises=DeviceAdapterHTTPStatusError(409, "conflict"))).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method=method, path=path,
        )
