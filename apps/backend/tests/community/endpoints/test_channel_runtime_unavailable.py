"""Channel update endpoints must not misreport runtime unavailability as a missing openclaw.json.

Production shape of the failure: an openclaw bot's in-container engine was
momentarily uninitialized, its ``/api/file/read`` answered HTTP 500, and the
loose read flattened that into ``None`` — surfacing as a 500
"同步失败：openclaw.json不存在" although the file existed and a retry shortly
after restarting the engine succeeded. ``sync_channel_to_openclaw`` now reads
through the error-preserving ``checked`` path, so a runtime read failure
reaches the router as ``SandboxFileReadError`` / device-unavailable errors
instead of ``FileNotFoundError``.

These cases pin the router classification: the three unavailability errors map
to a retryable 503 that never claims the file is missing, while a genuinely
confirmed absence keeps the historical 500 wording. Failures are injected at
the DI seam (``ChannelServiceProtocol``) — the same seam production wires —
so each case documents exactly the mapping branch it pins.
"""

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.api.channel_service import ChannelServiceProtocol
from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)
from agentclaw.community.core.repository.protocols.chat import ChannelRepository
from agentclaw.community.plugin_api.sandbox_runtime import SandboxFileReadError
from tests.community.endpoints.test_channel_router import _seed_owner_with_bot
from tests.community.framework import bind_failing_method

_UPDATE_CHANNEL_BODY = {
    "type": "dingding",
    "description": "runtime unavailability test",
    "identity_id": "u_owner",
    "bind_bot_id": "bot_test",
    "config": {"client_id": "client-1"},
    "status": "1",
}


def _seed_openclaw_channel(world) -> int:
    """Seed an owner, an openclaw bot, and one draft dingding channel row."""
    _seed_owner_with_bot(world)
    return world.get(ChannelRepository).insert_channel(
        type="dingding",
        description="runtime unavailability test",
        identity_id="u_owner",
        bind_bot_id="bot_test",
        config={"client_id": "client-1", "client_secret": "secret-1"},
        status="0",
        stage=None,
    )


def _post(client, path, *, params=None, json=None):
    return client.post(
        path,
        params=params,
        json=json,
        headers={"x-user-id": "u_owner"},
    )


def test_update_status_runtime_read_error_is_503_not_file_missing(
    app_with_testing_modules, world
):
    channel_id = _seed_openclaw_channel(world)
    bind_failing_method(
        world,
        ChannelServiceProtocol,
        "set_channel_status",
        SandboxFileReadError("ARCA file read failed"),
    )
    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        response = _post(
            client,
            f"/api/channels/{channel_id}/updateStatus",
            params={"status": "0"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "同步失败：设备暂不可用，请稍后重试"
    assert "openclaw.json不存在" not in response.text


@pytest.mark.parametrize(
    "error",
    [
        DeviceOfflineError("simulated inactive runtime"),
        DeviceConnectionUnavailableError("simulated connection loss"),
    ],
    ids=["device_offline", "device_connection_unavailable"],
)
def test_update_status_device_unavailable_is_503(
    app_with_testing_modules, world, error
):
    channel_id = _seed_openclaw_channel(world)
    bind_failing_method(
        world,
        ChannelServiceProtocol,
        "set_channel_status",
        error,
    )
    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        response = _post(
            client,
            f"/api/channels/{channel_id}/updateStatus",
            params={"status": "0"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "同步失败：设备暂不可用，请稍后重试"
    assert "openclaw.json不存在" not in response.text


def test_update_status_confirmed_missing_file_keeps_500_wording(
    app_with_testing_modules, world
):
    """A confirmed-absent openclaw.json keeps the historical 500 wording."""
    channel_id = _seed_openclaw_channel(world)
    bind_failing_method(
        world,
        ChannelServiceProtocol,
        "set_channel_status",
        FileNotFoundError(
            "JSON config file not found: /tmp/bot/openclaw/openclaw.json"
        ),
    )
    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        response = _post(
            client,
            f"/api/channels/{channel_id}/updateStatus",
            params={"status": "0"},
        )
    assert response.status_code == 500
    assert "同步失败：openclaw.json不存在" in response.text


def test_update_channel_sync_runtime_read_error_is_503(
    app_with_testing_modules, world
):
    """The /update entry (status=1 → sync_active_channel) shares the mapping."""
    channel_id = _seed_openclaw_channel(world)
    bind_failing_method(
        world,
        ChannelServiceProtocol,
        "sync_active_channel",
        SandboxFileReadError("ARCA file read failed"),
    )
    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        response = _post(
            client,
            f"/api/channels/{channel_id}/update",
            json=_UPDATE_CHANNEL_BODY,
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "同步失败：设备暂不可用，请稍后重试"
    assert "openclaw.json不存在" not in response.text
