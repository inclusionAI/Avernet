from __future__ import annotations

from secbaas.community.api.a2a import A2aGatewayRequest, A2aGatewayResult
from secbaas.community.spi.a2a import A2aGatewayPlugin

from ._target_resolver import A2aTargetResolver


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

    async def execute(self, request: A2aGatewayRequest) -> A2aGatewayResult:
        target = await self._target_resolver.resolve(
            request.tenant,
            session_id=request.context_id,
            metadata=request.metadata,
        )
        client = self._plugin.create_remote_client(target)
        try:
            return await client.send(request)
        finally:
            await client.close()
