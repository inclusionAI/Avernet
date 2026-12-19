from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter

from secbaas.community.api.a2a import (
    A2aGatewayChunk,
    A2aGatewayRequest,
    A2aTarget,
)
from secbaas.community.spi.a2a import A2aRunDispatcher, A2aTaskManager


class StubA2aGatewayPlugin:
    """Open-source-safe no-op A2A transport plugin."""

    def build_router(
        self,
        *,
        run_dispatcher: A2aRunDispatcher,
        task_engine: A2aTaskManager,
        public_base_url: str,
    ) -> APIRouter:
        # Keep the route set empty. Enterprise overlay registers the
        # SDK-backed transport at the same plugin selector.
        return APIRouter(prefix="/a2a")

    def create_remote_client(self, target: A2aTarget) -> StubA2aRemoteClient:
        return StubA2aRemoteClient(target)


class StubA2aRemoteClient:
    """No-op outbound client for open-source deployments."""

    def __init__(self, target: A2aTarget) -> None:
        self.target = target

    async def stream(
        self, request: A2aGatewayRequest
    ) -> AsyncIterator[A2aGatewayChunk]:
        yield A2aGatewayChunk(
            metadata={
                "disabled": True,
                "provider": "stub",
                "target": self.target.bot_id,
                "task_id": request.task_id,
            },
        )

    async def close(self) -> None:
        return None
