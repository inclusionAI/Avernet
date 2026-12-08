"""Legacy skillsets delivery routes."""

from typing import Optional

from agentclaw.community.adapters.http.dependencies import (
    RequestContext,
    get_request_context,
)
from agentclaw.community.adapters.http.skill_center.schemas import (
    MessageResponse,
    SetSkillSetActiveRequest,
    SetSkillSetActiveResponse,
)
from agentclaw.community.api.skill_set_management_service import SkillSetManagementServiceProtocol
from agentclaw.community.api.skill_set_service_factory import (
    SkillSetServiceFactoryProtocol,
)
from agentclaw.community.core.bot_collaborator.interceptor import (
    CollaboratorPermissionInterceptor,
    with_interceptors,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.skill_center import (
    SkillSetRepository,
)
from agentclaw.community.core.skill_center.errors import (
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneNotFoundError,
)
from agentclaw.community.di import Injected
from agentclaw.community.plugin_api.device_sync_dispatcher import DeviceSyncDispatcher
from fastapi import Depends, HTTPException, Query

from .skillsets_common import (
    _get_path_params,
    logger,
)


from fastapi import APIRouter
router = APIRouter(prefix="/api/skillsets", tags=["skillsets"])

@router.delete("/{skill_set_id}/clis/{resource_code}", response_model=MessageResponse)
@with_interceptors(
    CollaboratorPermissionInterceptor(
        bot_id="$bot_id",
        owner_id="$entity_id",
    )
)
async def remove_cli_from_default_skill_set(
    skill_set_id: str,
    resource_code: str,
    entity_id: Optional[str] = Query(None, description="Entity ID (纯ID，不需要前缀)"),
    entity_type: Optional[str] = Query(
        None, description="Entity type (staff/proj/team, default: staff)"
    ),
    bot_id: Optional[str] = Query(None, description="Bot ID (default: default)"),
    engine_type: Optional[str] = Query(
        None, description="Engine type (default: moltis)"
    ),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    management: SkillSetManagementServiceProtocol = Injected(SkillSetManagementServiceProtocol),
) -> MessageResponse:
    """Exclude this package from the addressed Bot's Default SkillSet."""
    effective_entity_id, effective_bot_id, *_ = _get_path_params(
        ctx, entity_id, entity_type, bot_id, engine_type, bot_repo=bot_repo,
    )
    try:
        await management.legacy_exclude_cli(
            bot_id=effective_bot_id, owner_id=effective_entity_id, actor_id=ctx.user_id,
            set_id=skill_set_id, cli_code=resource_code,
        )
    except SkillSetControlPlaneNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Default CLI or SkillSet not found") from exc
    except SkillSetControlPlaneConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    return MessageResponse(success=True, message="CLI excluded from Default SkillSet")


@router.post("/sync-skills", summary="同步 Skill symlinks 到本地设备")
async def sync_skills_to_device(
    entity_id: Optional[str] = Query(None, description="Entity ID"),
    entity_type: Optional[str] = Query(None, description="Entity type"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine type"),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    skill_set_service_factory: SkillSetServiceFactoryProtocol = Injected(
        SkillSetServiceFactoryProtocol
    ),
    resolver: DeviceContextResolver = Injected(DeviceContextResolver),
    device_sync_dispatcher: DeviceSyncDispatcher = Injected(DeviceSyncDispatcher),
):
    """切换 Bot 时触发 skill symlink 同步。

    Dispatcher 根据设备上下文选择 Core ``DeviceSync`` 服务，并以 full-sync
    语义将当前 bot 的 active skill-set 软链接同步到目标运行时。
    """
    try:
        (
            effective_entity_id,
            effective_bot_id,
            effective_engine,
            runtime_engine,
            effective_entity_type,
            _is_desktop,
        ) = _get_path_params(
            ctx, entity_id, entity_type, bot_id, engine_type, bot_repo=bot_repo
        )
        user_id = ctx.user_id or "default"

        service = skill_set_service_factory.create(
            entity_id=effective_entity_id,
            bot_id=effective_bot_id,
            engine_type=effective_engine,
            runtime_engine_type=runtime_engine,
            entity_type=effective_entity_type,
        )

        # 获取当前 bot 所有 active 能力集的合并 symlink mappings
        # (Installation-keyed on the Bot's OWNER, not the acting user)
        symlinks = service.get_symlink_mappings(
            user_id=effective_entity_id,
            bolt_id=effective_bot_id,
        )
        symlinks_dict = [sm.to_dict() for sm in symlinks]

        # 通过 provider-specific DeviceSync 服务同步到设备。
        ctx_dev = resolver.resolve_for_bot(effective_bot_id, user_id)
        device_sync = device_sync_dispatcher.dispatch(ctx_dev)
        sync_result = device_sync.sync_symlinks(symlinks_dict)

        logger.info(
            f"[sync_skills_to_device] bot_id={effective_bot_id}, "
            f"symlinks={len(symlinks_dict)}, result={sync_result}"
        )

        return {
            "success": True,
            "bot_id": effective_bot_id,
            "symlinks_count": len(symlinks_dict),
            "sync_result": sync_result,
        }
    except Exception as e:
        logger.error(f"[sync_skills_to_device] Failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Internal error during skill sync: {str(e)}"
        )


@router.post("/admin/set-skillset-active", response_model=SetSkillSetActiveResponse)
async def set_skillset_active(
    request: SetSkillSetActiveRequest,
    ctx: RequestContext = Depends(get_request_context),
    skill_set_repo: SkillSetRepository = Injected(SkillSetRepository),
) -> SetSkillSetActiveResponse:
    """[DEPRECATED] 临时接口：设置指定能力集的激活状态

    注意：此接口仅用于预发环境数据调整，后续会删除

    Args:
        env: 环境标识
        skillset_id: 技能集 ID
        is_active: 激活状态，0 或 1

    Returns:
        更新的记录数
    """
    # 验证 is_active 只能是 0 或 1
    if request.is_active not in (0, 1):
        raise HTTPException(status_code=400, detail="is_active must be 0 or 1")

    logger.info(
        f"[set_skillset_active] Admin request: env={request.env}, skillset_id={request.skillset_id}, is_active={request.is_active}"
    )

    try:
        # 使用 repository 直接更新（通过 DI 工厂，自动选择 local/prod 实现）
        updated_count = skill_set_repo.set_skillset_active(
            env=request.env,
            skillset_id=request.skillset_id,
            is_active=request.is_active,
        )

        logger.info(f"[set_skillset_active] Updated {updated_count} skillsets")

        action = "激活" if request.is_active == 1 else "取消激活"
        return SetSkillSetActiveResponse(
            success=True,
            message=f"已{action} {updated_count} 个能力集",
            updated_count=updated_count,
        )
    except Exception as e:
        logger.error(f"[set_skillset_active] Failed: {e}")
        raise HTTPException(status_code=500, detail=f"设置能力集状态失败: {str(e)}")
