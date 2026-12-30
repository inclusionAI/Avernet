from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit, urlunsplit

from secbaas.community.api.a2a import A2aTarget
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotHttpConnInfoDispatcher,
    BotNotAvailableError,
    HttpConnectionInfo,
)
from secbaas.community.core.service.bot_run import (
    BAAS_DEVICE_PROVIDERS,
    BaasBotServiceConfig,
    BotBindingResolver,
    extract_lifecycle_stage_from_tags,
    strip_agent_main_prefix,
)
from secbaas.community.logger import get_logger

_AGENT_ROOT_PATH = "/"

logger = get_logger("core-a2a")


class BotHttpA2aTargetResolver:
    """Resolve an A2A agent root with the existing HTTP device resolver.

    A2A is an HTTP protocol.  The transport SDK owns its card and RPC paths,
    so this resolver only resolves the bot's HTTP service root and delegates
    path handling to the A2A client selected by the gateway plugin.
    """

    def __init__(
        self,
        *,
        binding_resolver: BotBindingResolver,
        http_resolver: BotHttpConnInfoDispatcher,
        config: BaasBotServiceConfig,
    ) -> None:
        self._binding_resolver = binding_resolver
        self._http_resolver = http_resolver
        self._config = config

    async def resolve(
        self,
        bot_id: str,
        *,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> A2aTarget:
        metadata = metadata or {}
        binding = await self._binding_resolver.resolve_binding(
            bot_id=bot_id,
            metadata=metadata,
            lifecycle_stage=extract_lifecycle_stage_from_tags(metadata.get("tags")),
        )
        if binding is None:
            logger.warning(
                "a2a target unavailable bot_id=%s session_id=%s metadata=%s reason=no_binding",
                bot_id,
                session_id,
                metadata,
            )
            raise BotNotAvailableError(bot_id)

        conn_info = await self._resolve_conn_info(
            bot_id=bot_id,
            binding=binding,
            metadata=metadata,
            session_id=session_id,
        )

        base_url = conn_info.http_url
        if not base_url:
            logger.warning(
                "a2a target unavailable bot_id=%s session_id=%s reason=invalid_base_url "
                "http_url=%s",
                bot_id,
                session_id,
                conn_info.http_url,
            )
            raise BotNotAvailableError(bot_id)

        logger.info(
            "a2a target probe bot_id=%s session_id=%s base_url=%s device_id=%s "
            "engine_type=%s",
            bot_id,
            session_id,
            base_url,
            conn_info.device_id,
            binding.engine_type,
        )
        return A2aTarget(
            bot_id=bot_id,
            base_url=base_url,
            metadata={
                "device_id": conn_info.device_id,
                "engine_type": binding.engine_type,
                "token": conn_info.token,
            },
        )

    async def _resolve_conn_info(
        self,
        *,
        bot_id: str,
        binding: BotBindingInfo,
        metadata: dict[str, Any],
        session_id: str | None,
    ) -> HttpConnectionInfo:
        if binding.device_provider == "arca":
            if not binding.device_id:
                logger.warning(
                    "a2a target unavailable bot_id=%s session_id=%s "
                    "device_provider=arca reason=missing_device_id",
                    bot_id,
                    session_id,
                )
                raise BotNotAvailableError(bot_id)
            return await self._http_resolver.dispatch_paas_device_http_conn_info(
                paas_device_id=str(binding.device_id),
                port=self._config.adapter_port,
                path=_AGENT_ROOT_PATH,
            )

        return await self._http_resolver.dispatch_bot_http_conn_info(
            bot_uuid=self._own_bot_uuid(binding),
            port=self._config.adapter_port,
            path=_AGENT_ROOT_PATH,
            tenant=self._tenant(metadata),
            device_affinity=strip_agent_main_prefix(session_id)
            if session_id is not None
            else None,
        )

    def _own_bot_uuid(self, binding: BotBindingInfo) -> str:
        if binding.device_provider in BAAS_DEVICE_PROVIDERS:
            return str(binding.device_id)
        return str(binding.bot_id)

    def _tenant(
        self,
        metadata: dict[str, Any],
    ) -> str:
        tenant = metadata.get("tenant", "")
        return tenant if tenant else "team_claw"


def _agent_base_url(http_url: str) -> str:
    if not http_url:
        return ""
    parsed = urlsplit(http_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
