"""Bots group — ``/openapi/v1/bots`` endpoints.

Public handlers that delegate to the existing internal bot services and wrap the
result in the standard :class:`Envelope` / :class:`Page` contracts. Identity is
the end user the request names in ``?user_id=`` (validated to the verified
caller via ``UserIdDep``); the bot owner a read or write addresses comes from
``OwnerIdDep`` — the caller by default, a shared bot's owner when the request
names one. ``check-name`` asks a tenant-wide question and takes neither. The
request tenant is bound by ``AvernetTenantMiddleware``
before the handler runs, so every service read/write is already tenant-scoped by
the Track A guard. Services are obtained with ``Injected`` exactly as the
internal router does.
"""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    STARTUP_SCRIPT_WRITE_RESPONSES,
    USER_SCOPED_403,
    BotIdPath,
    Deleted,
    Envelope,
    ErrorEnvelope,
    error_example,
)
from agentclaw.community.adapters.http.openapi_v1.errors import (
    StartupScriptUnsupportedError,
)
from agentclaw.community.adapters.http.openapi_v1.admission import ActingCaller
from agentclaw.community.adapters.http.openapi_v1.principal import (
    ActingCallerDep,
    UserIdDep,
    require_granted_addressed_bot,
    require_granted_own_bot,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import OwnerIdDep
from agentclaw.community.adapters.http.openapi_v1.responses import (
    deleted as deleted_envelope,
    envelope,
    envelope_errors,
)
from agentclaw.community.api.publish_ignore_service import PublishIgnoreServiceProtocol, PublishIgnoreError
from agentclaw.community.api.file_count_service import FileCountServiceProtocol
from agentclaw.community.api.build_ignore_service import BuildIgnoreServiceProtocol
from agentclaw.community.kernel.build_ignore import BuildIgnoreCommand, BuildIgnoreError
from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery
from agentclaw.community.core.bot_management.addressing import ResolvedBotContext
from agentclaw.community.adapters.http.openapi_v1.bot_access import resolve_legacy_bot
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.enums import RuntimeStage
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import StageQuery
from agentclaw.community.adapters.http.openapi_v1.log_safe import for_log
from agentclaw.community.adapters.http.openapi_v1.response_envelope import error_response_for, trace_id
from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
    BotOperationNotAllowedError,
)
from agentclaw.community.api.bot_startup_script_service import (
    SUPPORTED,
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.api.data_init_service import DataInitServiceProtocol
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger


from agentclaw.community.core.services.engine_config import (
    engine_config_coords_from_bot,
)
from agentclaw.community.core.service_bot.services import publish_precheck as precheck
from .startup_script_support import (
    _startup_script_payload,
    _startup_script_target,
    _withdraw_the_write_if_the_bot_was_deleted,
)
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
from agentclaw.community.api.human_bot_friendship_service import HumanBotFriendshipServiceProtocol
from agentclaw.community.core.engine_runtime.errors import EngineResourceNotFoundError
from agentclaw.community.core.expert_chat.errors import (
    CallerLifecycleBusyError,
    BotNotFoundError as ChatBotNotFoundError, BotNotActiveError, BotNotPublishedError,
    ChatPermissionError, ConnectionError as ChatConnectionError,
)
from agentclaw.community.core.service_bot.baas_service_errors import BaasServiceError
from agentclaw.community.core.service_bot.errors import ServiceContainerConflictError, ServiceContainerUpstreamError
from .schemas_caller_instance import CallerRecoveryStatus, ConversationCallerStatus
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.gating import resolve_operable_bot
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.friend_chat import identity_headers
from agentclaw.community.core.bot_chat.bcn_friendship import FriendshipSourceUnavailableError

from .schemas import (
    BuildIgnoreWrite,
    BotQuotaExceededData,
    DataInitRequest,
    DataInitResult,
    StartupScript,
    StartupScriptWrite,
)
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute

logger = get_logger()


#: The bot authorization for an application caller, on the own-bot operations
#: of this group.
#:
#: Declared per route here, unlike the four groups that are wholly own-bot and get it
#: at ``include_router``. This group is mixed: it also holds the bots listing
#: (Mode B), the ceiling (C), the name check (OPEN) and bot creation
#: (user-delegated), none of which names a bot — and on those the check would
#: refuse an application outright rather than authorize it. ``admission.py``
#: is the authority on which route is which; ``test_admission_inventory.py``
#: fails if a declaration and a mode disagree.
_GRANT_CHECKED_OWN_BOT = [Depends(require_granted_own_bot)]
_GRANT_CHECKED_ADDRESSED_BOT = [Depends(require_granted_addressed_bot)]

BOT_QUOTA_CONFLICT_RESPONSES = {
    409: {
        "model": Envelope[BotQuotaExceededData],
        "description": "The target Space has no capacity for another Bot.",
    }
}

router = APIRouter(prefix="/openapi/v1/bots", tags=["bots"], route_class=PublicAPIRoute)



def _audit_actor(caller: ActingCaller, owner_id: str) -> str:
    """Who to record as having changed the script.

    For an application caller ``user_id`` is the *delegating* user, not the
    caller — downstream code cannot tell an admitted application from that user,
    which is the seam's whole point. That is right for scoping and wrong for an
    audit field: recording it would have this executable body attributed to a
    person who did not write it. So an application is named as itself, with the
    user it acted for kept alongside.
    """
    if caller.is_application:
        return f"app:{caller.app_id}:on-behalf-of:{owner_id}"
    return owner_id


@router.get(
    "/{bot_id}/startup-script",
    response_model=Envelope[StartupScript],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_bot_startup_script(
    bot_id: BotIdPath,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
    startup_script_service: BotStartupScriptServiceProtocol = Injected(
        BotStartupScriptServiceProtocol
    ),
) -> Envelope[StartupScript]:
    """Read a bot's startup script.

    A bot that has never had one reads as an empty script, not an error. An
    unsupported bot still answers here — with supported false and a reason —
    so a caller can discover why before trying to write.
    """
    bot = bot_service.get_bot(bot_id, owner_id)  # ownership/tenant guard
    entity_id, state, reason = _startup_script_target(bot, startup_script_service)
    record = startup_script_service.get(entity_id=entity_id, bot_id=bot_id)
    return envelope(_startup_script_payload(bot_id, record, state, reason), request)


@router.put(
    "/{bot_id}/startup-script",
    response_model=Envelope[StartupScript],
    responses=STARTUP_SCRIPT_WRITE_RESPONSES,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def update_bot_startup_script(
    bot_id: BotIdPath,
    body: StartupScriptWrite,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    caller: ActingCallerDep,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
    startup_script_service: BotStartupScriptServiceProtocol = Injected(
        BotStartupScriptServiceProtocol
    ),
) -> Envelope[StartupScript]:
    """Set or replace a bot's startup script.

    Takes effect the next time the platform composes a start command — a
    restart or republish of the bot does that. Lower-level restarts and
    scale-outs reuse the previously composed configuration, so an instance
    started that way can still run the previously stored script until the bot
    is next restarted or republished.

    Refused for a bot whose container cannot run one: storing it would be a
    silent no-op the caller could not distinguish from success.
    """
    bot = bot_service.get_bot(bot_id, owner_id)  # ownership/tenant guard
    # Desktop bots are refused by ``resolve_support`` itself, not by a guard
    # here: gating only the write made GET answer ``supported: true`` for a bot
    # whose next PUT was certain to fail, which is precisely the discovery path
    # GET exists to provide.
    entity_id, state, reason = _startup_script_target(bot, startup_script_service)
    if state != SUPPORTED:
        raise StartupScriptUnsupportedError(reason)
    record = startup_script_service.put(
        entity_id=entity_id,
        bot_id=bot_id,
        script=body.script,
        # From the verified caller, never the body — and naming the application
        # when one is acting, not the user it acted for. The caller, not the
        # addressed owner: an audit column attributing a collaborator's edit
        # to the bot's owner is the one thing an audit column must not do.
        modifier=_audit_actor(caller, user_id),
    )
    _withdraw_the_write_if_the_bot_was_deleted(
        bot_id, entity_id, owner_id, bot_service, startup_script_service
    )
    return envelope(_startup_script_payload(bot_id, record, SUPPORTED, ""), request)


@router.delete(
    "/{bot_id}/startup-script",
    response_model=Envelope[Deleted],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def delete_bot_startup_script(
    bot_id: BotIdPath,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
    startup_script_service: BotStartupScriptServiceProtocol = Injected(
        BotStartupScriptServiceProtocol
    ),
) -> Envelope[Deleted]:
    """Clear a bot's startup script. Idempotent.

    Takes effect the next time the platform composes a start command — see the
    PUT for which starts do and do not recompose. Clearing does not reach an
    already-running container, and does not reach a targeted device restart or
    a scale-out replica until the bot is next restarted or republished.
    """
    bot = bot_service.get_bot(bot_id, owner_id)  # ownership/tenant guard
    entity_id = bot.get("entity_id")
    if not entity_id:
        raise BotNotFoundError("bot has no associated entity")
    startup_script_service.delete(entity_id=entity_id, bot_id=bot_id)
    return deleted_envelope(request)


def _require_personal_cloud_bot(bot: dict[str, Any]) -> None:
    bot_type = bot.get("bot_type") or ""
    if bot_type == "desktop":
        raise BotOperationNotAllowedError(
            "local bots do not support data initialization"
        )
    if bot_type == "service":
        raise BotOperationNotAllowedError(
            "service bot data lifecycle is owned by the publish flow"
        )
    if bot_type != "personal":
        raise BotOperationNotAllowedError(
            f"data initialization is not supported for bot_type: {bot_type or 'unknown'}"
        )


def _observe_data_init_task(task: asyncio.Task[dict[str, str]]) -> None:
    """Consume a detached task's exception so failures are never unobserved."""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "data-init background task failed",
            exc_info=(type(error), error, error.__traceback__),
        )


@router.get(
    "/{bot_id}/data-init",
    response_model=Envelope[DataInitResult],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_bot_data_init_status(
    bot_id: BotIdPath,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
    data_init_service: DataInitServiceProtocol = Injected(DataInitServiceProtocol),
) -> Envelope[DataInitResult]:
    """Read cold-start initialization state without exposing the bot ext bag."""
    bot = bot_service.get_bot(bot_id, owner_id)  # ownership/tenant guard (→ 404)
    _require_personal_cloud_bot(bot)
    result = data_init_service.get_status(bot_id, owner_id)
    return envelope(DataInitResult(**result), request)


@router.post(
    "/{bot_id}/data-init",
    response_model=Envelope[DataInitResult],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def trigger_bot_data_init(
    bot_id: BotIdPath,
    body: DataInitRequest,
    request: Request,
    user_id: UserIdDep,
    owner_id: OwnerIdDep,
    bot_service: BotServiceProtocol = Injected(BotServiceProtocol),
    data_init_service: DataInitServiceProtocol = Injected(DataInitServiceProtocol),
) -> Envelope[DataInitResult]:
    """Trigger cold-start data initialization for a personal cloud bot.

    The operation returns immediately while work continues in the background.
    Read this resource with GET to observe the persisted state. Local and
    service bots are refused with 409.
    """
    bot = bot_service.get_bot(bot_id, owner_id)  # ownership/tenant guard (→ 404)
    _require_personal_cloud_bot(bot)
    _coords = engine_config_coords_from_bot(bot, bot_id=bot_id, owner_id=owner_id)
    entity_id, entity_type = _coords.entity_id, _coords.entity_type

    # Cookie parsing belongs to the HTTP adapter. The transport-agnostic service
    # decides whether and when the temporary credential must be persisted.
    iam_token = request.cookies.get("IAM_TOKEN") or None
    task = asyncio.create_task(
        data_init_service.trigger_init(
            bot_id=bot_id,
            owner_id=owner_id,
            entity_id=entity_id,
            entity_type=entity_type,
            force=body.force,
            iam_token=iam_token,
        )
    )
    task.add_done_callback(_observe_data_init_task)
    return envelope(
        DataInitResult(
            bot_id=bot_id,
            status="in_progress",
            message="data initialization dispatched",
        ),
        request,
    )


@router.post(
    "/{bot_id}/publish/precheck",
    response_model=Envelope[dict[str, Any]],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
async def publish_precheck(
    bot_id: BotIdPath,
    body: precheck.PublishPrecheckRequest,
    request: Request,
    user_id: UserIdDep,
    bot: Annotated[ResolvedBotContext, Depends(resolve_legacy_bot)],
    counts: FileCountServiceProtocol = Injected(FileCountServiceProtocol),
    links: PublishIgnoreServiceProtocol = Injected(PublishIgnoreServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read-only check. Both data.status and item.status use STOP, WARN or PASS.

    STOP takes precedence over WARN. The decision field mirrors status.
    Each item's execution_status records SUCCESS, SKIPPED, PARTIAL, TIMEOUT
    or FAILED. A missing target is PASS with execution_status SKIPPED.

    Check the draft before building. Counts above 6000 warn. A conflicting
    symlink on a current target blocks publication. No version is needed.
    Summary counts group items by outcome (passed, warning, blocked, skipped).
    Failed counts incomplete executions independently and can overlap warning or blocked.
    """
    if bot.bot.get("bot_type") != "service":
        return error_response_for(409, "not_service_bot", request)
    try:
        result = await precheck.run(bot_id, bot.entity_id, user_id, str(uuid4()), body, counts, links)
    except (FileCountError, PublishIgnoreError) as exc:
        status = {"permission_denied": 403, "bot_not_found": 404}.get(exc.code, 409)
        return error_response_for(status, exc.code, request)
    return envelope(result, request)


@router.get(
    "/{bot_id}/file-count",
    response_model=Envelope[dict[str, Any]],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
async def get_bot_file_count(
    bot_id: BotIdPath,
    request: Request,
    user_id: UserIdDep,
    bot: Annotated[ResolvedBotContext, Depends(resolve_legacy_bot)],
    path: Annotated[str, Query(min_length=1, max_length=4096, pattern="^[^\\x00]+$",
                               description="Directory path in the selected Bot runtime.")],
    service: FileCountServiceProtocol = Injected(FileCountServiceProtocol),
    stage: StageQuery = RuntimeStage.DRAFT,
    count_mode: Annotated[Literal["raw", "effective"], Query(
        description="Raw counts all files; effective applies saved build exclusions.",
    )] = "raw",
    timeout_seconds: Annotated[float, Query(
        gt=0, le=120, allow_inf_nan=False,
        description="Per-instance scan budget in seconds. Expiry returns partial counts.",
    )] = 2.0,
) -> Envelope[dict[str, Any]]:
    """Count current service-Bot files, including the local Skills subset.

    Raw ignores saved build exclusions; effective applies their snapshot.
    A scan budget expiry is a successful partial result. Multiple instances
    remain separate; data.success=false retains failed and successful rows.
    """
    started = monotonic()
    query = FileCountQuery(bot_id, bot.entity_id, stage.value, path,
                           trace_id(request) or str(uuid4()), count_mode, timeout_seconds)
    fields = {"system": "backend", "direction": "inbound", "operation": "file_count",
              "method": "GET", "route": "/openapi/v1/bots/{bot_id}/file-count",
              "request_id": query.request_id, "bot_id": for_log(bot_id),
              "entity_id": for_log(bot.entity_id), "operator_id": for_log(user_id),
              "stage": stage.value, "path": for_log(path), "count_mode": count_mode,
              "timeout_seconds": timeout_seconds}
    logger.info("openapi.file_count.request %s", {**fields, "status": "received"})
    try:
        # COSEC: use the authorized stable entity and retain the service ADMIN check.
        result = await service.query(query, user_id, is_admin=False)
    except FileCountError as exc:
        statuses = {"permission_denied": 403, "bot_not_found": 404, "not_service_bot": 409,
                    "stage_not_bound": 409, "binding_conflict": 409, "unsupported_provider": 501,
                    "no_current_instances": 409, "invalid_device_snapshot": 409}
        code = exc.code if exc.code in statuses else "file_count_unavailable"
        status = statuses.get(code, 409)
        logger.warning("openapi.file_count.failure %s", {
            **fields, "status": "failed", "error_code": code, "status_code": status,
            "error_type": type(exc).__name__, "elapsed_ms": int((monotonic() - started) * 1000),
        })
        return error_response_for(status, code, request)
    except Exception as exc:
        logger.warning("openapi.file_count.failure %s", {
            **fields, "status": "failed", "error_code": "file_count_failed", "status_code": 500,
            "error_type": type(exc).__name__, "elapsed_ms": int((monotonic() - started) * 1000),
        })
        return error_response_for(500, "File count failed", request)
    logger.info("openapi.file_count.response %s", {
        **fields, "status": "succeeded", "result": result,
        "elapsed_ms": int((monotonic() - started) * 1000),
    })
    return envelope(result, request)


@router.post(
    "/{bot_id}/build-ignore",
    response_model=Envelope[dict[str, Any]],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
async def change_bot_build_ignore(
    bot_id: BotIdPath,
    body: BuildIgnoreWrite,
    request: Request,
    user_id: UserIdDep,
    bot: Annotated[ResolvedBotContext, Depends(resolve_legacy_bot)],
    service: BuildIgnoreServiceProtocol = Injected(BuildIgnoreServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Change a next-build exclusion; existing releases and runtimes are unchanged."""
    started = monotonic()
    command = BuildIgnoreCommand(bot_id, bot.entity_id, trace_id(request) or str(uuid4()),
                                 body.operation, body.path)
    fields = {"system": "backend", "direction": "inbound", "operation": "build_ignore",
              "method": "POST", "route": "/openapi/v1/bots/{bot_id}/build-ignore",
              "request_id": command.request_id, "bot_id": for_log(bot_id),
              "entity_id": for_log(bot.entity_id), "operator_id": for_log(user_id),
              "action": body.operation, "path": for_log(body.path)}
    logger.info("openapi.build_ignore.request %s", {**fields, "status": "received"})
    try:
        # COSEC: the authorized address supplies the stable entity; the trusted actor retains the service ADMIN check.
        result = await service.change(command, user_id, is_admin=False)
    except BuildIgnoreError as exc:
        statuses = {"permission_denied": 403, "bot_not_found": 404, "not_service_bot": 409,
                    "invalid_ignore_path": 409, "invalid_operation": 409,
                    "ignore_rules_too_large": 409, "concurrent_update": 409}
        code = exc.code if exc.code in statuses or exc.code.startswith("required_build_path:") else "build_ignore_unavailable"
        status = statuses.get(code, 409)
        logger.warning("openapi.build_ignore.failure %s", {
            **fields, "status": "failed", "error_code": code, "status_code": status,
            "error_type": type(exc).__name__, "elapsed_ms": int((monotonic() - started) * 1000),
        })
        return error_response_for(status, code, request)
    except Exception as exc:
        logger.warning("openapi.build_ignore.failure %s", {
            **fields, "status": "failed", "error_code": "build_ignore_failed", "status_code": 500,
            "error_type": type(exc).__name__, "elapsed_ms": int((monotonic() - started) * 1000),
        })
        return error_response_for(500, "Build ignore change failed", request)
    logger.info("openapi.build_ignore.response %s", {
        **fields, "status": "succeeded", "result": result,
        "elapsed_ms": int((monotonic() - started) * 1000),
    })
    return envelope(result, request)


@router.post(
    "/{bot_id}/caller-instance/restart",
    response_model=Envelope[CallerRecoveryStatus],
    responses={
        **USER_SCOPED_403,
        409: {
            "model": ErrorEnvelope,
            "description": "Restart was not accepted; retry submission with poll=false.",
            **error_example(409, "Container is not in a valid state for this operation"),
        },
    },
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def recover_caller_instance(
    bot_id: BotIdPath, request: Request, user_id: UserIdDep, owner_id: OwnerIdDep,
    poll: bool = Query(False, description="Reconcile the existing recovery without restarting again."),
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    friendships: HumanBotFriendshipServiceProtocol = Injected(HumanBotFriendshipServiceProtocol),
    expert: ExpertChatServiceProtocol = Injected(ExpertChatServiceProtocol),
) -> Envelope[CallerRecoveryStatus]:
    """Recover the authenticated Human's independent online Caller only."""
    try:
        await _authorize_caller_observation(request, relay, friendships, bot_id, user_id, owner_id)
        ready = await expert.recover_caller_instance(
            user_id=user_id, bot_id=bot_id, owner_id=owner_id, poll=poll,
            iam_token=request.cookies.get("IAM_TOKEN") or None,
        )
    except (ChatBotNotFoundError, ChatPermissionError, BotNotActiveError, BotNotPublishedError):
        raise EngineResourceNotFoundError("Independent Caller runtime not found") from None
    except CallerLifecycleBusyError:
        raise ServiceContainerConflictError("Caller lifecycle busy; retry the restart") from None
    except (ChatConnectionError, BaasServiceError):
        raise ServiceContainerUpstreamError("Caller recovery failed") from None
    return envelope(CallerRecoveryStatus(ready=ready), request)


async def _authorize_caller_observation(
    request: Request, relay: EngineRuntimeRelayProtocol,
    friendships: HumanBotFriendshipServiceProtocol,
    bot_id: str, user_id: str, owner_id: str,
) -> None:
    """Use the same operator-first/BCN-friend predicate without creating a chat projection."""
    try:
        facts = await resolve_operable_bot(
            relay, bot_id, caller_id=user_id, owner_id=owner_id,
            stage="online", surface="sessions",
        )
    except BotNotFoundError:
        try:
            allowed = await asyncio.to_thread(
                friendships.is_friend, human_id=user_id, bot_id=bot_id,
                owner_id=owner_id, request_headers=identity_headers(request),
            )
        except FriendshipSourceUnavailableError:
            raise ServiceContainerUpstreamError("Caller authorization unavailable") from None
        if not allowed:
            raise EngineResourceNotFoundError("Independent Caller runtime not found")
    else:
        if facts.call_type != "caller" or not facts.requires_caller_chat_instance:
            raise EngineResourceNotFoundError("Independent Caller runtime not found")


@router.get(
    "/{bot_id}/caller-instance/conversation-status",
    response_model=Envelope[ConversationCallerStatus],
    responses=USER_SCOPED_403,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def observe_conversation_caller(
    bot_id: BotIdPath, request: Request, user_id: UserIdDep, owner_id: OwnerIdDep,
    relay: EngineRuntimeRelayProtocol = Injected(EngineRuntimeRelayProtocol),
    friendships: HumanBotFriendshipServiceProtocol = Injected(HumanBotFriendshipServiceProtocol),
    expert: ExpertChatServiceProtocol = Injected(ExpertChatServiceProtocol),
) -> Envelope[ConversationCallerStatus]:
    """Observe only the signed-in Human's conversation runtime, without allocating it."""
    await _authorize_caller_observation(request, relay, friendships, bot_id, user_id, owner_id)
    try:
        result = await expert.observe_conversation_caller(user_id=user_id, bot_id=bot_id, owner_id=owner_id)
    except ChatBotNotFoundError:
        raise EngineResourceNotFoundError("Independent Caller runtime not found") from None
    except BaasServiceError:
        raise ServiceContainerUpstreamError("Caller health query failed") from None
    return envelope(ConversationCallerStatus(**result), request)
