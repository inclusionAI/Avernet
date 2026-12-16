from __future__ import annotations

import pytest

from secbaas.community.api.a2a import A2aGatewayRequest, A2aTarget
from secbaas.community.plugins.a2a import StubA2aRemoteClient


@pytest.mark.asyncio
async def test_stub_remote_client_is_open_source_safe() -> None:
    client = StubA2aRemoteClient(
        A2aTarget(bot_id="bot-123", base_url="http://localhost")
    )

    result = await client.send(
        A2aGatewayRequest(
            tenant="bot-123",
            task_id="run-123",
            context_id="ctx-123",
            message="hello",
            metadata={},
        )
    )
    await client.close()

    assert result.text == ""
    assert result.metadata["provider"] == "stub"
    assert result.metadata["disabled"] is True
    assert result.metadata["target"] == "bot-123"
