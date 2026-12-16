from __future__ import annotations

from fastapi import FastAPI

from secbaas.community.api.a2a import A2aGatewayConfig
from secbaas.community.spi.a2a import (
    A2aGatewayPlugin,
    A2aRunDispatcher,
    A2aTaskManager,
)

from ._router import build_a2a_router


class A2aGatewayRouteRegistrar:
    """Mount an A2A transport router with the config-bound plugin and callbacks."""

    def __init__(
        self,
        *,
        config: A2aGatewayConfig,
        plugin: A2aGatewayPlugin,
        run_dispatcher: A2aRunDispatcher,
        task_engine: A2aTaskManager,
    ) -> None:
        self._config = config
        self._plugin = plugin
        self._run_dispatcher = run_dispatcher
        self._task_engine = task_engine

    async def register_route(self, app: FastAPI) -> None:
        """Register the A2A routes on the given FastAPI application."""
        from fastapi import Depends

        from .auth import validate_rpc_bearer_token

        app.include_router(
            build_a2a_router(
                plugin=self._plugin,
                run_dispatcher=self._run_dispatcher,
                task_engine=self._task_engine,
                public_base_url=self._config.public_base_url or "",
            ),
            dependencies=[Depends(validate_rpc_bearer_token)],
        )
