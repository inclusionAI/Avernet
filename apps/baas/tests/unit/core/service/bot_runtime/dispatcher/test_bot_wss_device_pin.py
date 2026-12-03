"""Exact device identity in targeted WebSocket connection resolution."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bot_runtime import WsConnectionInfo
from secbaas.community.core.repository.bot import BotRepository
from secbaas.community.core.repository.device import DeviceRepository
from secbaas.community.core.service.bot_runtime.dispatcher import (
    DefaultBotWssDispatcher,
    _wss_dispatcher,
)
from secbaas.community.core.service.paas import PaasServiceFacade


@pytest.mark.asyncio
async def test_targeted_connection_attests_baas_uuid_separately_from_provider_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_wss_dispatcher, "get_current_env", lambda: "pre")
    bot_repo = MagicMock(spec=BotRepository)
    bot_repo.get_active_by_bot_uuid.return_value = SimpleNamespace(
        id=1, bot_uuid="bot-uuid", tenant="tenant", env="pre"
    )
    device_repo = MagicMock(spec=DeviceRepository)
    device_repo.list_by_bot_id.return_value = [
        SimpleNamespace(
            device_uuid="device-uuid",
            tenant="tenant",
            env="pre",
            status="ACTIVE",
            provider_device_id="provider-device-id",
        )
    ]
    paas_facade = AsyncMock(spec=PaasServiceFacade)
    paas_facade.resolve_ws_conn_info.return_value = WsConnectionInfo(
        ws_url="wss://proxy.example.test/proxypass/provider-device-id/ws",
        token="test-token",
        target="provider-device-id",
        expires_at=datetime(2026, 4, 24, 12, tzinfo=UTC),
    )
    dispatcher = DefaultBotWssDispatcher(bot_repo, device_repo, paas_facade)

    result = await dispatcher.dispatch_bot_ws_conn_info(
        bot_uuid="bot-uuid",
        port=20003,
        path="/ws",
        tenant="tenant",
        device_uuid="device-uuid",
    )

    assert result.device_uuid == "device-uuid"
    assert result.device_id == "provider-device-id"
    paas_facade.resolve_ws_conn_info.assert_awaited_once_with(
        paas_device_id="provider-device-id", port=20003, path="/ws", ws_conn_mode=None
    )
