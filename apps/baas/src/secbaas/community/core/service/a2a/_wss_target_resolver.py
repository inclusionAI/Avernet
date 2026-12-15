from __future__ import annotations

from typing import Any

from secbaas.community.api.a2a import A2aTarget
from secbaas.community.api.bot_runtime import BotBindingInfo, BotNotAvailableError
from secbaas.community.core.service.bot_run import (
    BAAS_DEVICE_PROVIDERS,
    BaasBotServiceConfig,
    BotBindingResolver,
    BotEngineAdapterRegistry,
    strip_agent_main_prefix,
)
from secbaas.community.core.service.bot_runtime.dispatcher import (
    DefaultBotWssDispatcher,
)


class BotWssA2aTargetResolver:
    """Concrete A2A target resolver backed by the existing WS path resolver."""

    def __init__(
        self,
        *,
        binding_resolver: BotBindingResolver,
        wss_resolver: DefaultBotWssDispatcher,
        engine_adapter_registry: BotEngineAdapterRegistry,
        config: BaasBotServiceConfig,
    ) -> None:
        self._binding_resolver = binding_resolver
        self._wss_resolver = wss_resolver
        self._engine_adapter_registry = engine_adapter_registry
        self._config = config

    async def resolve(
        self,
        bot_id: str,
        *,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> A2aTarget:
        binding = await self._binding_resolver.resolve_binding(
            bot_id=bot_id,
            metadata=metadata or {},
        )
        if binding is None:
            raise BotNotAvailableError(bot_id)

        path = self._config.ws_path
        if self._engine_adapter_registry.has(binding.engine_type):
            adapter = self._engine_adapter_registry.get(binding.engine_type)
            path = adapter.ws_path()
        elif binding.engine_type:
            path = f"/api/{binding.engine_type}/ws"

        own_bot_uuid = self._own_bot_uuid(binding)
        tenant = self._tenant(binding, metadata or {})
        affinity = (
            strip_agent_main_prefix(session_id) if session_id is not None else None
        )

        conn_info = await self._wss_resolver.dispatch_bot_ws_conn_info(
            bot_uuid=own_bot_uuid,
            port=self._config.adapter_port,
            path=path,
            tenant=tenant,
            device_affinity=affinity,
        )
        base_url = conn_info.a2a_base_url.strip() or self._base_url_from_ws(
            conn_info.ws_url, path
        )
        if not base_url:
            raise BotNotAvailableError(bot_id)

        return A2aTarget(
            bot_id=bot_id,
            base_url=base_url,
            metadata={
                "device_id": conn_info.device_id,
                "target": conn_info.target,
                "engine_type": binding.engine_type,
            },
        )

    def _own_bot_uuid(self, binding: BotBindingInfo) -> str:
        if binding.device_provider in BAAS_DEVICE_PROVIDERS:
            return str(binding.device_id)
        return str(binding.bot_id)

    def _tenant(
        self,
        binding: BotBindingInfo,
        metadata: dict[str, Any],
    ) -> str:
        tenant = ""
        if binding.device_props:
            tenant = binding.device_props.get("tenant", "")
        if not tenant:
            tenant = metadata.get("tenant", "")
        if not tenant:
            tenant = binding.bot_id
        return tenant

    def _base_url_from_ws(self, ws_url: str, path: str) -> str:
        if not ws_url:
            return ""
        if ws_url.startswith("wss://"):
            url = ws_url[6:]
            scheme = "https"
        elif ws_url.startswith("ws://"):
            url = ws_url[5:]
            scheme = "http"
        else:
            url = ws_url
            scheme = "https"
        suffix = path if path.endswith("/") else path
        if suffix and url.endswith(suffix):
            url = url[: -len(suffix)]
        return f"{scheme}://{url}"
