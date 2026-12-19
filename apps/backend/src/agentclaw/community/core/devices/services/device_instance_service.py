"""多实例：实例列表 + 容器信息 + 健康四态（frontend-api-contract §1）。

从 ``device_service_router`` 抽出的一个内聚关注点：bot_id/binding_id 双入口
解析到同一 ``bot_uuid``，调 BaaS 查设备列表，逐条合成健康四态。

- 健康四态由 BaaS ``status`` + ``health`` 合成（§0.5），不落 BaaS 侧。
- bot_id 入口经 ``ext.binding.online`` 解析运行态 binding_id。
- engine_type 走运行态 binding 的 ``device_props.bolt_id`` → ``active_engine``。
"""
from __future__ import annotations

import json
from collections.abc import Callable
from time import perf_counter
from typing import Any

from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import (
    CollaboratorServiceProtocol, PermissionLevel,
)

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.devices.errors import (
    DeviceServiceError,
    InvalidDeviceStatusError,
)
from agentclaw.community.core.devices.models import DeviceBindingStatus, OperatorContext
from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
from agentclaw.community.plugin_api.eval_env import DYNAMIC_ENV_TAG_KEY
from agentclaw.community.core.devices.services.device_service import (
    BAAS_DEVICE_PROVIDER,
    DeviceService,
)
from agentclaw.community.core.service_bot.services.deploy.provider_resolver import (
    TECLAW_DEVICE_PROVIDER,
)
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.log import get_logger
from agentclaw.community.utils import env_utils


logger = get_logger()

_DEFAULT_ENGINE_TYPE = "openclaw"
_RUNTIME_DEVICE_PROVIDERS = {BAAS_DEVICE_PROVIDER, TECLAW_DEVICE_PROVIDER}


class BotPublishNotFoundError(RuntimeError):
    """bot_id 无 success 发布单或 ext.binding.online 缺失。"""


class BotOnlinePublicationNotFoundError(BotPublishNotFoundError):
    """Bot has no successful online publication; not a binding/provider failure."""


class BindingNotFoundError(RuntimeError):
    """binding_id 无效或不支持实例查询。"""


class EvalBindingNotFoundError(RuntimeError):
    """bot_id + default_tag 找不到匹配的评测沙箱 binding。"""


class InstanceHealthStatus:
    """健康四态，映射 BaaS status + health → 前端展示用枚举串（英文，前端做文案映射）。"""

    RESTARTING = "RESTARTING"
    ACTIVE = "ACTIVE"
    ABNORMAL = "ABNORMAL"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_baas_fields(cls, status: str | None, health: str | None) -> str:
        """合成健康四态（frontend-api-contract §0.5）。

        status ∈ {PENDING,UPDATING} → RESTARTING
        否则 health=="true"        → ACTIVE
        否则 health=="false"       → ABNORMAL
        否则(health 缺失/降级)      → UNKNOWN
        """
        if status and status.upper() in ("PENDING", "UPDATING"):
            return cls.RESTARTING
        if health == "true":
            return cls.ACTIVE
        if health == "false":
            return cls.ABNORMAL
        return cls.UNKNOWN


