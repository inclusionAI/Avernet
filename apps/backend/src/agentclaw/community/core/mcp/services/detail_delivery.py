"""Build and deliver one MCP payload from separate Bot and user scopes."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from agentclaw.community.core.bot_management.addressing import BotAddressResolver, ResolvedBotContext
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.devices.services.device_sync import DeviceSync
from agentclaw.community.core.devices.services.device_context import DeviceContext, DeviceNotBoundError, DeviceOfflineError
from agentclaw.community.core.devices.services.device_context_resolver import DeviceContextResolver
from agentclaw.community.core.mcp.mcp_config_service_protocol import MCPConfigServiceProtocol
from agentclaw.community.core.mcp.url_resolution import effective_mcp_url_override
from agentclaw.community.log import get_logger

logger = get_logger()


def resolve_detail_bot(
    bots: BotRepository, *, bot_id: str, entity_id: str | None, legacy_owner_id: str,
) -> ResolvedBotContext:
    """Explicit entities are exact; only omitted entities use a legacy locator."""
    resolver = BotAddressResolver(bots)
    if entity_id is not None:
        return resolver.resolve(bot_id=bot_id, entity_id=entity_id)
    return resolver.resolve(bot_id=bot_id, legacy_owner_id=legacy_owner_id)


def resolve_detail_device(resolver: DeviceContextResolver, resource: ResolvedBotContext, operator_id: str) -> DeviceContext:
    """Use the already resolved Bot binding while retaining the delivery actor.

    A persisted ``OFFLINE`` Bot or binding is a steady state, not a transient
    failure: short-circuit it here — before any provider HTTP round trip in
    ``resolve_for_binding`` — so the projection degrades to ``PENDING``
    instead of fanning out doomed device writes (each with its own retry
    window) against a device that cannot answer.
    """
    bot_id = resource.bot_id
    if str(resource.bot.get("status") or "").upper() == "OFFLINE":
        logger.info(
            "[MCPSyncService] 跳过离线 Bot 的设备解析: bot_id=%s, db_status=%s",
            bot_id, resource.bot.get("status"),
        )
        raise DeviceOfflineError(f"Bot {bot_id} is offline")
    binding_id = resource.bot.get("binding_id")
    if binding_id is None:
        raise DeviceNotBoundError(f"DeviceContextResolver: no active binding for bot={bot_id}")
    if str(resolver.binding_status(int(binding_id)) or "").upper() == "OFFLINE":
        logger.info(
            "[MCPSyncService] 跳过离线绑定的设备解析: bot_id=%s, binding_id=%s",
            bot_id, binding_id,
        )
        raise DeviceOfflineError(f"Bot {bot_id} device binding is offline")
    return resolver.resolve_for_binding(int(binding_id), operator_id, bot_id=bot_id)


class McpDetailNotDispatchedError(RuntimeError):
    """The detail could not be prepared before entering the device plugin."""


def offline_sync_error(bot_id: str) -> str:
    """Quiet-failure message for a persisted-OFFLINE bot or device binding.

    Logs at WARNING (设备离线 is a steady state waiting for the device to
    reconnect — the projection degrades to PENDING) so the offline path never
    lands in the ERROR alert channel.
    """
    error = f"bot={bot_id} 设备离线，无法推送 MCP 配置"
    logger.warning("[MCPSyncService] %s", error)
    return error


def offline_bot_sync_result(bot_id: str, exc: DeviceOfflineError) -> dict[str, Any]:
    """Per-bot quiet-failure item for multi-bot MCP fan-out when offline."""
    logger.warning("[MCPSyncService] 跳过 bot=%s: 设备离线", bot_id)
    return {
        "bot_id": bot_id,
        "synced": False,
        "reason": "设备离线",
        "error": str(exc),
    }


async def deliver_mcp_detail(
    *,
    config_service: MCPConfigServiceProtocol,
    plugin: DeviceSync,
    user_id: str,
    resource_entity_id: str,
    bot_id: str,
    mcp_data: dict[str, Any],
    api_key: str | None = None,
    custom_headers: Optional[dict[str, str]] = None,
    endpoint_env: Optional[str] = None,
    transport_protocol: Optional[str] = None,
    engine_type: Optional[str] = None,
    scoped_config_projection: bool = False,
    report_delivery_outcome: bool = False,
) -> bool:
    """向单个 bot 的设备推送 MCP 配置。

    由 ``sync_mcp_detail``、``sync_mcp_detail_to_all_bots`` 与 ``_sync_mcp_details``
    复用：合并 payload 后经 per-bot 的 Core ``DeviceSync`` 服务投递。

    Args:
        plugin: 由 ``_device_sync_dispatcher_provider().dispatch(ctx)`` 取得的 per-bot ``DeviceSync`` 服务。
        user_id: 读取用户继承配置的人员 ID。
        resource_entity_id: 已解析的 Bot 稳定资源实体，不能用人员 ID 替代。
        mcp_data: MCP 配置数据。
        api_key: 可选的 API key，覆盖默认值。
        custom_headers: 可选的自定义请求头。
        endpoint_env: 可选的 endpoint 环境。
        transport_protocol: 可选的传输协议。
        engine_type: 引擎类型。

    Returns:
        同步是否成功。
    """
    async def prepare(detail: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
        # MCP Center 返回的字段是 camelCase 的 serverCode，
        # 而内部流转时可能已转成 snake_case 的 server_code，需要兼容两种写法。
        server_code = detail.get("serverCode") or detail.get("server_code", "")
        if not server_code:
            logger.warning("[MCPSyncService] MCP 数据缺少 server_code")
            return None

        bot_override = await asyncio.to_thread(
            config_service.get_bot_override,
            bot_id=bot_id,
            owner_id=resource_entity_id,
            server_code=server_code,
        )
        user_config = await asyncio.to_thread(config_service.get_user_unified_config, user_id, server_code)
        url_override = effective_mcp_url_override(user_config, bot_override)
        use_scoped_validation = scoped_config_projection or bool(url_override)
        if bot_override and not use_scoped_validation:
            verdict = await asyncio.to_thread(
                config_service.validate_bot_override,
                user_id=user_id,
                server_code=server_code,
                config=bot_override,
                engine_type=engine_type,
            )
            if not verdict.get("valid"):
                logger.warning(
                    "[MCPSyncService] Bot MCP override 当前不可投影: "
                    "bot_id=%s, server_code=%s, error=%s",
                    bot_id,
                    server_code,
                    verdict.get("error"),
                )
                return None
            current_detail = verdict.get("mcp_data")
            if isinstance(current_detail, dict):
                # Validate and compose from one Center snapshot. Otherwise a
                # second, older detail carried by the caller could reintroduce
                # the endpoint shape the validation just rejected/replaced.
                detail = current_detail

        if use_scoped_validation:
            verdict = config_service.validate_effective_scoped_config(
                server_code=server_code,
                detail=detail,
                bot_config=bot_override or {},
                user_config=user_config or {},
                engine_type=engine_type,
                allow_custom_url=True,
            )
            if not verdict["valid"]:
                return None
        _api_key, merged_headers, _endpoint_env, _transport_protocol = await asyncio.to_thread(
            config_service.build_mcp_sync_payload,
            user_id=user_id,
            bot_id=bot_id,
            mcp_data=detail,
            api_key=api_key,
            custom_headers=custom_headers,
            endpoint_env=endpoint_env,
            transport_protocol=transport_protocol,
            engine_type=engine_type,
            bot_override=bot_override,
            user_config_snapshot=user_config or {},
        )
        strict_transport_protocol = bool(
            bot_override
            and _transport_protocol
            and (
                "endpoint_env" in bot_override
                or "transport_protocol" in bot_override
            )
        )

        return detail, {
            "api_key": _api_key,
            "custom_headers": merged_headers,
            "endpoint_env": _endpoint_env,
            "transport_protocol": _transport_protocol,
            "url_override": url_override,
            "strict_transport_protocol": strict_transport_protocol,
        }

    try:
        prepared = await prepare(mcp_data)
    except Exception as exc:
        if report_delivery_outcome:
            raise McpDetailNotDispatchedError() from exc
        raise
    if prepared is None:
        if report_delivery_outcome:
            raise McpDetailNotDispatchedError()
        return False

    # Device entry is deliberately outside the preparation failure handler.
    detail, arguments = prepared
    return await asyncio.to_thread(plugin.sync_single_mcp, detail, **arguments)
