"""MCP 同步编排服务。

按职责拆分为配置推送（sync_mcp_details / sync_mcp_detail / remove_mcp_detail）
与权限刷新（refresh_mcp_scope）两个层面。
``MCPSyncService`` 只依赖 Protocol，无需旧单体服务即可测试。
"""
from __future__ import annotations

from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

from injector import inject
from agentclaw.community.core.digital_employee.contracts import DigitalEmployeeServiceProtocol

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.identity import CallerIdentityRepositoryProtocol
from agentclaw.community.core.devices.services.device_context import (
    DeviceOfflineError,
    DeviceNotBoundError,
    UnknownProviderError,
)
from agentclaw.community.core.bot_management.addressing import BotAddressResolver, ResolvedBotContext
from agentclaw.community.core.mcp.services.config_service import MCPConfigService
from agentclaw.community.core.mcp.services.detail_delivery import (
    deliver_mcp_detail, offline_bot_sync_result, offline_sync_error, resolve_detail_bot, resolve_detail_device,
)
from agentclaw.community.core.mcp.services.detail_fanout import (
    deliver_mcp_detail_batch,
    fan_out_mcp_details,
    server_code_of,
)
from agentclaw.community.core.mcp.services.passport_scope import (
    passport_mcp_codes_from_entries,
    passport_mcp_items_from_entries,
)
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    build_passport_resource_scope,
)
from agentclaw.community.core.mcp.services.passport_scope_sync import (
    update_mcp_passport_scope,
)
from agentclaw.community.core.mcp.services.repositories import BotMCPProvider
from agentclaw.community.core.devices.services.device_sync import DeviceSync
from agentclaw.community.core.devices.services.mcp_device_payload import (
    format_safe_mcp_error_digest,
    is_payload_prep_delivery_failure,
)
from agentclaw.community.core.repository.protocols.bot import UserMCPConfigRepository
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin
from agentclaw.community.plugin_api.passport import PassportPlugin
from agentclaw.community.log import get_logger
from agentclaw.community.core.mcp.mcp_sync_service_protocol import MCP_CONFIG_FANOUT_LIMIT, MCPSyncServiceProtocol

if TYPE_CHECKING:
    from agentclaw.community.core.devices.services.device_context_resolver import (
        DeviceContextResolver,
    )
    from agentclaw.community.plugin_api.device_sync_dispatcher import DeviceSyncDispatcher

logger = get_logger()

_DESIRED_STATE_DETAIL_CONCURRENCY = 10
_COLLECTED_DETAIL_CONCURRENCY = 5


@dataclass
class DeviceSyncResult:
    success: bool = False
    stage: str = "init"
    total: int = 0
    success_count: int = 0
    failed_count: int = 0
    failed_server_codes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    retry_attempts: int = 0
    device_desc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "stage": self.stage,
            "total": self.total,
            "success_count": self.success_count,
            "failed_count": self.failed_count,
            "failed_mcps": self.failed_server_codes,
            "errors": self.errors,
            "retry_attempts": self.retry_attempts,
            "device_ip": self.device_desc,
        }


def _sync_summary(sync_results: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "affected_bot_count": len(sync_results),
        "synced_count": sum(1 for item in sync_results if item.get("synced")),
        "offline_count": sum(
            1 for item in sync_results if item.get("reason") == "设备离线"
        ),
        "runtime_drift_count": sum(
            1 for item in sync_results if item.get("reason") == "RUNTIME_DRIFT"
        ),
        "failed_count": sum(
            1
            for item in sync_results
            if not item.get("synced") and item.get("reason") != "设备离线"
        ),
    }


