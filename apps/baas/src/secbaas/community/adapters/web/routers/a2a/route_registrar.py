from __future__ import annotations

import os

from fastapi import Depends, FastAPI, Header, HTTPException, status

from secbaas.community.api.a2a import A2aGatewayConfig
from secbaas.community.logger import get_logger
from secbaas.community.spi.a2a import (
    A2aGatewayPlugin,
    A2aRunDispatcher,
    A2aTaskManager,
)
from secbaas.community.spi.secret import SecretStorePlugin

from ._router import build_a2a_router

# Shared with the BCN downlink guard: both endpoints are called by the same
# upstream with the same static token.
_TOKEN_ENV = "BCS_BAAS_DOWNLINK_TOKEN"
_TOKEN_SECRET = "other_manual_secbaas_bcn_to_provider_token"

logger = get_logger("core-a2a")


class A2aGatewayRouteRegistrar:
    """Mount an authenticated A2A transport router onto the BaaS app."""

    def __init__(
        self,
        *,
        config: A2aGatewayConfig,
        plugin: A2aGatewayPlugin,
        run_dispatcher: A2aRunDispatcher,
        task_engine: A2aTaskManager,
        secret_plugin: SecretStorePlugin,
    ) -> None:
        self._config = config
        self._plugin = plugin
        self._run_dispatcher = run_dispatcher
        self._task_engine = task_engine
        self._secret_plugin = secret_plugin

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
            logger.warning("a2a gateway auth rejected reason=token_missing")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": 40101, "message": "Token missing"},
            )

        parts = authorization.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            logger.warning(
                "a2a gateway auth rejected reason=malformed_header scheme=%s",
                parts[0] if parts else "",
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": 40103,
                    "message": "Invalid Authorization header format",
                },
            )

        expected_token = self._expected_token()
        if not expected_token:
            logger.debug("a2a gateway auth skipped reason=no_expected_token")
            return

        if parts[1] != expected_token:
            logger.warning("a2a gateway auth rejected reason=token_mismatch")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": 40103, "message": "Token invalid"},
            )

    def _expected_token(self) -> str:
        expected_token = os.getenv(_TOKEN_ENV, "")
        if expected_token:
            return expected_token
        try:
            return self._secret_plugin.get_secret(_TOKEN_SECRET)
        except RuntimeError:
            # The default local stub has no secret; the opt-in bridge supplies
            # a process-local token, matching the downlink guard.
            logger.debug(
                "a2a gateway token secret unavailable secret=%s", _TOKEN_SECRET
            )
            return ""
