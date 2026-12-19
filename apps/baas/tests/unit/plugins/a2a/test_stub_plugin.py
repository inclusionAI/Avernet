from __future__ import annotations

import pytest

from secbaas.community.api.a2a import A2aGatewayRequest, A2aTarget
from secbaas.community.plugins.a2a import StubA2aGatewayPlugin
from secbaas.community.spi.a2a import A2aGatewayPlugin


def test_stub_plugin_implements_gateway_plugin_contract() -> None:
    plugin = StubA2aGatewayPlugin()
    assert isinstance(plugin, A2aGatewayPlugin)


def test_stub_plugin_has_empty_http_router() -> None:
    router = StubA2aGatewayPlugin().build_router(
        run_dispatcher=object(),
        task_engine=object(),
        public_base_url="http://localhost:8888",
    )
    assert router.prefix == "/a2a"
    assert list(router.routes) == []


@pytest.mark.asyncio
async def test_stub_remote_client_returns_disabled_projection() -> None:
    plugin = StubA2aGatewayPlugin()
    client = plugin.create_remote_client(
        A2aTarget(bot_id="bot-123", base_url="http://localhost")
    )
    chunks = [
        chunk
        async for chunk in client.stream(
            A2aGatewayRequest("bot-123", "run-123", "ctx-123", "hello", {})
        )
    ]
    await client.close()

    assert [chunk.text for chunk in chunks] == [""]
    assert chunks[0].metadata["provider"] == "stub"
