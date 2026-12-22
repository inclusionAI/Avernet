from __future__ import annotations

from collections.abc import AsyncIterator

from secbaas.community.api.a2a import A2aGatewayChunk, A2aGatewayRequest
from secbaas.community.logger import get_logger
from secbaas.community.spi.a2a import A2aGatewayPlugin

from ._target_resolver import A2aTargetResolver

logger = get_logger("core-a2a")


class A2aGatewayService:
    """Route one decoded A2A request through the selected transport plugin."""

    def __init__(
        self,
        *,
        plugin: A2aGatewayPlugin,
        target_resolver: A2aTargetResolver,
    ) -> None:
        self._plugin = plugin
        self._target_resolver = target_resolver

    async def stream(
        self, request: A2aGatewayRequest
    ) -> AsyncIterator[A2aGatewayChunk]:
        target = await self._target_resolver.resolve(
            request.tenant,
            session_id=request.context_id,
            metadata=request.metadata,
        )
        logger.info(
            "a2a target resolved tenant=%s task_id=%s context_id=%s base_url=%s "
            "device_id=%s",
            request.tenant,
            request.task_id,
            request.context_id,
            target.base_url,
            (target.metadata or {}).get("device_id"),
        )
        client = self._plugin.create_remote_client(target)
        try:
            async for chunk in client.stream(request):
                yield chunk
        finally:
            await client.close()
