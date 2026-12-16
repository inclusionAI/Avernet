from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, status

from secbaas.community.api.a2a import A2aGatewayConfig
from secbaas.community.api.api_gateway import APIKeyValidator
from secbaas.community.spi.a2a import (
    A2aGatewayPlugin,
    A2aRunDispatcher,
    A2aTaskManager,
)

from ._router import build_a2a_router


class A2aGatewayRouteRegistrar:
    """Mount an authenticated A2A transport router onto the BaaS app."""

    def __init__(
        self,
        *,
        config: A2aGatewayConfig,
        plugin: A2aGatewayPlugin,
        run_dispatcher: A2aRunDispatcher,
        task_engine: A2aTaskManager,
        api_key_validator: APIKeyValidator,
    ) -> None:
        self._config = config
        self._plugin = plugin
        self._run_dispatcher = run_dispatcher
        self._task_engine = task_engine
        self._api_key_validator = api_key_validator

    async def register_route(self, app: FastAPI) -> None:
        """Register the A2A routes and Bearer-token guard."""
        app.include_router(
            build_a2a_router(
                plugin=self._plugin,
                run_dispatcher=self._run_dispatcher,
                task_engine=self._task_engine,
                public_base_url=self._config.public_base_url or "",
            ),
            dependencies=[Depends(self._validate_bearer_token)],
        )

    async def _validate_bearer_token(
        self,
        authorization: str | None = Header(default=None),
    ) -> None:
        """Trust the upstream caller after validating its Bearer token."""
        if not authorization:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": 40101, "message": "Token missing"},
            )

        parts = authorization.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": 40002, "message": "Parameter missing"},
            )

        record = await self._api_key_validator.verify(parts[1])
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": 40103, "message": "Token invalid"},
            )
