"""Cron Router — 定时任务中继 API

提供定时任务管理接口：
- GET /api/cron - 获取定时任务列表
- GET /api/cron/status - 获取 Cron 服务状态
- GET /api/cron/running - 获取正在执行的任务列表
- GET /api/cron/{task_id} - 获取单个任务详情
- POST /api/cron - 创建定时任务
- PUT /api/cron/{task_id} - 更新定时任务
- DELETE /api/cron/{task_id} - 删除定时任务
- POST /api/cron/{task_id}/run - 立即执行任务
- GET /api/cron/{task_id}/runs - 获取执行历史

依赖规则：
  OK:  import api.cron.schemas          (同层)
  OK:  import core.cron.dependencies    (DI工厂)
  OK:  import core.cron.errors          (业务异常)
  BAD: import plugins.*            (never import impl directly)

协作者注解：
  所有端点支持协作者权限检查，通过 owner_id 参数区分：
  - owner_id 存在：协作者视角，以 owner 身份操作
  - owner_id 不存在：owner 本人视角，以当前用户身份操作
"""

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.cron.schemas import ApiResponse, CronListApiResponse, CronBotPageApiResponse, CronTargetRequest
from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.api.cron_relay_service import CronRelayServiceProtocol
from agentclaw.community.core.bot_collaborator.interceptor import (
    CollaboratorPermissionInterceptor,
    with_interceptors,
)
from agentclaw.community.core.bot_collaborator.interceptor.extractors import PermissionParams
from agentclaw.community.core.bot_management.services.bot_service import BotNotFoundError
from agentclaw.community.core.cron.errors import CronRelayError
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
)


logger = get_logger()


def _device_unavailable_response(bot_id: str, error: Exception) -> ApiResponse:
    """Degrade a deterministic ``DeviceOfflineError`` from the transport boundary.

    ``DeviceOfflineError`` is a ``RuntimeError`` (not a ``DeviceAdapterHTTPStatusError``),
    so without an explicit handler the single-target write paths would fall through
    to the generic ``except Exception`` -> ERROR + ``error_code=500``. The owning
    transport translates a deterministic "device no longer exists" adapter response
    into this provider-neutral state, so a write against that target is a retryable
    unavailable condition, not a server fault: degrade to WARNING + the existing
    ``device_unavailable`` ``failed_target`` reason (same code as the multi-instance
    write fan-out in ``cron_runtime_targets``), keeping the read/write paths and log
    level consistent. ``503`` is the retryable-unavailable envelope.
    """
    logger.warning("[cron] device unavailable bot_id=%s: %s", bot_id, error)
    return ApiResponse(
        success=False,
        message="device unavailable",
        error_code=503,
        failed_targets=[
            {"bot_id": bot_id, "reason": "device_unavailable", "message": str(error)}
        ],
    )

router = APIRouter(prefix="/api/cron", tags=["cron"])


# =============================================================================
# 辅助函数
# =============================================================================

# Same shape the task-id check in core/cron/services/cron_admin.py accepts.
# The GET query endpoints use it to reject obviously malformed ids (e.g.
# injected probe payloads) before reaching the cron relay and to answer with a
# 400 instead of letting the lookup failure surface as a server error.
# ``all`` is the list endpoint's aggregate sentinel.
_BOT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}")


def _is_valid_bot_id(bot_id: str | None) -> bool:
    """Return True for the ``all`` sentinel, a missing value, or a well-formed id."""
    if bot_id is None or bot_id == "all":
        return True
    return _BOT_ID_PATTERN.fullmatch(bot_id) is not None


def _resolve_user_identity(
    owner_id: str | None,
    bot_id: str,
    user: AuthenticatedUser,
    bot_service: BotServiceProtocol,
) -> tuple[str, str]:
    """解析有效的用户身份。

    Args:
        owner_id: Bot 拥有者工号（协作者场景）
        bot_id: Bot ID
        user: 当前登录用户
        bot_service: Bot 服务（用于获取 owner 信息）

    Returns:
        (user_id, nick_name) 元组
    """
    # bot_id="all" 或 owner_id 为空时，使用当前用户身份
    if not owner_id or bot_id == "all":
        return user.staffId, user.nickName or user.staffId

    # 协作者场景：从 bot 信息获取 owner 身份
    try:
        bot = bot_service.get_bot(bot_id, owner_id)
        return owner_id, bot.get("owner_name") or owner_id if bot else owner_id
    except Exception as e:
        logger.warning(f"[_resolve_user_identity] Failed to get bot: {e}")
        return owner_id, owner_id


