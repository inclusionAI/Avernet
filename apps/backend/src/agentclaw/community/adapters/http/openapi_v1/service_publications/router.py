"""Public service-Bot lifecycle and collaborative edit-lock endpoints."""

from __future__ import annotations

from typing import Annotated, Any
from time import monotonic

from fastapi import APIRouter, Body, Path, Query, Request
from starlette.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    BotIdPath,
    Deleted,
    Envelope,
    ErrorEnvelope,
    error_example,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import (
    OwnerIdDep,
)
from agentclaw.community.adapters.http.openapi_v1.principal import UserIdDep
from agentclaw.community.adapters.http.openapi_v1.responses import (
    accepted,
    deleted,
    envelope,
    envelope_errors,
)
from agentclaw.community.api.service_publication_facade import (
    ServicePublicationFacadeProtocol,
)
from agentclaw.community.api.service_edit_lock_service import (
    ServiceEditLockServiceProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.adapters.http.openapi_v1.response_envelope import trace_id
from agentclaw.community.adapters.http.openapi_v1.responses import error_response_for, mapped_error_response
from agentclaw.community.core.service_bot.errors import (
    ServicePublicationRollbackConflictError,
    ServicePublicationStaleVersionError,
)
from agentclaw.community.core.service_bot.baas_service_errors import BaasDeviceRetryError
from agentclaw.community.core.service_bot.services.publish_exceptions import PublishNotFoundError
from agentclaw.community.core.service_bot.services.publish_flow.errors import PublishFlowServiceError
from agentclaw.community.di import Injected

from .schemas import (
    EditLock,
    EditLockRelease,
    LifecycleAdvanceRequest,
    LifecycleDeviceRetryRequest,
    LifecycleRestartRequest,
    LifecycleResetToDraftRequest,
    ServiceBotConfig,
    ServiceBotConfigUpdate,
    ServiceBotScaleRequest,
    ServiceBotScaleResult,
    ServicePublication,
    ServicePublicationList,
    ServicePublicationOperation,
)
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute


router = APIRouter(prefix="/openapi/v1/bots/{bot_id}/lifecycle", route_class=PublicAPIRoute)
edit_lock_router = APIRouter(prefix="/openapi/v1/bots/{bot_id}/edit-lock", route_class=PublicAPIRoute)

PublicationIdPath = Annotated[
    int,
    Path(ge=1, description="The service-Bot publication version to upgrade."),
]


def _lock_payload(info: Any, *, acquired: bool | None = None) -> EditLock:
    lock = getattr(info, "lock", None)
    has_collaborators = bool(getattr(info, "has_collaborators", False))
    return EditLock(
        locked=lock is not None,
        can_edit=bool(getattr(info, "can_edit", False)),
        acquired=acquired,
        holder_user_id=getattr(lock, "holder_user_id", None),
        holder_name=getattr(info, "holder_name", None),
        has_collaborators=has_collaborators,
        is_owner_holder=bool(getattr(info, "is_owner", False)),
        need_lock=bool(getattr(info, "need_lock", has_collaborators)),
    )


@router.post("/upgrade", response_model=Envelope[ServicePublication])
@envelope_errors
async def upgrade_to_service(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublication]:
    """Irreversibly upgrade an eligible personal cloud Bot to a service Bot."""
    result = facade.convert_to_service(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(ServicePublication.model_validate(result), request)


@router.post(
    "/{publication_id}/upgrade",
    response_model=Envelope[ServicePublication],
)
@envelope_errors
async def upgrade_publication(
    bot_id: BotIdPath,
    publication_id: PublicationIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublication]:
    """Create the next draft version from a running service publication."""
    result = facade.upgrade_publication(
        bot_id,
        publication_id,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(ServicePublication.model_validate(result), request)


@router.post(
    "/{publication_id}/devices/retry-failed", response_model=Envelope[dict[str, Any]],
    responses={409: {"model": Envelope[dict[str, Any]],
                     "description": "Retry refused, or accepted by BaaS but Backend coordination failed; data retains accepted devices."}},
)
@envelope_errors
async def retry_failed_publication_devices(
    bot_id: BotIdPath,
    publication_id: PublicationIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    body: LifecycleDeviceRetryRequest | None = Body(default=None),
    facade: ServicePublicationFacadeProtocol = Injected(ServicePublicationFacadeProtocol),
) -> Envelope[dict[str, Any]]:
    """Retry failed devices of the exact publication without creating another workflow."""
    logger = get_logger()
    started = monotonic()
    budget = body.max_manual_retries if body is not None else 3
    fields = {
        "system": "backend", "direction": "inbound", "operation": "retry_failed_devices",
        "method": "POST", "route": "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed",
        "trace_id": trace_id(request), "actor_id": actor_id, "bot_id": bot_id,
        "entity_id": owner_id, "publication_id": publication_id, "max_manual_retries": budget,
    }
    logger.info("service_publication.device_retry.request fields=%s", fields)
    try:
        result = await run_in_threadpool(
            facade.retry_failed_devices, bot_id, publication_id,
            actor_id=actor_id, owner_id=owner_id, max_manual_retries=budget,
        )
    except (PublishNotFoundError, PublishFlowServiceError, BaasDeviceRetryError) as exc:
        status = (exc.status_code if isinstance(exc, BaasDeviceRetryError)
                  else 404 if isinstance(exc, PublishNotFoundError) else 409)
        message = "Not found" if status == 404 else "Publish retry refused" if status == 409 else "Publish service error"
        logger.warning(
            "service_publication.device_retry.failed fields=%s error_type=%s status=%s error=%s elapsed_ms=%.3f",
            fields, type(exc).__name__, status, message, (monotonic() - started) * 1000,
        )
        return error_response_for(status, message, request)
    except Exception as exc:
        response = mapped_error_response(exc, request)
        logger.warning(
            "service_publication.device_retry.failed fields=%s error_type=%s status=%s elapsed_ms=%.3f",
            fields, type(exc).__name__, response.status_code if response is not None else 500,
            (monotonic() - started) * 1000,
        )
        raise
    status = 409 if result.get("coordination_status") == "failed" else 200
    logger.info(
        "service_publication.device_retry.response fields=%s status=%s response=%s elapsed_ms=%.3f",
        fields, status, result, (monotonic() - started) * 1000,
    )
    if status == 409:
        return error_response_for(
            409, "BaaS accepted device retries; Backend coordination failed", request, data=result,
        )
    return envelope(result, request)


@router.get(
    "/{publication_id}/progress",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def get_publish_progress(
    bot_id: BotIdPath,
    publication_id: PublicationIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[dict[str, Any]]:
    """Read-only batched publish progress for one service-Bot publication.

    Returns the BaaS publish-workflow progress (overall progress, per-stage and
    per-batch device breakdown, failed/skipped devices). Does not advance the
    publication. Only publications with a BaaS publish workflow (the online
    release, or the verify pre-publish) carry progress; others raise 409.
    """
    progress = facade.get_publish_progress(
        bot_id,
        publication_id,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(progress, request)


@router.get(
    "/{publication_id}/can-rollback",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def can_rollback_publication(
    bot_id: BotIdPath,
    publication_id: PublicationIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[dict[str, Any]]:
    """Read-only rollback eligibility for one service-Bot publication.

    ADMIN-gated. Returns {can_rollback, target_publish_id, target_version,
    reason}. Only a SUCCESS publication with its previous version still UPGRADED,
    or a FAILED online-gray publication (source_status=ONLINE_PUB) with its
    previous version still SUCCESS, can roll back (the paired target must also
    carry a build artifact). Other FAILED / in-progress publications are not
    rollback-eligible and never surface the rollback action.
    """
    result = facade.can_rollback(
        bot_id,
        publication_id,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.post(
    "/{publication_id}/rollback",
    response_model=Envelope[dict[str, Any]],
    status_code=202,
)
@envelope_errors
async def rollback_publication(
    bot_id: BotIdPath,
    publication_id: PublicationIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[dict[str, Any]]:
    """Roll a SUCCESS or online-gray FAILED publication back to the previous formal
    version (FAILED covers online-gray failure and post-publish restart failure).

    ADMIN-gated. Atomically demotes the current version to DRAFT and restores the
    previous version — displaced predecessor UPGRADED→SUCCESS (成功/重启失败回滚)
    or asymmetric no-op (previous kept SUCCESS, 灰度失败回滚) — then re-deploys the
    target version's artifact to the live in-place sandbox and drives
    ONLINE_PUB→SUCCESS via a durable progress poll. Returns the rollback result
    (rolled_back/target publish ids, deploy status). The progress of the target
    version can be tracked via GET /{publication_id}/progress using
    target_publish_id.

    When the rollback is refused, the 409 message carries a controlled
    reason instead of the generic conflict text: domain can_rollback refusals
    embed the same reason the can-rollback read endpoint reports; the seam's
    own status-whitelist refusal names the publication's current status. Only
    the remaining query-time races (record vanished/state drifted between the
    read and the call) fall back to the generic conflict message.
    """
    logger = get_logger()
    started = monotonic()
    fields = {
        "system": "backend", "direction": "inbound",
        "operation": "rollback_publication", "method": "POST",
        "route": "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/rollback",
        "trace_id": trace_id(request), "actor_id": actor_id, "bot_id": bot_id,
        "publication_id": publication_id,
    }
    try:
        result = await facade.rollback_publish(
            bot_id,
            publication_id,
            actor_id=actor_id,
            owner_id=owner_id,
        )
    except ServicePublicationRollbackConflictError as exc:
        # 回滚不可受理：受控原因（与 can-rollback 读接口同源）直接透传公共
        # 信封，不落 conflict 族固定文案（镜像 reset-to-draft 的路由级先例）。
        logger.warning(
            "service_publication.rollback.failed fields=%s error_type=%s status=409 elapsed_ms=%.3f",
            fields, type(exc).__name__, (monotonic() - started) * 1000,
        )
        return error_response_for(409, str(exc), request)
    return accepted(result, request)


@router.get("", response_model=Envelope[ServicePublicationList])
@envelope_errors
async def get_lifecycle(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationList]:
    """Return the at-most-two visible lifecycle cards for a service Bot."""
    result = facade.list_publications(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(ServicePublicationList.model_validate(result), request)


@router.get("/approval", response_model=Envelope[ServiceBotConfig])
@envelope_errors
async def get_approval_config(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServiceBotConfig]:
    result = facade.get_service_config(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(ServiceBotConfig.model_validate(result), request)


@router.put("/approval", response_model=Envelope[ServiceBotConfig])
@envelope_errors
async def update_approval_config(
    bot_id: BotIdPath,
    body: ServiceBotConfigUpdate,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServiceBotConfig]:
    result = facade.update_service_config(
        bot_id,
        actor_id=actor_id,
        owner_id=owner_id,
        should_approval=body.should_approval,
    )
    return envelope(ServiceBotConfig.model_validate(result), request)


def _action_route(
    path: str,
    name: str,
    *,
    responses: dict[int | str, dict[str, object]] | None = None,
):
    def decorator(handler):
        return router.post(
            path,
            status_code=202,
            response_model=Envelope[ServicePublicationOperation],
            name=name,
            responses=responses,
        )(envelope_errors(handler))

    return decorator


@_action_route(
    "/advance",
    "advance_service_lifecycle",
    responses={
        423: {
            "model": ErrorEnvelope,
            "description": "A collaborator must hold the Bot edit lock before staging.",
            **error_example(423, "Edit lock required"),
        }
    },
)
async def advance_lifecycle(
    bot_id: BotIdPath,
    body: LifecycleAdvanceRequest,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationOperation]:
    result = await facade.advance(
        bot_id,
        body.stage,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return accepted(ServicePublicationOperation.model_validate(result), request)


@_action_route("/restart", "restart_service_lifecycle")
async def restart_lifecycle(
    bot_id: BotIdPath,
    body: LifecycleRestartRequest,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationOperation]:
    result = facade.restart(
        bot_id,
        body.stage,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return accepted(ServicePublicationOperation.model_validate(result), request)


@_action_route("/cancel-staging", "cancel_service_staging")
async def cancel_staging(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationOperation]:
    result = await facade.cancel_staging(bot_id, actor_id=actor_id, owner_id=owner_id)
    return accepted(ServicePublicationOperation.model_validate(result), request)


@_action_route("/offline", "offline_service_lifecycle")
async def offline_lifecycle(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationOperation]:
    result = await facade.offline(bot_id, actor_id=actor_id, owner_id=owner_id)
    return accepted(ServicePublicationOperation.model_validate(result), request)


@_action_route("/retry", "retry_service_lifecycle")
async def retry_lifecycle(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServicePublicationOperation]:
    result = await facade.retry(bot_id, actor_id=actor_id, owner_id=owner_id)
    return accepted(ServicePublicationOperation.model_validate(result), request)


@router.post("/reset-to-draft", response_model=Envelope[ServicePublication])
@envelope_errors
async def reset_failed_publication_to_draft(
    bot_id: BotIdPath,
    body: LifecycleResetToDraftRequest,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    entity_id: Annotated[str, Query(min_length=1, description="Exact entity owning the service Bot.")],
    facade: ServicePublicationFacadeProtocol = Injected(ServicePublicationFacadeProtocol),
) -> Envelope[ServicePublication]:
    """Return one failed service-Bot version to draft without starting a deployment."""
    logger = get_logger()
    started = monotonic()
    fields = {
        "system": "backend", "direction": "inbound", "operation": "reset_failed_to_draft",
        "method": "POST", "route": "/openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft",
        "trace_id": trace_id(request), "actor_id": actor_id, "bot_id": bot_id,
        "entity_id": entity_id, "version": body.version,
        "source_status": "failed", "target_status": "draft",
    }
    logger.info("service_publication.reset.request fields=%s", fields)
    try:
        result = await run_in_threadpool(
            facade.reset_failed_to_draft, bot_id, body.version,
            actor_id=actor_id, entity_id=owner_id,
        )
        data = ServicePublication.model_validate(result)
    except ServicePublicationStaleVersionError as exc:
        # 版本最新性守卫拒绝：原因携带具体版本号（「已有更新的版本 vN，不能退回
        # 草稿」），公共信封在域内直接透传，不落全局 conflict 族固定文案
        # （OpenSpec add-reset-draft-newer-version-guard，design D2/D4）。
        logger.warning(
            "service_publication.reset.failed fields=%s error_type=%s status=409 elapsed_ms=%.3f",
            fields, type(exc).__name__, (monotonic() - started) * 1000,
        )
        return error_response_for(409, str(exc), request)
    except Exception as exc:
        response = mapped_error_response(exc, request)
        logger.warning(
            "service_publication.reset.failed fields=%s error_type=%s status=%s elapsed_ms=%.3f",
            fields, type(exc).__name__, response.status_code if response is not None else 500,
            (monotonic() - started) * 1000,
        )
        raise
    logger.info(
        "service_publication.reset.succeeded fields=%s publication_id=%s status=200 response=%s elapsed_ms=%.3f",
        fields, data.publication_id, data.model_dump(mode="json"), (monotonic() - started) * 1000,
    )
    return envelope(data, request)


@router.post(
    "/scale",
    status_code=202,
    response_model=Envelope[ServiceBotScaleResult],
    name="scale_service_bot",
)
@envelope_errors
async def scale_service_bot(
    bot_id: BotIdPath,
    body: ServiceBotScaleRequest,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    entity_id: Annotated[
        str,
        Query(min_length=1, description="Exact entity owning the service Bot."),
    ],
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[ServiceBotScaleResult]:
    """Scale a live online service Bot within its allowlisted CPU capacity."""
    logger = get_logger()
    started = monotonic()
    fields = {
        "system": "backend",
        "direction": "inbound",
        "operation": "scale_service_bot",
        "method": "POST",
        "route": "/openapi/v1/bots/{bot_id}/lifecycle/scale",
        "trace_id": trace_id(request),
        "actor_id": actor_id,
        "bot_id": bot_id,
        "entity_id": entity_id,
        "target_count": body.count,
    }
    logger.info("service_publication.scale.request fields=%s", fields)
    try:
        result = await facade.scale_service_bot(
            bot_id,
            body.count,
            actor_id=actor_id,
            entity_id=owner_id,
        )
        data = ServiceBotScaleResult.model_validate(result)
    except Exception as exc:
        response = mapped_error_response(exc, request)
        reason = getattr(exc, "reason", None) or type(exc).__name__
        logger.warning(
            "service_publication.scale.failed fields=%s status=%s error_type=%s "
            "reason=%s elapsed_ms=%.3f",
            fields,
            response.status_code if response is not None else 500,
            type(exc).__name__,
            reason,
            (monotonic() - started) * 1000,
        )
        raise
    logger.info(
        "service_publication.scale.succeeded fields=%s publication_id=%s "
        "bot_uuid=%s per_instance_cpu=%s cpu_source=%s required_cpu=%s "
        "capacity_cpu=%s baas_publish_id=%s status=202 response=%s elapsed_ms=%.3f",
        fields,
        data.publication_id,
        data.bot_uuid,
        data.per_instance_cpu,
        data.cpu_source,
        data.required_cpu,
        data.capacity_cpu,
        data.baas_publish_id,
        data.model_dump(mode="json"),
        (monotonic() - started) * 1000,
    )
    return accepted(data, request)


@router.delete("", response_model=Envelope[Deleted])
@envelope_errors
async def delete_initial_draft(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    facade: ServicePublicationFacadeProtocol = Injected(
        ServicePublicationFacadeProtocol
    ),
) -> Envelope[Deleted]:
    facade.delete_initial_draft(bot_id, actor_id=actor_id, owner_id=owner_id)
    return deleted(request)


@edit_lock_router.get("", response_model=Envelope[EditLock])
@envelope_errors
async def get_edit_lock(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    locks: ServiceEditLockServiceProtocol = Injected(
        ServiceEditLockServiceProtocol
    ),
) -> Envelope[EditLock]:
    info = locks.get_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(_lock_payload(info), request)


@edit_lock_router.post("", response_model=Envelope[EditLock])
@envelope_errors
async def acquire_edit_lock(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    locks: ServiceEditLockServiceProtocol = Injected(
        ServiceEditLockServiceProtocol
    ),
) -> Envelope[EditLock]:
    lock = locks.acquire_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    info = locks.get_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(_lock_payload(info, acquired=lock is not None), request)


@edit_lock_router.delete("", response_model=Envelope[EditLockRelease])
@envelope_errors
async def release_edit_lock(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    locks: ServiceEditLockServiceProtocol = Injected(
        ServiceEditLockServiceProtocol
    ),
) -> Envelope[EditLockRelease]:
    released = locks.release_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(EditLockRelease(released=released), request)


@edit_lock_router.post("/steal", response_model=Envelope[EditLock])
@envelope_errors
async def steal_edit_lock(
    bot_id: BotIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    locks: ServiceEditLockServiceProtocol = Injected(
        ServiceEditLockServiceProtocol
    ),
) -> Envelope[EditLock]:
    lock = locks.steal_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    info = locks.get_lock(bot_id, actor_id=actor_id, owner_id=owner_id)
    return envelope(_lock_payload(info, acquired=lock is not None), request)
