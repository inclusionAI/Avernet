from __future__ import annotations

from types import SimpleNamespace

import pytest

from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotNotAvailableError,
    WsConnectionInfo,
)
from secbaas.community.core.service.a2a import BotWssA2aTargetResolver
from secbaas.community.core.service.bot_run._baas_service import BaasBotServiceConfig


class _BindingResolver:
    async def resolve_binding(self, *, bot_id: str, metadata: dict):
        return BotBindingInfo(
            bot_id=bot_id,
            entity_id="",
            device_id="device-123",
            device_provider="baas",
            binding_id=1,
            engine_type="openclaw",
        )


class _WssResolver:
    async def dispatch_bot_ws_conn_info(
        self,
        *,
        bot_uuid: str,
        port: int,
        path: str,
        tenant: str,
        device_affinity: str | None = None,
        device_uuid: str | None = None,
        ws_conn_mode: str | None = None,
    ):
        return WsConnectionInfo(
            ws_url="ws://example.com/api/openclaw/ws",
            token="token",
            target="target",
            expires_at=None,
            a2a_base_url="http://example.com",
        )


class _EngineAdapterRegistry:
    def has(self, engine_type: str) -> bool:
        return False

    def get(self, engine_type: str):
        raise LookupError(engine_type)


@pytest.mark.asyncio
async def test_target_resolver_uses_binding_and_wss_connection() -> None:
    resolver = BotWssA2aTargetResolver(
        binding_resolver=_BindingResolver(),
        wss_resolver=_WssResolver(),
        engine_adapter_registry=_EngineAdapterRegistry(),
        config=BaasBotServiceConfig(),
    )

    target = await resolver.resolve(
        "bot-123",
        session_id="ctx-123",
        metadata={},
    )

    assert target.bot_id == "bot-123"
    assert target.base_url == "http://example.com"
    assert target.metadata["engine_type"] == "openclaw"