class MCPSyncService(MCPSyncServiceProtocol):
    """编排批量 MCP 同步到设备以及 passport 更新。"""

    @inject
    def __init__(
        self,
        mcp_provider_factory: Callable[[], BotMCPProvider],
        mcp_center: MCPCenterPlugin,
        user_mcp_config_repo: UserMCPConfigRepository,
        passport_update: PassportPlugin,
        mcp_config_service: MCPConfigService,
        bot_repository: BotRepository,
        caller_identity_repository: CallerIdentityRepositoryProtocol,
        resolver_provider: 'Callable[[], "DeviceContextResolver"]',
        device_sync_dispatcher_provider: 'Callable[[], "DeviceSyncDispatcher"]',
        employee_service_provider: Callable[[], DigitalEmployeeServiceProtocol] | None = None,
    ) -> None:
        self._mcp_provider_factory = mcp_provider_factory
        self._mcp_provider_cached: BotMCPProvider | None = None
        self.mcp_center = mcp_center
        self.user_mcp_config_repo = user_mcp_config_repo
        self.passport_update = passport_update
        self.mcp_config_service = mcp_config_service
        self.bot_repository = bot_repository
        self.caller_identity_repository = caller_identity_repository
        self._employee_service_provider = employee_service_provider
        self._resolver_provider = resolver_provider
        self._device_sync_dispatcher_provider = device_sync_dispatcher_provider

    @property
    def mcp_provider(self) -> BotMCPProvider:
        """获取 ``BotMCPProvider`` 实例（记忆化）。

        首次访问时通过惰性工厂解析并缓存，后续调用直接复用，
        避免单次同步流程中重复触发注入器查找。
        """
        if self._mcp_provider_cached is None:
            self._mcp_provider_cached = self._mcp_provider_factory()
        return self._mcp_provider_cached

    async def sync_mcp_details(
        self,
        user_id: str,
        entity_id: str,
        bot_id: str,
        entity_type: str = "staff",
        engine_type: Optional[str] = None,
        active_only: bool = False,
    ) -> dict[str, Any]:
        """Push the Bot's MCP configuration to its resolved device."""
        effective_engine = engine_type or "openclaw"
        scope_desc = "激活" if active_only else "全部"
        logger.info(
            "[MCPSyncService] 推送%s MCP 配置: user_id=%s, entity_id=%s, bot_id=%s, "
            "entity_type=%s, engine_type=%s",
            scope_desc, user_id, entity_id, bot_id, entity_type, effective_engine,
        )

        try:
            successes, failures = await self._sync_mcp_details(
                bot_id=bot_id,
                user_id=user_id,
                entity_id=entity_id,
                entity_type=entity_type,
                engine_type=effective_engine,
                active_only=active_only,
            )
        except DeviceOfflineError:
            # 设备离线是稳态:整批投递被 short-circuit,quiet-failure 收口。
            return {"success": False, "error": offline_sync_error(bot_id)}
        except RuntimeError as e:
            logger.error("[MCPSyncService] %s", e)
            return {"success": False, "error": str(e)}

        failed_codes = [
            (m.get("server_code") or m.get("serverCode") or "unknown")
            for m in failures
        ]
        synced_codes = [
            (m.get("server_code") or m.get("serverCode"))
            for m in successes
        ]

        result = DeviceSyncResult(
            success=len(failures) == 0,
            stage="complete" if not failures else "sync-config",
            total=len(successes) + len(failures),
            success_count=len(successes),
            failed_count=len(failures),
            failed_server_codes=failed_codes,
            errors=[f"{len(failures)} 个 MCP 同步失败: {', '.join(failed_codes)}"] if failures else [],
        ).to_dict()
        result["synced_server_codes"] = synced_codes

        logger.info(
            "[MCPSyncService] %s配置推送完成: bot_id=%s, 成功=%s, 失败=%s, synced=%s, failed=%s",
            scope_desc, bot_id, len(successes), len(failures), synced_codes, failed_codes,
        )
        return result

    async def sync_mcp_detail(
        self,
        *,
        user_id: str,
        mcp_data: dict[str, Any],
        bot_id: str,
        entity_id: Optional[str] = None,
        engine_type: Optional[str] = None,
    ) -> dict[str, Any]:
        """将单个 MCP 配置推送到指定 bot 的设备。

        用户向某个 skill set 新增单个 MCP 时调用，推送到目标 bot。

        Args:
            user_id: 用户 ID。仅用于 ``build_mcp_sync_payload`` 取该用户的 MCP 配置
                （api_key 等），是 per-user 维度。
            mcp_data: MCP 配置数据，需包含 ``server_code``。
            bot_id: 目标 bot ID。
            entity_id: bot 所属实体 ID。用于取 per-bot 投递插件与（teclaw）整产物
                compose 的 entity 口径——与 ``_declare_mcp_scope`` / ``_sync_mcp_details``
                一致。省略时先唯一解析历史 Owner/entity locator，配置读取仍使用稳定 entity。
            engine_type: 引擎类型，默认 ``openclaw``。

        Returns:
            ``{"success": bool, "error": str|None}`` 格式的结果字典。
        """
        _bot = bot_id or "unknown"
        if not server_code_of(mcp_data):
            return {"success": False, "error": f"向 bot={_bot} 推送 MCP 配置失败"}
        resource_bot = await asyncio.to_thread(
            resolve_detail_bot, self.bot_repository, bot_id=bot_id,
            entity_id=entity_id, legacy_owner_id=user_id,
        )
        resource_owner_id = resource_bot.entity_id
        try:
            # resolve_for_bot 是同步的,且内部要打一次阻塞 ws-info HTTP + 若干 DB
            # 查询。直接在协程里调用会占住 event loop,把 caller 的并发投递重新
            # 串行化(caller 的 gather 只有等这里让出才能轮到下一个 MCP)。
            ctx = await asyncio.to_thread(
                resolve_detail_device, self._resolver_provider(), resource_bot, entity_id or user_id,
            )
        except (DeviceNotBoundError, UnknownProviderError):
            error = f"bot={_bot} 缺少设备连接信息，无法推送 MCP 配置"
            logger.error("[MCPSyncService] %s", error)
            return {"success": False, "error": error}
        except DeviceOfflineError:
            # 设备离线是稳态:quiet-failure 收口,不上抛裸异常。
            return {"success": False, "error": offline_sync_error(_bot)}
        plugin = self._device_sync_dispatcher_provider().dispatch(ctx)
        effective_engine_type = engine_type or ctx.conn_info.get("engine_type")

        # 投递由 per-bot 插件按容器类型自行决定：arca/baas 走单条 /api/mcp 增量，
        # teclaw 重组并投递整份 artifact，local no-op——MCPSyncService 不再分支。
        try:
            sync_success = await self._sync_mcp_detail(
                plugin=plugin,
                user_id=user_id,
                resource_entity_id=resource_owner_id,
                bot_id=bot_id,
                mcp_data=mcp_data,
                engine_type=effective_engine_type,
            )
        except DeviceOfflineError:
            return {"success": False, "error": offline_sync_error(_bot)}
        if not sync_success:
            error = f"向 bot={_bot} 推送 MCP 配置失败"
            logger.error("[MCPSyncService] %s", error)
            return {"success": False, "error": error}

        return {"success": True}

    async def sync_mcp_details_for_bot(
        self,
        *,
        user_id: str,
        mcp_entries: list[dict[str, Any]],
        bot_id: str,
        entity_id: Optional[str] = None,
        engine_type: Optional[str] = None,
        device_sync: DeviceSync | None = None,
        config_target: ResolvedBotContext | None = None,
        report_delivery_outcome: bool = False,
    ) -> dict[str, Any]:
        """把一批已备齐的 MCP 详情推送到**同一个** bot 的设备。

        跟逐条 ``sync_mcp_detail`` 只差一处,但是决定性的一处:设备解析
        (``resolve_for_bot`` + dispatch)只做一次。一份 desired state 里所有
        MCP 的目标 bot 相同,逐条解析等于把同一个答案算 N 遍——每遍一次阻塞
        ws-info HTTP 加若干 DB 查询,而且跑在 event loop 上,会把 caller 的并发
        投递重新串行化。与 ``_sync_mcp_details`` 的差别则在入参:那条链路自己去
        ``BotMCPProvider`` collect 列表,这里直接收 caller 给定的 desired state。

        Args:
            user_id: 用户 ID。仅用于 ``build_mcp_sync_payload`` 取该用户的 MCP
                配置(api_key 等),是 per-user 维度。
            mcp_entries: 待推送的 MCP 详情列表;caller 已备齐,本方法不再回查。
            device_sync: 本次投影已解析的目标；提供时不再解析或切换设备。
                省略时保持独立调用的原行为。禁止跨请求复用。
            bot_id: 目标 bot ID——列表内所有 MCP 共用。
            entity_id: Bot 稳定实体 ID；省略时先唯一解析历史 Owner/entity locator。
            engine_type: 引擎类型,默认 ``openclaw``。
            report_delivery_outcome: 供持久投递记录使用。失败时附上
                ``delivery_uncertain``，明确区分准备失败与投递结果未知。

        Returns:
            ``{"success": bool, "error": str}``,失败时 ``error`` 列出失败的
            server_code。
        """
        _bot = bot_id or "unknown"
        if not mcp_entries:
            # 无 MCP 可投递:不必解析设备。allow-list 的声明是 caller 的事。
            return {"success": True}

        def failed(error: str, *, delivery_uncertain: bool = False) -> dict[str, Any]:
            result = {"success": False, "error": error}
            if report_delivery_outcome:
                result["delivery_uncertain"] = delivery_uncertain
            return result

        try:
            resource_bot = await asyncio.to_thread(
                resolve_detail_bot, self.bot_repository, bot_id=bot_id,
                entity_id=entity_id, legacy_owner_id=user_id,
            )
            if config_target is not None and (
                resource_bot.bot_pk != config_target.bot_pk
                or resource_bot.current_owner_id != config_target.current_owner_id
            ):
                return failed("Bot address changed before MCP projection")
            resource_owner_id = resource_bot.entity_id
            effective_engine_type = engine_type
            if device_sync is None:
                try:
                    ctx = await asyncio.to_thread(
                        resolve_detail_device, self._resolver_provider(), resource_bot, entity_id or user_id,
                    )
                except (DeviceNotBoundError, UnknownProviderError):
                    error = f"bot={_bot} 缺少设备连接信息，无法推送 MCP 配置"
                    logger.error("[MCPSyncService] %s", error)
                    return failed(error)
                except DeviceOfflineError:
                    # 设备离线是稳态:deliveries 未发生,结果可知(不 uncertain)。
                    return failed(offline_sync_error(_bot))
                device_sync = self._device_sync_dispatcher_provider().dispatch(ctx)
                effective_engine_type = effective_engine_type or ctx.conn_info.get(
                    "engine_type"
                )
            plugin = device_sync

        except Exception as exc:
            if not report_delivery_outcome:
                raise
            logger.warning(
                "[MCPSyncService] failed to prepare MCP detail batch: bot_id=%s, error=%s",
                _bot, format_safe_mcp_error_digest(exc),
            )
            return failed("Bot or device could not be resolved before MCP projection")

        outcome = await deliver_mcp_detail_batch(
            mcps=mcp_entries,
            push_one=lambda mcp: self._sync_mcp_detail(
                plugin=plugin,
                user_id=user_id,
                resource_entity_id=resource_owner_id,
                bot_id=bot_id,
                mcp_data=mcp,
                engine_type=effective_engine_type,
                scoped_config_projection=config_target is not None,
                report_delivery_outcome=report_delivery_outcome,
            ),
            concurrency=_DESIRED_STATE_DETAIL_CONCURRENCY,
            bot_id=bot_id,
        )

        if outcome.failures:
            codes = [server_code_of(m) or "unknown" for m in outcome.failures]
            error = f"向 bot={_bot} 推送 MCP 配置失败: {', '.join(codes)}"
            logger.error("[MCPSyncService] %s", error)
            return failed(error, delivery_uncertain=outcome.delivery_uncertain)

        logger.info(
            "[MCPSyncService] desired state 详情推送完成: bot=%s, count=%s",
            _bot, len(mcp_entries),
        )
        return {"success": True}

    async def remove_mcp_detail(
        self,
        *,
        server_code: str,
        bot_id: str,
        user_id: str,
        device_sync: DeviceSync | None = None,
    ) -> dict[str, Any]:
        """从指定 bot 的设备上移除单个 MCP。

        当 skill set 被取消激活或 MCP 被删除时调用，确保设备端不再
        持有该 MCP 的注册信息。

        Args:
            server_code: 要移除的 MCP server code。
            bot_id: 目标 bot ID。
            user_id: 用户 ID。

            device_sync: 本次投影的已解析目标；省略时自行解析，不跨请求缓存。

        Returns:
            ``{"success": bool, "error": str|None}`` 格式的结果字典。
        """
        _bot = bot_id or "unknown"
        if device_sync is None:
            try:
                ctx = self._resolver_provider().resolve_for_bot(bot_id, user_id)
            except (DeviceNotBoundError, UnknownProviderError):
                error = f"bot={_bot} 缺少设备连接信息，无法移除 MCP {server_code}"
                logger.error("[MCPSyncService] %s", error)
                return {"success": False, "error": error}
            device_sync = self._device_sync_dispatcher_provider().dispatch(ctx)
        plugin = device_sync

        # teclaw 在 sync_remove_mcp 内部重组并投递整产物（compose 反映删除后的状态），
        # arca/baas 走单条移除请求——由插件按容器类型决定。
        ok = await asyncio.to_thread(plugin.sync_remove_mcp, server_code)
        if not ok:
            error = f"从 bot={_bot} 移除 MCP {server_code} 失败"
            logger.error("[MCPSyncService] %s", error)
            return {"success": False, "error": error}

        return {"success": True}

    async def refresh_mcp_scope(
        self,
        user_id: str,
        entity_id: str,
        bot_id: str,
        entity_type: str = "staff",
        engine_type: Optional[str] = None,
    ) -> dict[str, Any]:
        """刷新 bot 的 MCP 授权范围。

        向设备声明允许访问的 MCP 白名单（filter-servers），并同步更新
        passport 中的 MCP codes 列表。skill set 切换、激活/取消激活后调用。

        Args:
            user_id: 用户 ID。
            entity_id: 实体 ID。
            bot_id: 目标 bot ID。
            entity_type: 实体类型，默认 ``staff``。
            engine_type: 引擎类型，默认 ``openclaw``。

        Returns:
            ``{"success": bool, "error": str|None}`` 格式的结果字典。
        """
        effective_engine = engine_type or "openclaw"
        logger.info(
            "[MCPSyncService] 刷新 MCP 授权范围: user_id=%s, entity_id=%s, bot_id=%s, "
            "entity_type=%s, engine_type=%s",
            user_id, entity_id, bot_id, entity_type, effective_engine,
        )

        # 收集当前 bot 下所有激活 skill set 中的 MCP，用于后续白名单声明和 passport 更新。
        active_mcps = self.mcp_provider.collect_bot_active_mcps(
            entity_id=entity_id,
            bot_id=bot_id,
            user_id=user_id,
            entity_type=entity_type,
            engine_type=effective_engine,
        )
        mcp_codes_list = [
            (m.get("server_code") or m.get("serverCode"))
            for m in active_mcps
            if m.get("server_code") or m.get("serverCode")
        ]
        passport_mcp_codes = passport_mcp_codes_from_entries(active_mcps)
        logger.info(
            "[MCPSyncService] 收集到激活 MCP codes: %s, bot_id=%s",
            mcp_codes_list, bot_id,
        )
        if passport_mcp_codes != mcp_codes_list:
            logger.info(
                "[MCPSyncService] 过滤 local MCP 后的 passport MCP codes: %s, bot_id=%s",
                passport_mcp_codes, bot_id,
            )

        # 先向设备声明白名单：即使 active_mcps 为空也会调用，防止设备残留旧白名单。
        scope_result = await self._declare_mcp_scope(
            bot_id=bot_id,
            user_id=user_id,
            entity_id=entity_id,
            entity_type=entity_type,
            engine_type=effective_engine,
        )
        if not scope_result.get("success"):
            return scope_result

        # 白名单声明成功后，再更新 passport 供前端权限校验使用。
        passport_result = await self._update_passport(
            bot_id=bot_id,
            user_id=user_id,
            owner_id=entity_id,
            synced_mcps=active_mcps,
            engine_type=effective_engine,
        )
        if not passport_result.get("success"):
            return passport_result

        return {"success": True}

    async def sync_mcp_identity_to_agent_principal(
        self,
        *,
        user_id: str,
        entity_id: str,
        bot_id: str,
        entity_type: str,
        engine_type: str,
        active_mcps: list[dict[str, Any]],
        identity_modes: Mapping[str, object],
    ) -> dict[str, Any]:
        """Replace Agent Principal MCP identity metadata without device sync."""
        del entity_id, entity_type, engine_type
        try:
            mcp_items = passport_mcp_items_from_entries(
                active_mcps,
                identity_modes=identity_modes,
            )
            # 当前 Passport MCP 参数不含 token；保留完整条目以定位 TCAuth 前置校验失败值。
            logger.info(
                "[MCPSyncService] Passport update request: "
                "operation=caller_mcp_identity_sync, bot_id=%s, user_id=%s, "
                "mcp_items=%s",
                bot_id,
                user_id,
                mcp_items,
            )
            self.passport_update.update_mcp_identity_to_agent_principal(
                bot_id=bot_id,
                user_id=user_id,
                mcp_items=mcp_items,
            )
        except Exception as exc:
            logger.warning(
                "caller_agent_principal_sync_failed bot_id=%s error_type=%s",
                bot_id,
                type(exc).__name__,
            )
            return {"success": False, "error": "Agent Principal update failed"}

        logger.info(
            "caller_agent_principal_sync_succeeded bot_id=%s mcp_count=%s",
            bot_id,
            len(mcp_items),
        )
        return {"success": True}

    async def sync_mcp_detail_to_all_bots(
        self,
        *,
        user_id: str,
        server_code: str,
        mcp_data: dict[str, Any],
        entity_id: str,
        entity_type: str,
        api_key: Optional[str] = None,
        custom_headers: Optional[dict[str, str]] = None,
        endpoint_env: Optional[str] = None,
        transport_protocol: Optional[str] = None,
        target_bot_ids: list[str] | None = None,
        target_bot_owners: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Project one persisted user config to its effective consumers."""
        control_plane_selected = target_bot_ids is not None
        if target_bot_ids is None:
            bot_ids: list[str] = []
            try:
                page = 1
                page_size = 100
                total = 0
                seen: set[str] = set()
                while True:
                    before = len(bot_ids)
                    total, bots = self.bot_repository.list_by_entity(
                        entity_id=entity_id,
                        entity_type=entity_type,
                        page=page,
                        page_size=page_size,
                    )
                    for bot in bots:
                        bot_id = bot.get("bot_id")
                        if bot_id and bot_id not in seen:
                            seen.add(bot_id)
                            bot_ids.append(bot_id)
                    if not bots or len(bot_ids) >= total or len(bot_ids) == before:
                        break
                    page += 1
                logger.info(
                    "[MCPSyncService] 查询实体 bot: entity=%s type=%s total=%s",
                    entity_id, entity_type, total,
                )
            except Exception as e:
                logger.error("[MCPSyncService] 查询 bot 列表失败: %s", e)
                return {
                    "success": False,
                    "sync_results": [],
                    "sync_summary": _sync_summary([]),
                    "error": "查询 bot 列表失败，无法完成 MCP 配置同步",
                }
        else:
            bot_ids = list(dict.fromkeys(
                bot_id for bot_id in target_bot_ids if isinstance(bot_id, str) and bot_id
            ))
            logger.info(
                "[MCPSyncService] 控制面选中 MCP 消费者: entity=%s type=%s server_code=%s total=%s",
                entity_id, entity_type, server_code, len(bot_ids),
            )

        if not bot_ids:
            logger.info("[MCPSyncService] 未找到 MCP 消费者，无需同步")
            return {
                "success": True,
                "sync_results": [],
                "sync_summary": _sync_summary([]),
                "error": None,
            }

        semaphore = asyncio.Semaphore(MCP_CONFIG_FANOUT_LIMIT)

        async def _sync_one(bot_id: str) -> dict[str, Any]:
            bot_owner_id = (target_bot_owners or {}).get(bot_id, user_id)
            async with semaphore:
                try:
                    if control_plane_selected:
                        resource_bot = await asyncio.to_thread(
                            BotAddressResolver(self.bot_repository).resolve_current_owner,
                            bot_id=bot_id, owner_id=bot_owner_id,
                        )
                    else:
                        resource_bot = await asyncio.to_thread(
                            resolve_detail_bot, self.bot_repository, bot_id=bot_id,
                            entity_id=entity_id, legacy_owner_id=bot_owner_id,
                        )
                    resource_owner_id = resource_bot.entity_id
                    ctx = await asyncio.to_thread(
                        resolve_detail_device, self._resolver_provider(), resource_bot, entity_id
                    )
                except (DeviceNotBoundError, UnknownProviderError) as exc:
                    logger.warning("[MCPSyncService] 跳过 bot=%s: 缺少连接信息", bot_id)
                    return {
                        "bot_id": bot_id,
                        "synced": False,
                        "reason": "缺少设备连接信息",
                        "error": str(exc),
                    }
                except DeviceOfflineError as exc:
                    return offline_bot_sync_result(bot_id, exc)
                except Exception as exc:
                    return {"bot_id": bot_id, "synced": False, "error": str(exc)}
                try:
                    plugin = self._device_sync_dispatcher_provider().dispatch(ctx)
                    effective_engine_type = ctx.conn_info.get("engine_type")
                    has_mcp = await asyncio.to_thread(plugin.has_mcp, server_code)
                    if not has_mcp and control_plane_selected:
                        logger.warning(
                            "[MCPSyncService] bot=%s MCP=%s 运行态漂移，开始全量收敛",
                            bot_id, server_code,
                        )
                        recovery_entity_type = str(resource_bot.bot["entity_type"])
                        scope = await self.refresh_mcp_scope(
                            user_id=bot_owner_id, entity_id=resource_owner_id, bot_id=bot_id,
                            entity_type=recovery_entity_type, engine_type=effective_engine_type,
                        )
                        details = await self.sync_mcp_details(
                            user_id=bot_owner_id, entity_id=resource_owner_id, bot_id=bot_id,
                            entity_type=recovery_entity_type, engine_type=effective_engine_type,
                            active_only=True,
                        ) if scope.get("success") else None
                        target_synced = await self._sync_mcp_detail(
                            plugin=plugin,
                            user_id=user_id,
                            resource_entity_id=resource_owner_id,
                            bot_id=bot_id,
                            mcp_data=mcp_data,
                            api_key=api_key,
                            custom_headers=custom_headers,
                            endpoint_env=endpoint_env,
                            transport_protocol=transport_protocol,
                            engine_type=effective_engine_type,
                        ) if details and details.get("success") else False
                        recovered = bool(
                            scope.get("success") and details and details.get("success")
                            and target_synced
                        )
                        return {
                            "bot_id": bot_id,
                            "synced": recovered,
                            "reason": "RUNTIME_DRIFT",
                            "error": None if recovered else (
                                (details or scope).get("error", "运行态全量收敛失败")
                            ),
                        }
                    if not has_mcp:
                        return {
                            "bot_id": bot_id,
                            "synced": False,
                            "reason": "设备上未找到该 MCP",
                        }

                    logger.info("[MCPSyncService] 正在同步 MCP %s 到 bot=%s", server_code, bot_id)

                    sync_success = await self._sync_mcp_detail(
                        plugin=plugin,
                        user_id=user_id,
                        resource_entity_id=resource_owner_id,
                        bot_id=bot_id,
                        mcp_data=mcp_data,
                        api_key=api_key,
                        custom_headers=custom_headers,
                        endpoint_env=endpoint_env,
                        transport_protocol=transport_protocol,
                        engine_type=effective_engine_type,
                    )

                    if sync_success:
                        logger.info("[MCPSyncService] bot=%s 同步成功", bot_id)
                    else:
                        logger.error("[MCPSyncService] bot=%s 同步失败", bot_id)

                    return {
                        "bot_id": bot_id,
                        "synced": sync_success,
                        "error": None if sync_success else "设备同步返回失败",
                    }
                except SkillSetControlPlaneConflictError as exc:
                    logger.warning("[MCPSyncService] projection conflict bot_id=%s code=%s", bot_id, exc.detail)
                    item = {"bot_id": bot_id, "synced": False, "reason": exc.detail}
                    if exc.conflict_context is not None:
                        item["conflict_context"] = exc.conflict_context.to_dict()
                    return item
                except DeviceOfflineError as exc:
                    return offline_bot_sync_result(bot_id, exc)
                except Exception as e:
                    # A payload-prep delivery failure (e.g. MISSING_ENDPOINT —
                    # the MCP Center has no usable endpoint for the target env)
                    # is a steady-state config skip, not a runtime fault; treat
                    # it like a offline device and warn instead of ERROR so it
                    # does not pollute the CDO ONLINE_ERROR alert channel.
                    if is_payload_prep_delivery_failure(e):
                        logger.warning(
                            "[MCPSyncService] 跳过 bot=%s MCP 同步: error=%s "
                            "(no usable endpoint; check MCP Center config)",
                            bot_id, format_safe_mcp_error_digest(e),
                        )
                    else:
                        logger.error(
                            "[MCPSyncService] 同步到 bot=%s 异常: %s",
                            bot_id, format_safe_mcp_error_digest(e),
                        )
                    return {"bot_id": bot_id, "synced": False, "error": str(e)}

        sync_results = list(await asyncio.gather(*(_sync_one(bot_id) for bot_id in bot_ids)))
        return {
            "success": True,
            "sync_results": sync_results,
            "sync_summary": _sync_summary(sync_results),
            "error": None,
        }

    async def _declare_mcp_scope(
        self,
        bot_id: str,
        user_id: str,
        entity_id: str,
        entity_type: str,
        engine_type: str,
    ) -> dict[str, Any]:
        """向设备声明允许访问的 MCP 白名单（filter-servers）。

        即使 active_mcps 为空也会调用，防止设备残留旧白名单。

        Returns:
            ``{"success": bool, "error": str|None}`` 格式的结果字典。
        """
        _bot = bot_id or "unknown"
        # 用 entity_id 取 per-bot 投递插件：compose 按 entity 收集 bot 配置，与本方法
        # collect_bot_active_mcps 的 entity 口径一致。teclaw 的白名单(filter-servers)
        # 已含在整产物里，sync_all_mcp_servers 内部重组并投递整份 artifact 即可；
        # arca/baas 走 filter-servers 声明——由插件按容器类型决定。
        try:
            ctx = self._resolver_provider().resolve_for_bot(bot_id, entity_id)
        except (DeviceNotBoundError, UnknownProviderError):
            error = f"bot={_bot} 缺少设备连接信息，无法声明 MCP 白名单"
            logger.error("[MCPSyncService] %s", error)
            return {"success": False, "error": error}
        plugin = self._device_sync_dispatcher_provider().dispatch(ctx)

        active_mcps = self.mcp_provider.collect_bot_active_mcps(
            entity_id=entity_id,
            bot_id=bot_id,
            user_id=user_id,
            entity_type=entity_type,
            engine_type=engine_type,
        )
        mcp_codes_list = [
            (m.get("server_code") or m.get("serverCode"))
            for m in active_mcps
            if m.get("server_code") or m.get("serverCode")
        ]

        logger.info(
            "[MCPSyncService] 向 bot=%s 声明 MCP 白名单 (%s 个), codes=%s, "
            "entity_id=%s, user_id=%s",
            bot_id, len(active_mcps), mcp_codes_list, entity_id, user_id,
        )

        ok = await asyncio.to_thread(plugin.sync_all_mcp_servers, active_mcps)
        if not ok:
            error = f"向 bot={_bot} 声明 MCP 白名单失败"
            logger.error("[MCPSyncService] %s, codes=%s", error, mcp_codes_list)
            return {"success": False, "error": error}

        return {"success": True}

    async def _sync_mcp_details(
        self,
        bot_id: str,
        user_id: str,
        entity_id: str,
        entity_type: str,
        engine_type: str,
        active_only: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """推送 MCP 完整配置到设备。

        Args:
            active_only: 为 True 时只推送当前**激活** skill sets 中的 MCP；
                为 False 时推送该 bot 关联的**全部** MCP（含 inactive）。

        返回 (successes, failures)。
        不重试——per-bot ``DeviceSync`` 的 MCP 投递内部已处理 HTTP 重试。
        """
        # 1. 取 per-bot DeviceSync；无可投递设备时抛异常，阻断整个详情同步流程。
        #    用 entity_id（与下方 collect_bot_*mcps 的 entity 口径一致）。
        #    arca/baas 逐条 sync_single_mcp；teclaw 的 sync_single_mcp 重组并投递整产物
        #    （逐条调用会重复投递同一整产物，幂等但冗余——可接受；_declare_mcp_scope 已覆盖
        #    空列表场景的 teclaw 投递）。
        _bot = bot_id or "unknown"
        try:
            ctx = self._resolver_provider().resolve_for_bot(bot_id, entity_id)
        except (DeviceNotBoundError, UnknownProviderError) as e:
            logger.error(
                "[MCPSyncService] bot=%s 无连接信息，无法推送 MCP 详情: %s",
                _bot, e,
            )
            raise RuntimeError(
                f"bot={_bot} 缺少设备连接信息，无法推送 MCP 配置"
            )
        plugin = self._device_sync_dispatcher_provider().dispatch(ctx)

        # 2. 收集 MCP：active_only 时只取激活 skill sets + 默认 MCP。
        if active_only:
            all_mcps = self.mcp_provider.collect_bot_active_mcps(
                entity_id=entity_id,
                bot_id=bot_id,
                user_id=user_id,
                entity_type=entity_type,
                engine_type=engine_type,
            )
        else:
            all_mcps = self.mcp_provider.collect_bot_mcps(
                entity_id=entity_id,
                bot_id=bot_id,
                user_id=user_id,
                entity_type=entity_type,
                engine_type=engine_type,
            )
        self._enrich_from_mcp_center(all_mcps)

        mcp_codes_list = [c for c in map(server_code_of, all_mcps) if c]
        logger.info(
            "[MCPSyncService] 正在推送 %s 个 MCP 详情到 bot=%s, codes=%s, "
            "entity_id=%s, user_id=%s",
            len(all_mcps), bot_id, mcp_codes_list, entity_id, user_id,
        )

        # 3. 并发推送并归类结果——限流与异常兜底见 ``fan_out_mcp_details``。
        successes, failures = await fan_out_mcp_details(
            mcps=all_mcps,
            push_one=lambda mcp: self._sync_mcp_detail(
                plugin=plugin,
                user_id=user_id,
                resource_entity_id=entity_id,
                bot_id=bot_id,
                mcp_data=mcp,
                engine_type=engine_type,
            ),
            concurrency=_COLLECTED_DETAIL_CONCURRENCY,
            bot_id=bot_id,
        )

        success_codes = [server_code_of(m) for m in successes]
        failed_codes = [server_code_of(m) for m in failures]
        logger.info(
            "[MCPSyncService] 详情同步完成: 成功 %s, 失败 %s, success_codes=%s, failed_codes=%s, "
            "bot_id=%s, entity_id=%s, user_id=%s",
            len(successes), len(failures), success_codes, failed_codes,
            bot_id, entity_id, user_id,
        )

        return successes, failures

    async def _sync_mcp_detail(
        self,
        *,
        plugin: DeviceSync,
        user_id: str,
        resource_entity_id: str,
        bot_id: str,
        mcp_data: dict[str, Any],
        api_key: Optional[str] = None,
        custom_headers: Optional[dict[str, str]] = None,
        endpoint_env: Optional[str] = None,
        transport_protocol: Optional[str] = None,
        engine_type: Optional[str] = None,
        scoped_config_projection: bool = False,
        report_delivery_outcome: bool = False,
    ) -> bool:
        """Delegate one payload to the shared delivery seam."""
        return await deliver_mcp_detail(
            config_service=self.mcp_config_service, plugin=plugin, user_id=user_id,
            resource_entity_id=resource_entity_id, bot_id=bot_id, mcp_data=mcp_data, api_key=api_key,
            custom_headers=custom_headers, endpoint_env=endpoint_env,
            transport_protocol=transport_protocol, engine_type=engine_type,
            scoped_config_projection=scoped_config_projection,
            report_delivery_outcome=report_delivery_outcome,
        )

    def _enrich_from_mcp_center(self, mcps: list[dict[str, Any]]) -> None:
        """用 MCP Center 的元数据补全 MCP 列表。

        BotMCPProvider 返回的 MCP 通常只有 server_code、name 等少量字段；
        推送到设备时需要 endpoint、transportProtocol、tools 等完整信息，
        因此需要再到 MCP Center 查一次详情做补全。
        """
        server_codes = [m.get("server_code") for m in mcps if m.get("server_code")]
        if not server_codes:
            return
        logger.info(
            "[MCPSyncService] 从 MCP Center 拉取 %s 个 MCP 的完整数据",
            len(server_codes),
        )
        # page_size 至少取 20，防止 MCP Center 接口对过小的 page_size 有特殊处理。
        result = self.mcp_center.get_mcp_list(
            page_num=1,
            page_size=max(len(server_codes), 20),
            server_codes=server_codes,
        )
        if result.get("success"):
            mcp_map = {
                m.get("serverCode"): m
                for m in result.get("data", [])
                if m.get("serverCode")
            }
            logger.info(
                "[MCPSyncService] 从 MCP Center 获取到 %s 个 MCP 详情",
                len(mcp_map),
            )
            for mcp in mcps:
                code = mcp.get("server_code")
                if code and code in mcp_map:
                    mcp.update(mcp_map[code])
        else:
            logger.warning(
                "[MCPSyncService] 从 MCP Center 拉取 MCP 详情失败: %s",
                result.get("message"),
            )

    async def _update_passport(
        self,
        bot_id: str,
        user_id: str,
        owner_id: str,
        synced_mcps: list[dict[str, Any]],
        engine_type: Optional[str] = None,
    ) -> dict[str, Any]:
        """更新完整 MCP scope；身份或 bot 元数据不可读取时中止覆盖。"""
        return await asyncio.to_thread(
            update_mcp_passport_scope,
            passport_plugin=self.passport_update,
            bot_repository=self.bot_repository,
            caller_identity_repository=self.caller_identity_repository,
            bot_id=bot_id,
            user_id=user_id,
            owner_id=owner_id,
            synced_mcps=synced_mcps,
            engine_type=engine_type,
            scope_builder=build_passport_resource_scope,
            employee_service_provider=self._employee_service_provider,
        )
