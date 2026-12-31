"""Binding 解析服务 — bot_id → BotBindingInfo。

原 ``_bot_run_utils.resolve_binding / resolve_caller_binding`` 以函数参数逐层
传递 ``BotServicePlugin``；现收敛为 ``BotBindingResolver``：插件经 DI 注入本类，
BotRunner / BotRunRequestExecutor 等外部只依赖本对象做 binding 解析。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from secbaas.community.api.bot_runtime import BotBindingInfo, BotServiceError
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.logger import get_logger
from secbaas.community.spi.bot_service import CallerExecutionCredential

from ._bot_run_utils import (
    CALLER_METADATA_TOKEN_KEY,
    CALLER_METADATA_TYPE_KEY,
    CALLER_METADATA_USER_ID_KEY,
    binding_data_to_info,
    build_caller_binding,
    extract_lifecycle_stage,
    is_caller_mode,
    parse_bot_id,
)
from ._eval_env_headers import eval_env_selector

if TYPE_CHECKING:
    from secbaas.community.spi.bot_service import BotServicePlugin

logger = get_logger("core-bot-run")


class BotBindingResolver:
    """bot_id → BotBindingInfo 解析（runner 入队时与 worker 执行时共用）。

    ``resolve_binding`` 只做正常模式解析（既有发布设备）；caller 模式的
    容器拉起由 :meth:`resolve_caller_binding` 单独承担——仅 runner 的后台
    dispatch 调用（拉起可达分钟级，不在 HTTP 同步链路上等待），worker 侧
    则直接用 queue meta 里的 sandbox_id 组装 binding，不再二次解析。
    """

    def __init__(self, bot_service_plugin: BotServicePlugin) -> None:
        self._bot_service_plugin = bot_service_plugin

    async def resolve_binding(
        self,
        *,
        bot_id: str,
        metadata: dict[str, Any],
        lifecycle_stage: str | None = None,
    ) -> BotBindingInfo | None:
        """按 (bot, owner) + lifecycle_stage 解析既有发布设备；NOT_FOUND 返回 None。

        纯正常模式解析；caller 模式不经过本方法（容器拉起见
        :meth:`resolve_caller_binding`，worker 复用见 queue meta 的
        ``caller_sandbox_id``）。

        lifecycle_stage 显式传入时覆盖 metadata 提取；eval 阶段从
        metadata 顶层提取 ``default_tag`` 透传（按 tag 路由评测 binding），
        其余阶段恒为 None。

        eval 阶段还可通过 metadata 的 ``eval_env_id`` 选择评测环境（校验见
        :func:`eval_env_selector`）；所选环境不存在时返回 None，不回退其他环境。
        """
        stage = lifecycle_stage or extract_lifecycle_stage(metadata)
        default_tag: str | None = None
        if stage == "eval":
            tag = metadata.get("default_tag")
            if tag:
                default_tag = str(tag)
        env_id = eval_env_selector(metadata, stage, default_tag)
        real_bot_id, entity_id = parse_bot_id(bot_id)
        if not real_bot_id:
            return None
        try:
            data = await self._bot_service_plugin.get_binding(
                bot_id=real_bot_id,
                owner_id=entity_id or "",
                stage=stage,
                default_tag=default_tag,
                **({"eval_env_id": env_id} if env_id is not None else {}),
            )
        except PaasError as e:
            if e.code == ErrorCode.NOT_FOUND:
                logger.warning(
                    "[resolve_binding] Bot binding unavailable: bot_id=%s, "
                    "lifecycle_stage=%s, error=%s",
                    bot_id,
                    lifecycle_stage,
                    e,
                )
                return None
            raise
        info = binding_data_to_info(data)
        # 仅带 user_id、不带 caller_token 的请求，只有解析出 binding 后才能依据
        # 引擎类型确认是否命中 caller 实例；TeClaw 没有 caller 运行时。
        if env_id is not None and is_caller_mode(metadata, info):
            raise BotServiceError(
                "Cannot select both a caller instance and an evaluation environment"
            )
        return info

    async def resolve_caller_binding(
        self,
        *,
        bot_id: str,
        metadata: dict[str, Any],
    ) -> BotBindingInfo:
        """caller 模式 binding：依赖 caller-connection 按 (bot_id, owner_id, user_id) 拉起容器。

        与 ``binding_data_to_info``（按 (bot, owner) 解析既有发布设备）不同，caller 模式
        每次现拉容器，用 ``device_provider="caller"`` 标记，使 ``BotServiceSelector`` 路由到
        ``CallerBotService``，并把返回的 sandbox_id 作为连接目标（不参与 device affinity 选设备）。

        凭据分两支（子方法实现）：

        - 有 ``caller_token``：:meth:`_resolve_sandbox_with_credential`——构造
          CallerExecutionCredential（``type`` 校验并 fail closed），拉起就绪后安装
          调用方执行凭据。
        - 只有 ``user_id`` 没有 token：:meth:`_resolve_sandbox_by_status`——先走只读
          状态查询（app-caller-instance/status），仅当已登记且存活才继续拉起
          （不安装凭据）；未登记或未存活直接报错，不触发容器创建。

        拉起含 need_poll 轮询（分钟级），只应由 runner 的后台 dispatch 调用；
        metadata 的统一 caller 凭据（caller_token/type）只存在于内存请求链路，不落库。
        Principal 由 bot_service 插件用共享密钥自签。
        """
        real_bot_id, entity_id = parse_bot_id(bot_id)
        user_id = str(metadata.get(CALLER_METADATA_USER_ID_KEY) or "")
        if not user_id:
            raise PaasError(
                ErrorCode.CONFIG_INVALID,
                f"caller binding requires user_id: bot_id={real_bot_id}",
            )
        credential_value = str(metadata.get(CALLER_METADATA_TOKEN_KEY) or "")
        if credential_value:
            sandbox_id = await self._resolve_sandbox_with_credential(
                metadata=metadata,
                bot_id=real_bot_id,
                owner_id=entity_id,
                user_id=user_id,
                credential_value=credential_value,
            )
        else:
            sandbox_id = await self._resolve_sandbox_by_status(
                bot_id=real_bot_id,
                owner_id=entity_id,
                user_id=user_id,
            )
        return build_caller_binding(bot_id, sandbox_id)

    async def _resolve_sandbox_with_credential(
        self,
        *,
        metadata: dict[str, Any],
        bot_id: str,
        owner_id: str,
        user_id: str,
        credential_value: str,
    ) -> str:
        """带凭据分支：type fail closed，拉起后安装调用方执行凭据。"""
        credential_type = str(metadata.get(CALLER_METADATA_TYPE_KEY) or "")
        if not credential_type:
            raise PaasError(
                ErrorCode.CONFIG_INVALID,
                f"caller binding requires a supported execution credential: "
                f"bot_id={bot_id}",
            )
        credential = CallerExecutionCredential(
            type=credential_type, token=credential_value
        )
        if not (
            credential.is_iam_token or credential.is_agentpass or credential.is_dingtalk
        ):
            raise PaasError(
                ErrorCode.CONFIG_INVALID,
                f"caller binding requires a supported execution credential: "
                f"bot_id={bot_id}",
            )
        # spi 协议在 mypy 下解析为 Any（见 _plugin.py 同类既有告警），显式标注收紧回 str
        sandbox_id: str = await self._bot_service_plugin.get_caller_connection(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=user_id,
            credential=credential,
        )
        logger.info(
            "[resolve_caller_binding] bot_id=%s owner_id=%s user_id=%s "
            "credential_type=%s sandbox_id=%s",
            bot_id,
            owner_id,
            user_id,
            credential_type,
            sandbox_id,
        )
        return sandbox_id

    async def _resolve_sandbox_by_status(
        self,
        *,
        bot_id: str,
        owner_id: str,
        user_id: str,
    ) -> str:
        """user_id-only 分支：只读状态门禁通过才拉起，不安装凭据。

        状态查询要求 ``exists`` 与 ``alive`` 同时为真（登记且存活）；未登记或
        未存活抛 NOT_FOUND，不触发容器创建。凭据安装跳过——实例凭据在先前
        带 token 创建时已安装。
        """
        status = await self._bot_service_plugin.get_caller_instance_status(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=user_id,
        )
        if not (status.exists and status.alive):
            raise PaasError(
                ErrorCode.NOT_FOUND,
                f"no live caller sandbox for user_id={user_id}: "
                f"bot_id={bot_id}, "
                f"exists={status.exists}, alive={status.alive}",
            )
        sandbox_id: str = await self._bot_service_plugin.get_existing_caller_connection(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=user_id,
        )
        logger.info(
            "[resolve_caller_binding] bot_id=%s owner_id=%s user_id=%s sandbox_id=%s",
            bot_id,
            owner_id,
            user_id,
            sandbox_id,
        )
        return sandbox_id