class DeviceInstanceService:
    """双入口实例列表逻辑（无路由/分发，纯多实例读取）。

    由 ``DeviceServiceRouter`` 持有并委托。依赖同一份 binding 仓库与
    provider 字典，另加 publish/bot 仓库用于入口解析与 engine_type。
    """

    def __init__(
        self,
        *,
        repository: DeviceBindingRepository,
        providers: dict[str, DeviceService],
        publish_repo: BotPublishRepositoryProtocol | None,
        bot_repo: BotRepository | None,
        collaborator_service_factory: Callable[[], CollaboratorServiceProtocol | None] | None = None,
    ) -> None:
        self._repo = repository
        self._providers = providers
        self._publish_repo = publish_repo
        self._bot_repo = bot_repo
        self._collaborator_service_factory = collaborator_service_factory

    # ── 入口解析 ────────────────────────────────────────────────

    def _resolve_binding_id_by_bot_id(
        self, bot_id: str, *, traffic_key: str | None = None
    ) -> int:
        """从 bot_id 解析运行态 binding_id（``ext.binding.online``）。

        查该 bot 最新一条 status=success 的发布单，取
        ``json.loads(ext)["binding"]["online"]``（int）= 运行态 binding_id。

        Raises:
            BotPublishNotFoundError: 无 success 发布单 / ext 缺失 / binding.online 缺失
        """
        if self._publish_repo is None:
            raise BotPublishNotFoundError(
                f"BotPublishRepository not available; cannot resolve bot_id={bot_id}"
            )

        env = env_utils.get_current_env()
        record = self._publish_repo.get_latest_success_by_source_bot_id(bot_id, env)
        if record is None:
            raise BotOnlinePublicationNotFoundError(
                f"No success publish record found for bot_id={bot_id}, env={env}"
            )

        # BotPublishRecord.ext 已由 to_record() 解析为 dict；防御性兼容 str。
        ext = record.ext or {}
        if isinstance(ext, str):
            try:
                ext = json.loads(ext)
            except (json.JSONDecodeError, TypeError):
                raise BotPublishNotFoundError(
                    f"Failed to parse ext for publish_id={record.id}, bot_id={bot_id}"
                ) from None

        online_binding_id = (ext.get("binding") or {}).get("online")
        if not online_binding_id:
            raise BotPublishNotFoundError(
                f"ext.binding.online not found for publish_id={record.id}, bot_id={bot_id}"
            )

        # A lossless release keeps the previous version's binding alive and
        # records both bindings in this record's ext.  ``traffic_key`` is the
        # conversation identity: it makes the percentage cohort stable per
        # session and lets the router pin a session to its version; reads without
        # a key (administrative) keep the record's own (new) online binding.
        from agentclaw.community.core.service_bot.services.lossless_release_routing import (
            needs_session_pin,
            persist_session_affinity,
            select_routed_binding,
        )

        routed_binding_id = select_routed_binding(ext, traffic_key=traffic_key)
        if routed_binding_id:
            online_binding_id = routed_binding_id
            if needs_session_pin(ext, traffic_key):
                # Freeze the version this session first connected to while the
                # release is switching, so a credential refresh / reconnect does
                # not re-bucket the session onto the other version.  Routing is
                # a read path: a failed pin only loses the affinity, never the
                # connection.
                try:
                    persist_session_affinity(
                        self._publish_repo, record.id, traffic_key
                    )
                except Exception:
                    logger.exception(
                        "[_resolve_binding_id_by_bot_id] lossless session affinity "
                        "pin failed for publish_id=%s; routing answer kept",
                        record.id,
                    )
            logger.info(
                f"[_resolve_binding_id_by_bot_id] lossless routing: "
                f"bot_id={bot_id} traffic_key={traffic_key} -> "
                f"binding_id={online_binding_id}"
            )

        logger.info(
            f"[_resolve_binding_id_by_bot_id] bot_id={bot_id} -> "
            f"binding_id={online_binding_id} (publish_id={record.id})"
        )
        return int(online_binding_id)

    def _resolve_eval_binding_id(
        self, *, bot_id: str, default_tag: str,
    ) -> int:
        """从 bot_id + default_tag 解析评测沙箱 binding_id。

        通过 bot_repo 获取生产 bot 的 entity 信息，列出该 entity 的
        所有活跃 binding，在 ``device_props`` 中按
        ``AGENTCLAW_DEFAULT_TAG + bot_id + default_tag`` 精确匹配。
        无精确匹配时回退到第一个包含 AGENTCLAW_DEFAULT_TAG 的 binding。

        Raises:
            EvalBindingNotFoundError: 找不到匹配的评测沙箱 binding
        """
        _DEFAULT_ENV_TAG_KEY = DYNAMIC_ENV_TAG_KEY
        env = env_utils.get_current_env()

        # 步骤 1：获取 bot 信息以拿到 entity_id / owner_id
        if self._bot_repo is None:
            raise EvalBindingNotFoundError(
                f"BotRepository not available; cannot resolve eval binding for bot_id={bot_id}"
            )
        bot = self._bot_repo.get_by_id(bot_id)
        if not bot:
            raise EvalBindingNotFoundError(
                f"Bot not found: bot_id={bot_id}"
            )

        entity_id = bot.get("entity_id", "")
        owner_id = bot.get("owner_id", entity_id)
        query_ids = {owner_id}
        if entity_id and entity_id != owner_id:
            query_ids.add(entity_id)

        # 步骤 2：遍历所有 binding，匹配 AGENTCLAW_DEFAULT_TAG + bot_id
        all_bindings: list[DeviceBindingRecord] = []
        seen_ids: set[int] = set()
        for qid in query_ids:
            try:
                _page_size = 200
                _page = 1
                while True:
                    _total, _rows = self._repo.list_bindings(
                        env=env,
                        entity_id=qid,
                        entity_type=None,
                        status=None,
                        page=_page,
                        page_size=_page_size,
                    )
                    for b in _rows:
                        if b.status == "RELEASED":
                            continue
                        if b.id not in seen_ids:
                            all_bindings.append(b)
                            seen_ids.add(b.id)
                    if _page * _page_size >= _total:
                        break
                    _page += 1
            except Exception as e:
                logger.warning(
                    f"[_resolve_eval_binding_id] query entity_id={qid} failed: {e}"
                )

        # 步骤 3：按 AGENTCLAW_DEFAULT_TAG 过滤
        matched = []
        fallback = []
        for b in all_bindings:
            device_props = b.device_props or {}
            tag_value = device_props.get(_DEFAULT_ENV_TAG_KEY, "")
            if not tag_value:
                continue
            # bot_id 过滤
            if "bot_id" in device_props and device_props["bot_id"] != bot_id:
                continue
            if tag_value == default_tag:
                matched.append(b)
            else:
                fallback.append(b)

        # 精确匹配优先；无精确匹配时回退第一个
        result_bindings = matched if matched else fallback
        if not result_bindings:
            raise EvalBindingNotFoundError(
                f"No eval binding found for bot_id={bot_id}, default_tag={default_tag}, env={env}"
            )

        binding = result_bindings[0]
        logger.info(
            f"[_resolve_eval_binding_id] bot_id={bot_id}, default_tag={default_tag} "
            f"-> binding_id={binding.id}"
        )
        return binding.id

    def _validate_binding_for_instances(
        self, binding_id: int
    ) -> tuple[DeviceBindingRecord, str]:
        """校验 binding 有效性并返回 ``(record, bot_uuid)``。

        校验：存在 / device_provider=baas / status=ACTIVE / 同环境。

        Raises:
            BindingNotFoundError: 校验不通过
        """
        record = self._repo.get_by_id(binding_id)
        if record is None:
            raise BindingNotFoundError(f"Binding not found: binding_id={binding_id}")

        if record.device_provider != BAAS_DEVICE_PROVIDER:
            raise BindingNotFoundError(
                f"Binding {binding_id} is not baas provider: "
                f"provider={record.device_provider}"
            )

        env = env_utils.get_current_env()
        if record.env != env:
            raise BindingNotFoundError(
                f"Binding {binding_id} env mismatch: "
                f"binding.env={record.env}, current_env={env}"
            )

        # 运行态服务 BOT 的 binding 由发布成功置为 ACTIVE。实例的
        # PENDING/UPDATING 是 BaaS 实例级状态，不改 binding 记录状态。
        if record.status != DeviceBindingStatus.ACTIVE.value:
            raise BindingNotFoundError(
                f"Binding {binding_id} is not active: status={record.status}"
            )

        bot_uuid = record.device_id
        if not bot_uuid:
            raise BindingNotFoundError(
                f"Binding {binding_id} has no device_id (bot_uuid)"
            )

        return record, bot_uuid

    def _get_baas_service(self):
        """从 baas provider 拿到底层 BaasService 实例（无则 None）。"""
        baas_provider = self._providers.get(BAAS_DEVICE_PROVIDER)
        if baas_provider is None:
            return None
        # BaasDeviceService 持有 _baas_service。
        return getattr(baas_provider, "_baas_service", None)

    def _resolve_engine_type(self, record: DeviceBindingRecord) -> str:
        """由运行态 binding 的 ``device_props.bolt_id`` 解析 ``active_engine``。

        bolt_id(= ac_bots.bot_id) 由发布成功回写 binding.device_props。
        **不用** ``get_by_binding_id``：ac_bots.binding_id 存的是草稿 binding，
        运行态查不到。解析失败/缺失一律兜底 ``openclaw``。
        """
        engine_type = _DEFAULT_ENGINE_TYPE
        if self._bot_repo is None:
            return engine_type
        try:
            bolt_id = (record.device_props or {}).get("bolt_id")
            if bolt_id:
                bot = self._bot_repo.get_by_id(bolt_id)
                if bot and bot.get("active_engine"):
                    engine_type = bot["active_engine"]
        except Exception:
            logger.warning(
                "[_resolve_engine_type] Failed to resolve active_engine for "
                "binding device_props=%s, falling back to openclaw",
                getattr(record, "device_props", None),
            )
        return engine_type

    # ── 公开入口 ────────────────────────────────────────────────

    def get_instances(
        self,
        *,
        binding_id: int,
        health_check: bool = False,
    ) -> dict[str, Any]:
        """实例列表 + 容器信息 + 健康四态（binding_id 入口）。

        校验 binding → bot_uuid + engine_type → 调 BaaS 查设备列表 →
        逐条合成 health_status，透传 BaaS 原始 6 字段。

        Raises:
            BindingNotFoundError: binding 校验不通过
            DeviceServiceError: BaasService 不可用
        """
        record, bot_uuid = self._validate_binding_for_instances(binding_id)
        engine_type = self._resolve_engine_type(record)

        baas_service = self._get_baas_service()
        if baas_service is None:
            raise DeviceServiceError("BaasService not available for instances query")

        detail = baas_service.get_bot(
            bot_uuid, health_check=health_check, engine_type=engine_type
        )
        devices_raw = detail.get("devices", []) or []

        devices: list[dict[str, Any]] = []
        for d in devices_raw:
            health_status = InstanceHealthStatus.from_baas_fields(
                d.get("status"), d.get("health")
            )
            devices.append(
                {
                    # BaaS devices[] 原始 6 字段全量透传
                    "device_uuid": d.get("device_uuid", ""),
                    "status": d.get("status"),
                    "health": d.get("health"),
                    "provider_type": d.get("provider_type"),
                    "provider_device_id": d.get("provider_device_id"),
                    "gmt_create": d.get("gmt_create"),
                    # backend 合成/补充字段
                    "health_status": health_status,
                    "engine_type": engine_type,
                    "bot_uuid": bot_uuid,
                }
            )

        return {"bot_uuid": bot_uuid, "devices": devices}

    def list_devices_by_runtime_binding(
        self,
        *,
        binding_id: int,
        timeout: float | None = None,
    ) -> list[str]:
        """返回 BaaS 或 Teclaw 运行态 binding 下的 device_uuid 列表。

        校验 binding 与运行环境后取得 bot_uuid，再查询该 Bot 的运行设备。

        Raises:
            BindingNotFoundError: binding 不存在、状态不可用或 provider 不支持
            DeviceServiceError: BaasService 不可用
        """
        record = self._repo.get_by_id(binding_id)
        if record is None:
            raise BindingNotFoundError(f"Binding not found: binding_id={binding_id}")
        if record.device_provider not in _RUNTIME_DEVICE_PROVIDERS:
            raise BindingNotFoundError(
                f"Binding {binding_id} does not support runtime device query: "
                f"provider={record.device_provider}"
            )

        env = env_utils.get_current_env()
        if record.env != env:
            raise BindingNotFoundError(
                f"Binding {binding_id} env mismatch: "
                f"binding.env={record.env}, current_env={env}"
            )
        if record.status != DeviceBindingStatus.ACTIVE.value:
            raise BindingNotFoundError(
                f"Binding {binding_id} is not active: status={record.status}"
            )

        bot_uuid = record.device_id
        if not bot_uuid:
            raise BindingNotFoundError(
                f"Binding {binding_id} has no device_id (bot_uuid)"
            )

        baas_service = self._get_baas_service()
        if baas_service is None:
            raise DeviceServiceError(
                "BaasService not available for runtime device query"
            )

        if timeout is None:
            devices_raw = baas_service.list_devices_by_bot_uuid(bot_uuid)
        else:
            devices_raw = baas_service.list_devices_by_bot_uuid(
                bot_uuid,
                timeout=timeout,
            )

        devices: list[str] = []
        for d in devices_raw or []:
            device_uuid = d.get("device_uuid")
            if device_uuid:
                devices.append(str(device_uuid))

        return devices

    def get_instances_by_bot(
        self,
        *,
        bot_id: str,
        health_check: bool = False,
    ) -> dict[str, Any]:
        """实例列表 + 容器信息 + 健康四态（bot_id 入口，对话页下拉）。

        内部经 ``ext.binding.online`` 解析 binding_id，再复用 get_instances。

        Raises:
            BotPublishNotFoundError: bot_id 无 success 发布单 / ext.binding.online 缺失
            BindingNotFoundError: 解析出的 binding 校验不通过
        """
        binding_id = self._resolve_binding_id_by_bot_id(bot_id)
        return self.get_instances(binding_id=binding_id, health_check=health_check)

    # ── 实例重启（§2）────────────────────────────────────────────

    def restart_device(
        self,
        *,
        binding_id: int,
        device_uuid: str,
        operator: OperatorContext,
    ) -> dict[str, Any]:
        """指定设备重启（Owner、超级管理员或显式协作者）。

        校验 binding → 重启权限校验 → 取 bot_uuid → 调 PR1 已就绪的
        ``baas_service.restart_devices``（BaaS ``/update-devices``）。

        Args:
            binding_id: 设备绑定主键。
            device_uuid: 要重启的实例 uuid（来自实例列表 §1）。
            operator: 操作者上下文；保留真实调用者用于授权与下游审计。

        Returns:
            ``{"publish_id": int}``：BaaS 发布工作流 ID。

        Raises:
            BindingNotFoundError: binding 校验不通过。
            InvalidDeviceStatusError: operator 无重启权限。
            DeviceServiceError: BaasService 不可用。
        """
        started = perf_counter()
        fields = "system=backend operation=restart_device binding_id=%s device_uuid=%s actor_id=%s"
        context = (binding_id, device_uuid, operator.staff_id)
        logger.info("device.restart.request " + fields, *context)
        try:
            record, bot_uuid = self._validate_binding_for_instances(binding_id)
            self._check_restart_permission(record, operator)
            baas_service = self._get_baas_service()
            if baas_service is None:
                raise DeviceServiceError("BaasService not available for device restart")

            # Correlation only; BaaS does not use request_id for deduplication.
            request_id = f"restart_dev_b{binding_id}_{device_uuid}"
            data = baas_service.restart_devices(
                bot_uuid,
                device_uuids=[device_uuid],
                operator=operator.staff_id,
                request_id=request_id,
            )
        except Exception as exc:
            logger.warning(
                "device.restart.failed " + fields + " error_type=%s elapsed_ms=%.2f",
                *context, type(exc).__name__, (perf_counter() - started) * 1000,
            )
            raise
        logger.info(
            "device.restart.success " + fields + " publish_id=%s elapsed_ms=%.2f",
            *context, data.get("publish_id"), (perf_counter() - started) * 1000,
        )
        return {"publish_id": data.get("publish_id")}

    def _check_restart_permission(
        self, record: DeviceBindingRecord, operator: OperatorContext,
    ) -> None:
        # COSEC: only Owner, configured super admin or explicit target-Bot editor.
        bolt_id = (record.device_props or {}).get("bolt_id")
        bot = (
            self._bot_repo.get_by_id_and_entity(bolt_id, record.entity_id)
            if self._bot_repo is not None and bolt_id else None
        )
        current_owner_id = (bot or {}).get("owner_id") or record.entity_id
        if current_owner_id == operator.staff_id:
            logger.info("device.restart.authorized binding_id=%s actor_id=%s role=owner", record.id, operator.staff_id)
            return
        if operator.staff_id in admin_scopes.super_admin():
            logger.info("device.restart.authorized binding_id=%s actor_id=%s role=super_admin", record.id, operator.staff_id)
            return
        collaborator_service = (
            self._collaborator_service_factory()
            if self._collaborator_service_factory is not None else None
        )
        if bot and bot.get("bot_id") and bot.get("owner_id") and collaborator_service is not None:
            result = collaborator_service.check_collaborator_permission(
                bot_id=bot["bot_id"], owner_id=bot["owner_id"],
                user_id=operator.staff_id, required_level=PermissionLevel.MEMBER,
                env=record.env, explicit=True,
            )
            if result.get("has_permission") is True:
                logger.info("device.restart.authorized binding_id=%s actor_id=%s role=collaborator", record.id, operator.staff_id)
                return
        raise InvalidDeviceStatusError("仅 Bot 所有者、超级管理员或协作者可重启设备实例")

    def restart_device_by_bot(
        self,
        *,
        bot_id: str,
        device_uuid: str,
        operator: OperatorContext,
    ) -> dict[str, Any]:
        """Resolve the live binding for ``bot_id`` and restart one instance."""
        binding_id = self._resolve_binding_id_by_bot_id(bot_id)
        return self.restart_device(
            binding_id=binding_id,
            device_uuid=device_uuid,
            operator=operator,
        )
