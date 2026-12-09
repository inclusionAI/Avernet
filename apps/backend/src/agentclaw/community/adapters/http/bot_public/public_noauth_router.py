"""Bot Public Router.

提供 Bot 相关接口：
- GET /api/public/bots/{bot_id}/binding - 获取架构师 bot 绑定详情
- GET /api/public/bots/{bot_id}/appcoding-bots - 获取架构师 bot 关联的 coding bots
- PATCH /api/public/bots/{bot_id}/ext - 更新 bot ext 字段（限制字段）
"""
import json
from typing import Any, Literal, Optional

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel

from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.bot_management.services.bot_service import (
    BotServiceError,
)
from agentclaw.community.core.devices.services.device_context import (
    DeviceNotBoundError,
)
from agentclaw.community.core.engine_runtime.errors import (
    EngineStageNotLiveError,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository, TemplateRepository
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger

logger = get_logger()

router = APIRouter(prefix="/api/public/bots", tags=["bot-public-noauth"])

RuntimeStage = Literal["draft", "verify", "online"]
_SERVICE_BOT_TYPE = "service"


# ==================== Response Models ====================


class ApiResponse(BaseModel):
    """Unified API response format."""
    success: bool
    message: str = "OK"
    error_code: int = 200
    data: Optional[Any] = None


# ==================== Ext Update Configuration ====================

# /ext 接口允许更新的字段白名单
# 只允许更新非敏感的、公開的配置字段
EXT_UPDATE_WHITELIST = {
    # 架构域标识
    "arch_domain",
    "is_domain_bot",
}


def _filter_ext_update(ext_update: dict[str, Any]) -> dict[str, Any]:
    """过滤 ext 更新字段，只允许更新白名单中的字段。

    Args:
        ext_update: 原始更新数据

    Returns:
        过滤后的数据（只包含白名单字段）
    """
    return {k: v for k, v in ext_update.items() if k in EXT_UPDATE_WHITELIST}


# 去除敏感字段
SENSITIVE_FIELDS = frozenset(
    {"iam_token", "token", "device_id", "binding_id"}
)


def _scrub_sensitive(value: Any) -> Any:
    """递归去除敏感字段（含以 JSON 字符串存储的 ext）。"""
    if isinstance(value, dict):
        return {
            k: _scrub_sensitive(v)
            for k, v in value.items()
            if k not in SENSITIVE_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [_scrub_sensitive(item) for item in value]
    if isinstance(value, str):
        stripped = value.lstrip()
        if stripped[:1] in "[{":
            try:
                decoded = json.loads(stripped)
            except (ValueError, TypeError):
                return value
            scrubbed = _scrub_sensitive(decoded)
            if isinstance(scrubbed, (dict, list)):
                try:
                    return json.dumps(scrubbed, ensure_ascii=False)
                except (TypeError, ValueError):
                    return scrubbed
            return value
    return value


def _public_bot_detail(bot: dict[str, Any]) -> dict[str, Any]:
    """构造架构 Bot 公开详情，递归去除 token 等敏感信息。"""
    scrubbed = _scrub_sensitive(bot)
    if not isinstance(scrubbed, dict):
        return {}
    for field in ("device_id", "binding_id"):
        if field in bot:
            scrubbed[field] = bot[field]
    return scrubbed


def _resolve_runtime_binding_id(
    *,
    bot: dict[str, Any],
    stage: RuntimeStage,
    publish_repo: BotPublishRepositoryProtocol,
    binding_repo: DeviceBindingRepository,
) -> int:
    """Resolve the Bot binding that a caller should route to.

    Personal bots have one workspace runtime, stored as ``ac_bots.binding_id``.
    Service bots additionally publish verify/online runtimes; those live only in
    publish-record ``ext.binding.{verify,online}``, so published stages must use
    the shared runtime-stage resolver instead of silently routing to the draft.
    """
    if bot.get("bot_type") != _SERVICE_BOT_TYPE or stage == "draft":
        raw_binding_id = bot.get("binding_id")
        if raw_binding_id is None:
            raise DeviceNotBoundError(f"No binding for bot={bot.get('bot_id')}")
        return int(raw_binding_id)

    # Import lazily to avoid making every public route import the heavier
    # engine-runtime dependency graph.
    from agentclaw.community.core.engine_runtime.stage import (
        resolve_stage_bind_id,
    )

    return resolve_stage_bind_id(
        publish_repo,
        binding_repo,
        bot_pk=int(bot.get("id") or 0),
        bot_id=str(bot.get("bot_id") or ""),
        stage=stage,
        env=str(bot.get("env") or ""),
    )


# ==================== Public Endpoints ====================


@router.get("/{bot_id}/binding", response_model=ApiResponse)
async def get_bot_binding_public(
    bot_id: str = Path(..., description="Bot ID"),
    stage: RuntimeStage = Query("online", description="服务 Bot 运行阶段"),
    bot_repo: BotRepository = Injected(BotRepository),
    template_repo: TemplateRepository = Injected(TemplateRepository),
    publish_repo: BotPublishRepositoryProtocol = Injected(
        BotPublishRepositoryProtocol
    ),
    binding_repo: DeviceBindingRepository = Injected(DeviceBindingRepository),
) -> ApiResponse:
    """获取架构师 bot 绑定详情.

    GET /api/public/bots/{bot_id}/binding

    返回架构师 Bot 详情，包含 template_config；保留 device_id 和 binding_id，
    并递归去除 token 类敏感字段。个人 Bot 直接返回 `ac_bots.binding_id`；
    服务 Bot 默认返回 online runtime binding，也可通过 `?stage=draft|verify|online`
    指定运行阶段。
    """
    try:
        bot = bot_repo.get_unique_by_id(bot_id)
        if not bot:
            return ApiResponse(
                success=False,
                message=f"Bot不存在: {bot_id}",
                error_code=404,
                data=None,
            )

        bot = dict(bot)
        runtime_binding_id = _resolve_runtime_binding_id(
            bot=bot,
            stage=stage,
            publish_repo=publish_repo,
            binding_repo=binding_repo,
        )
        if bot.get("template_config") is None:
            bot.pop("template_config", None)
            template = template_repo.get_by_bot_id(bot_id)
            if template is not None:
                bot["template_config"] = template.get("ext")

        scrubbed = _public_bot_detail(bot)
        scrubbed["binding_id"] = runtime_binding_id
        logger.info(
            "[public_noauth.get_bot_binding] bot_id=%s stage=%s binding_id=%s",
            bot_id,
            stage,
            runtime_binding_id,
        )
        return ApiResponse(success=True, data=scrubbed)
    except BotLookupAmbiguousError:
        logger.warning("[public_noauth.get_bot_binding] ambiguous bot: %s", bot_id)
        return ApiResponse(
            success=False,
            message=f"Bot ID 无法唯一定位: {bot_id}",
            error_code=409,
            data=None,
        )
    except (EngineStageNotLiveError, DeviceNotBoundError) as e:
        logger.warning(
            "[public_noauth.get_bot_binding] runtime not ready: bot_id=%s stage=%s: %s",
            bot_id,
            stage,
            e,
        )
        return ApiResponse(
            success=False,
            message=f"服务Bot指定运行阶段不可用: {e}",
            error_code=409,
            data=None,
        )
    except BotServiceError as e:
        logger.error("[public_noauth.get_bot_binding] Service error: %s", e)
        return ApiResponse(
            success=False,
            message=f"获取Bot失败: {str(e)}",
            error_code=500,
            data=None,
        )
    except Exception as e:
        logger.error("[public_noauth.get_bot_binding] Unexpected error: %s", e)
        return ApiResponse(
            success=False,
            message=f"获取Bot失败: {str(e)}",
            error_code=500,
            data=None,
        )


@router.get("/{bot_id}/appcoding-bots", response_model=ApiResponse)
async def list_coding_bots_by_architect_public(
    bot_id: str = Path(..., description="架构师 Bot ID"),
    _bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """获取架构师 bot 关联的 coding bots。

    GET /api/public/bots/{bot_id}/appcoding-bots

    去除敏感字段（含 ext 内）。

    Args:
        bot_id: 架构师 Bot ID (domain architect bot)

    Returns:
        关联的应用 coding bots 列表（已脱敏）
    """
    try:
        coding_bots = _bot_service.list_coding_bots_by_architect(bot_id)
        coding_bots = _scrub_sensitive(coding_bots)

        logger.info(
            f"[public_noauth.list_coding_bots] bot_id={bot_id}, "
            f"total={len(coding_bots)}"
        )

        return ApiResponse(
            success=True,
            data=coding_bots,
        )
    except BotServiceError as e:
        logger.error(f"[public_noauth.list_coding_bots] Service error: {e}")
        return ApiResponse(
            success=False,
            message=f"获取Coding Bot列表失败: {str(e)}",
            error_code=500,
            data=None,
        )
    except Exception as e:
        logger.error(f"[public_noauth.list_coding_bots] Unexpected error: {e}")
        return ApiResponse(
            success=False,
            message=f"获取Coding Bot列表失败: {str(e)}",
            error_code=500,
            data=None,
        )


@router.patch("/{bot_id}/ext", response_model=ApiResponse)
async def update_bot_ext_public(
    bot_id: str = Path(..., description="Bot ID"),
    request: Request = None,
    bot_repo: BotRepository = Injected(BotRepository),
    # R8 分层：HTTP 适配层经 api 层 Protocol 解析服务，不 import 具体
    # service 类（与同文件 binding/appcoding 路由的注入用法一致）。
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """局部更新 bot ext 字段（限制白名单）。

    PATCH /api/public/bots/{bot_id}/ext
    Body: { "key1": "value1", ... }  # 只允许白名单字段

    只允许更新白名单字段，非白名单字段会被自动过滤；
    敏感字段（如 iam_token 等）会被过滤去除。

    允许更新的字段：
    - arch_domain, is_domain_bot（架构域标识）

    Args:
        bot_id: Bot ID
        request: FastAPI request object containing JSON body with fields to update

    Returns:
        更新结果
    """
    try:
        ext_update = await request.json()
        if not isinstance(ext_update, dict):
            return ApiResponse(
                success=False,
                message="请求体必须是 JSON 对象",
                error_code=400,
                data=None,
            )

        # 过滤白名单字段
        filtered_update = _filter_ext_update(ext_update)

        if not filtered_update:
            logger.warning(
                f"[public_noauth.update_bot_ext] bot_id={bot_id} "
                f"no valid fields to update (original: {list(ext_update.keys())})"
            )
            return ApiResponse(
                success=False,
                message="没有有效的字段可更新，只允许更新白名单字段",
                error_code=400,
                data={
                    "allowed_fields": list(EXT_UPDATE_WHITELIST),
                    "received_fields": list(ext_update.keys()),
                },
            )

        # 通过 repository 获取 bot
        total, items = bot_repo.list_by_conditions(bot_id=bot_id, page=1, page_size=1)
        if not items:
            return ApiResponse(
                success=False,
                message=f"Bot不存在: {bot_id}",
                error_code=404,
                data=None,
            )

        bot = items[0]
        owner_id = bot.get("owner_id")

        if not owner_id:
            return ApiResponse(
                success=False,
                message="Bot 没有关联的 owner_id",
                error_code=500,
                data=None,
            )

        # 获取当前 ext 并合并更新
        ext = bot.get("ext") or {}
        if isinstance(ext, str):
            try:
                ext = json.loads(ext)
            except json.JSONDecodeError:
                ext = {}

        # 只更新白名单字段
        ext.update(filtered_update)

        # 通过 repository 更新 ext
        bot_repo.update_by_owner(bot_id, owner_id, {"ext": ext})

        # 架构身份确认走服务端可信入口（不依赖浏览器补建）：ext 落库成功
        # 即触发幂等建队——工作台的真实开通时点在此，而非创建回调（后者看
        # 不到延迟写入的 is_domain_bot）。非架构标记更新不触发，节省行读。
        if "is_domain_bot" in filtered_update:
            bot_service.ensure_accs_team_on_architect_identity(
                bot_id, owner_id,
                caller_cookie=request.headers.get("cookie", "") if request else "",
            )

        logger.info(
            f"[public_noauth.update_bot_ext] Updated bot_id={bot_id} "
            f"fields={list(filtered_update.keys())}"
        )

        return ApiResponse(
            success=True,
            message="ext 更新成功",
            data={
                "updated_fields": list(filtered_update.keys()),
                "bot_id": bot_id,
            },
        )

    except Exception as e:
        logger.error(f"[public_noauth.update_bot_ext] bot_id={bot_id} error: {e}")
        return ApiResponse(
            success=False,
            message=f"更新Bot ext失败: {str(e)}",
            error_code=500,
            data=None,
        )
