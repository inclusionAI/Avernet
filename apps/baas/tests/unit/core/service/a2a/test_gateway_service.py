from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from secbaas.community.api.a2a import A2aGatewayChunk, A2aGatewayRequest, A2aTarget
from secbaas.community.core.service.a2a import A2aGatewayService


class _StaticResolver:
    async def resolve(
        self,
        bot_id: str,
        *,
        session_id: str | None = None,
        metadata: dict | None = None,
    ) -> A2aTarget:
        return A2aTarget(bot_id=bot_id, base_url="http://testserver")


class _FakeRemoteClient:
    def __init__(self, target: A2aTarget) -> None:
        self.target = target
        self.closed = False

    async def stream(
        self, request: A2aGatewayRequest
    ) -> AsyncIterator[A2aGatewayChunk]:
        yield A2aGatewayChunk("gateway::")
        yield A2aGatewayChunk(f"{self.target.base_url}::{request.tenant}")
        yield A2aGatewayChunk(f"::{request.message}")

    async def close(self) -> None:
        self.closed = True


class _FakePlugin:
    def __init__(self) -> None:
        self.targets: list[str] = []

    def create_remote_client(self, target: A2aTarget) -> _FakeRemoteClient:
        self.targets.append(target.base_url)
        return _FakeRemoteClient(target)

    def build_router(self, *, run_dispatcher, task_engine, public_base_url: str):
        raise AssertionError("router construction is not part of stream()")


@pytest.mark.asyncio
async def test_gateway_service_resolves_target_and_streams_plugin_chunks() -> None:
    plugin = _FakePlugin()
    service = A2aGatewayService(
        plugin=plugin,
        target_resolver=_StaticResolver(),
    )

    chunks = [
        chunk.text
        async for chunk in service.stream(
            A2aGatewayRequest(
                tenant="bot-123",
                task_id="run-123",
                context_id="ctx-123",
                message="hello",
                metadata={},
            )
        )
    ]

    assert chunks == ["gateway::", "http://testserver::bot-123", "::hello"]
    assert plugin.targets == ["http://testserver"]


@pytest.mark.asyncio
async def test_gateway_service_closes_remote_client_after_stream() -> None:
    class _TrackingPlugin(_FakePlugin):
        def __init__(self) -> None:
            super().__init__()
            self.client = _FakeRemoteClient(A2aTarget("bot", "http://target"))

        def create_remote_client(self, target: A2aTarget) -> _FakeRemoteClient:
            return self.client

    plugin = _TrackingPlugin()
    service = A2aGatewayService(plugin=plugin, target_resolver=_StaticResolver())
    async for _chunk in service.stream(
        A2aGatewayRequest("bot", "run", "ctx", "hello", {})
    ):
        pass
    assert plugin.client.closed is True