def _target_parameters(runtime_stage, device_uuid, operator_id, user):
    try:
        target = CronTargetRequest(runtime_stage=runtime_stage, device_uuid=device_uuid,
                                   operator_id=operator_id)
    except ValidationError as exc:
        raise CronRelayError("Invalid Cron runtime target", error_code=400) from exc
    return dict(device_uuid=target.device_uuid, operator_id=target.operator_id,
                authenticated_user_id=user.staffId)


async def extract_cron_body_params(ctx) -> PermissionParams:
    """从 POST body 中提取 bot_id 和 owner_id 用于权限检查。

    用于 create_cron 等使用 Request body 传递参数的端点。
    Starlette 的 request.json() 会缓存 body，可多次调用。
    """
    request = ctx.route_kwargs.get("request")
    if request is None:
        return PermissionParams(bot_id=None, owner_id=None)
    try:
        body = await request.json()
        return PermissionParams(
            bot_id=body.get("bot_id"),
            owner_id=body.get("owner_id"),
        )
    except Exception:
        return PermissionParams(bot_id=None, owner_id=None)


# =============================================================================
# API Endpoints
# =============================================================================

def _cron_bot_page(
    bot_page: int | None = Query(None, ge=1),
    bot_page_size: int | None = Query(None, ge=1, le=20),
    bot_id: str | None = Query("all"), owner_id: str | None = Query(None),
    runtime_stage: str | None = Query(None), device_uuid: str | None = Query(None),
    operator_id: str | None = Query(None),
) -> tuple[int, int] | None:
    # Dependency validation runs before the collaborator interceptor, without
    # tightening historical single-Bot target or owner parameter semantics.
    if bot_page is None and bot_page_size is None:
        return None
    if (bot_page is None or bot_page_size is None or bot_id not in (None, "all")
            or owner_id is not None or device_uuid is not None or operator_id is not None
            or runtime_stage not in (None, "draft", "verify", "online")):
        raise HTTPException(422, "Invalid Bot pagination parameters")
    return bot_page, bot_page_size


@router.get("", response_model=CronBotPageApiResponse | CronListApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,  # 查询操作不记录操作日志
))
async def list_crons(
    bot_id: str | None = Query("all", description="Bot ID，'all' 表示所有 Bots"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str | None = Query(None, description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="Target runtime instance UUID"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    bot_pagination: tuple[int, int] | None = Depends(_cron_bot_page),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> CronBotPageApiResponse | CronListApiResponse:
    """获取定时任务列表（平铺展示）"""
    # Direct callers bypass FastAPI dependency resolution, leaving the
    # ``Depends`` marker in place. Only a resolved tuple is a page request.
    if not isinstance(bot_pagination, tuple):
        bot_pagination = None
    if not _is_valid_bot_id(bot_id):
        # Do not echo the caller-supplied value: it is untrusted input, and
        # keeping it out of the logs is the point of rejecting it here.
        logger.warning("[list_crons] Rejected malformed bot_id, user=%s", user.staffId)
        return CronListApiResponse(
            success=False,
            data=[],
            message="Invalid bot_id format",
            error_code=400,
            failed_targets=[],
        )
    logger.info(f"[list_crons] user={user.staffId}, bot_id={bot_id}, owner_id={owner_id}")
    if bot_pagination is not None:
        try:
            result = await service.list_crons_by_bot_page(
                user_id=user.staffId, nick_name=user.nickName or user.staffId,
                bot_page=bot_pagination[0], bot_page_size=bot_pagination[1],
                runtime_stage=runtime_stage, authenticated_user_id=user.staffId,
            )
            return CronBotPageApiResponse(
                success=result["success"], data=result["data"], total=result["total"],
                failed_targets=result["failed_targets"],
            )
        except CronRelayError as exc:
            raise HTTPException(exc.error_code, str(exc)) from exc
        except Exception as exc:
            logger.exception("[list_crons] Bot page enumeration failed")
            raise HTTPException(500, "Bot page query failed") from exc
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )
        result = await service.list_all_crons(
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            bot_id=bot_id,
            runtime_stage=runtime_stage,
            **target_parameters,
        )
        return CronListApiResponse(
            success=result.get("success", True),
            data=result.get("data", []),
            message="OK",
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        return CronListApiResponse(success=False, data=[], message=str(e), error_code=e.error_code)
    except BotNotFoundError:
        # A well-formed id for a Bot the caller cannot see is a client-scope
        # condition, not a server fault: answer 404 at WARNING.
        logger.warning("[list_crons] Bot not found, user=%s", user.staffId)
        return CronListApiResponse(
            success=False,
            data=[],
            message="Bot not found",
            error_code=404,
            failed_targets=[],
        )
    except Exception as e:
        logger.warning(f"[list_crons] Error: {e}")
        return CronListApiResponse(
            success=False,
            data=[],
            message=str(e),
            error_code=500,
            failed_targets=[],
        )


@router.get("/status", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,  # 查询操作不记录操作日志
))
async def get_cron_status(
    bot_id: str = Query(..., description="Bot ID"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """获取 Cron 服务状态"""
    try:
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )
        result = await service.get_cron_status(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
        )
        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[get_cron_status] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except Exception as e:
        logger.error(f"[get_cron_status] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.get("/running", response_model=CronListApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,  # 查询操作不记录操作日志
))
async def get_running_crons(
    bot_id: str = Query(..., description="Bot ID"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str | None = Query(None, description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="运行实例 device_uuid"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> CronListApiResponse:
    """获取正在执行的任务列表"""
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )
        result = await service.list_running_crons(
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            bot_id=bot_id,
            runtime_stage=runtime_stage,
            **target_parameters,
        )
        return CronListApiResponse(
            success=result.get("success", True),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            data=result.get("data", []),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[get_running_crons] Business error: {e}")
        return CronListApiResponse(
            success=False,
            data=[],
            message=str(e),
            error_code=e.error_code,
            failed_targets=[],
        )
    except Exception as e:
        logger.error(f"[get_running_crons] Error: {e}")
        return CronListApiResponse(
            success=False,
            data=[],
            message=str(e),
            error_code=500,
            failed_targets=[],
        )


@router.get("/{task_id}", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,  # 查询操作不记录操作日志
))
async def get_cron(
    task_id: str,
    bot_id: str = Query(..., description="所属 Bot ID"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str = Query("draft", description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="Target runtime instance UUID"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """获取单个定时任务详情"""
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )
        result = await service.get_cron_detail(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            task_id=task_id,
            runtime_stage=runtime_stage,
            **target_parameters,
        )
        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[get_cron] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except Exception as e:
        logger.error(f"[get_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.post("", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    params_extractor=extract_cron_body_params,
    ))
async def create_cron(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """创建定时任务"""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise CronRelayError("Cron body must be an object", error_code=400)
        target_parameters = _target_parameters(data.get("runtime_stage"), data.get("device_uuid"), data.get("operator_id"), user)
        bot_id = data.get("bot_id")
        owner_id = data.get("owner_id")
        cron_name = data.get("name")

        if not bot_id:
            return ApiResponse(success=False, message="缺少 bot_id", error_code=400)

        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )

        logger.info(f"[create_cron] user={user.staffId}, bot_id={bot_id}, name={cron_name}, owner_id={owner_id}")

        # 转换请求格式（前端格式 → Adapter 格式）
        adapter_body = {
            "name": data.get("name"),
            "schedule": data.get("schedule"),
            "command": data.get("command"),
            "timezone": data.get("timezone", "Asia/Shanghai"),
            "enabled": data.get("enabled", True),
            "timeout_secs": data.get("timeout_secs", 86400),
        }
        if owner_id:
            adapter_body["owner_id"] = owner_id
        if data.get("kind"):
            adapter_body["kind"] = data["kind"]
        if data.get("model"):
            adapter_body["model"] = data.get("model")
        if data.get("notify"):
            adapter_body["notify"] = data.get("notify")

        result = await service.create_cron(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            body=adapter_body,
            runtime_stage=data.get("runtime_stage"),
            **target_parameters,
        )

        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning("cron.create.failure bot_id=%s authenticated_user_id=%s error_code=%s", data.get("bot_id") if isinstance(data, dict) else None, user.staffId, e.error_code)
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except DeviceOfflineError as e:
        return _device_unavailable_response(
            data.get("bot_id") if isinstance(data, dict) else None, e
        )
    except Exception as e:
        logger.error(f"[create_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.put("/{task_id}", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    ))
async def update_cron(
    task_id: str,
    request: Request,
    bot_id: str = Query(..., description="所属 Bot ID"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str = Query("draft", description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="Target runtime instance UUID"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """更新定时任务"""
    logger.info(f"[update_cron] user={user.staffId}, bot_id={bot_id}, task_id={task_id}")
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        data = await request.json()
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )

        result = await service.update_cron(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            task_id=task_id,
            body=data,
            runtime_stage=runtime_stage,
            **target_parameters,
        )

        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[update_cron] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except DeviceOfflineError as e:
        return _device_unavailable_response(bot_id, e)
    except DeviceAdapterHTTPStatusError as e:
        # Adapter 4xx（如仅含未识别/拼错键的更新）是客户端可见的确定性拒绝：
        # 保留其 HTTP 状态码返回，不落 ERROR 日志，避免回归线上误报。
        # 5xx 属于运行侧真阳性故障，仍记 ERROR 并保持 error_code=500 口径，
        # 降噪不得误伤真阳性告警（巡检 P2）。
        if 400 <= e.status_code < 500:
            logger.warning(f"[update_cron] Adapter rejected update: {e}")
            return ApiResponse(success=False, message=str(e), error_code=e.status_code)
        logger.error(f"[update_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)
    except Exception as e:
        logger.error(f"[update_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.delete("/{task_id}", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    ))
async def delete_cron(
    task_id: str,
    bot_id: str = Query(..., description="所属 Bot ID"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str = Query("draft", description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="Target runtime instance UUID"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """删除定时任务"""
    logger.info(f"[delete_cron] user={user.staffId}, bot_id={bot_id}, task_id={task_id}")
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )

        result = await service.delete_cron(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            task_id=task_id,
            runtime_stage=runtime_stage,
            **target_parameters,
        )

        return ApiResponse(
            success=result.get("success", True),
            message=result.get("message", "Task deleted"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[delete_cron] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except DeviceOfflineError as e:
        return _device_unavailable_response(bot_id, e)
    except Exception as e:
        logger.error(f"[delete_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.post("/{task_id}/run", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    ))
async def run_cron(
    task_id: str,
    bot_id: str = Query(..., description="所属 Bot ID"),
    force: bool = Query(False, description="是否强制执行"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str = Query("draft", description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="Target runtime instance UUID"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """立即执行定时任务"""
    logger.info(f"[run_cron] user={user.staffId}, bot_id={bot_id}, task_id={task_id}, force={force}")
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )

        result = await service.run_cron(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            task_id=task_id,
            force=force,
            runtime_stage=runtime_stage,
            **target_parameters,
        )

        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[run_cron] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except Exception as e:
        logger.error(f"[run_cron] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)


@router.get("/{task_id}/runs", response_model=ApiResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,  # 查询操作不记录操作日志
))
async def get_cron_runs(
    task_id: str,
    bot_id: str = Query(..., description="所属 Bot ID"),
    limit: int = Query(20, description="返回记录数量上限"),
    owner_id: str | None = Query(None, description="Bot 拥有者工号"),
    runtime_stage: str | None = Query(None, description="运行态：draft/verify/online"),
    device_uuid: str | None = Query(None, description="运行实例 device_uuid"),
    operator_id: str | None = Query(None, description="Creator and Caller identity"),
    user: AuthenticatedUser = Depends(get_current_user),
    service: CronRelayServiceProtocol = Injected(CronRelayServiceProtocol),
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
) -> ApiResponse:
    """获取任务执行历史"""
    if not _is_valid_bot_id(bot_id):
        logger.warning("[get_cron_runs] Rejected malformed bot_id, user=%s", user.staffId)
        return ApiResponse(success=False, message="Invalid bot_id format", error_code=400)
    try:
        target_parameters = _target_parameters(runtime_stage, device_uuid, operator_id, user)
        if device_uuid and not runtime_stage:
            raise CronRelayError("device_uuid requires runtime_stage", error_code=400)

        effective_user_id, effective_nick_name = _resolve_user_identity(
            owner_id, bot_id, user, bot_service
        )

        result = await service.get_cron_runs(
            bot_id=bot_id,
            user_id=effective_user_id,
            nick_name=effective_nick_name,
            task_id=task_id,
            limit=limit,
            runtime_stage=runtime_stage or "draft",
            **target_parameters,
        )

        return ApiResponse(
            success=result.get("success", True),
            data=result.get("data"),
            message=result.get("message", "OK"),
            error_code=result.get("error_code", 200),
            failed_targets=result.get("failed_targets", []),
        )
    except CronRelayError as e:
        logger.warning(f"[get_cron_runs] Business error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=e.error_code)
    except BotNotFoundError:
        logger.warning("[get_cron_runs] Bot not found, user=%s", user.staffId)
        return ApiResponse(success=False, message="Bot not found", error_code=404)
    except Exception as e:
        logger.warning(f"[get_cron_runs] Error: {e}")
        return ApiResponse(success=False, message=str(e), error_code=500)
