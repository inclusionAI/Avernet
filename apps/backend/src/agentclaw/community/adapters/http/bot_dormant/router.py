"""Router for bot dormant reactivation and whitelist endpoints.

POST /api/bots/{bot_id}/activate
POST /api/bots/dormant-whitelist/batch
"""

from fastapi import APIRouter, Depends, Path, Query, Response
from starlette.concurrency import run_in_threadpool

from agentclaw.community.api.bot_dormant_service import BotDormantRecycleOperationProtocol
from agentclaw.community.core.bot_management.engines.restart_contract import RecycleUnavailable

from agentclaw.community.adapters.http.bot_dormant.schemas import (
    ActivateBotResponse,
    ApiResponse,
    WhitelistBatchRequest,
    WhitelistBatchResponse,
)
from agentclaw.community.adapters.http.dependencies import RequestContext, get_request_context
from agentclaw.community.core.bot_dormant.activate_service import (
    ActivateBotService,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotInvalidLifecycleStateError,
    BotNotFoundError,
    BotOperationNotAllowedError,
)
from agentclaw.community.core.bot_dormant.whitelist_service import WhitelistService
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger


logger = get_logger()
router = APIRouter(prefix="/api/bots", tags=["bot-dormant"])


@router.post("/{bot_id}/activate", response_model=ApiResponse)
async def activate_bot(
    bot_id: str = Path(...),
    owner_id: str | None = Query(None),
    ctx: RequestContext = Depends(get_request_context),
    service: ActivateBotService = Injected(ActivateBotService),
) -> ApiResponse:
    """Reactivate a RECYCLED bot.

    - ``owner_id`` (query param): owner user_id when the operator is an admin
      acting on behalf of another user. Defaults to the authenticated operator.
    """
    operator_id = ctx.user_id
    if not operator_id or operator_id == "anonymous":
        return ApiResponse(
            success=False, message="无法获取认证用户信息", error_code=401
        )
    user_id = owner_id or operator_id
    try:
        result = service.activate(
            bot_id=bot_id, owner_id=user_id, owner_name=ctx.nick_name
        )
        if result.status == "ACTIVE":
            message = "Bot 已激活"
        else:
            message = "激活中" if result.changed else "激活中，请稍候"
        return ApiResponse(
            success=True,
            data=ActivateBotResponse(status=result.status, message=message),
        )
    except BotNotFoundError:
        return ApiResponse(success=False, message="Bot 不存在", error_code=404)
    except BotInvalidLifecycleStateError as e:
        return ApiResponse(
            success=False,
            message=f"Bot 必须处于回收状态才能激活，当前状态: {e.current_status}",
            error_code=400,
        )
    except BotOperationNotAllowedError as e:
        return ApiResponse(success=False, message=str(e), error_code=400)
    except Exception:
        logger.exception("[activate] unexpected error bot_id=%s", bot_id)
        return ApiResponse(
            success=False, message="Internal server error", error_code=500
        )


@router.post("/dormant-whitelist/batch", response_model=ApiResponse)
async def whitelist_batch(
    body: WhitelistBatchRequest,
    ctx: RequestContext = Depends(get_request_context),
    service: WhitelistService = Injected(WhitelistService),
) -> ApiResponse:
    """Batch-add bots to the dormant whitelist.

    Bots on the whitelist are excluded from the dormant-scan candidate set.
    Duplicate entries are skipped silently (idempotent).

    Auth note: only authenticated operators may call this endpoint.
    Fine-grained role check (ops/admin staff-id list) is TBD pending
    auth framework alignment.
    """
    if not ctx.user_id or ctx.user_id == "anonymous":
        return ApiResponse(success=False, message="无认证", error_code=401)
    result = service.batch_add(
        [e.dict() for e in body.entries], created_by=ctx.user_id
    )
    return ApiResponse(success=True, data=WhitelistBatchResponse(**result))


# ---------------------------------------------------------------------------
# Internal endpoints (Bearer-token auth, for in-container notify sender)
# ---------------------------------------------------------------------------
from fastapi import HTTPException  # noqa: E402

from agentclaw.community.adapters.http.bot_dormant.auth import verify_dormant_internal_token  # noqa: E402
from agentclaw.community.adapters.http.bot_dormant.schemas import (  # noqa: E402
    MarkSentRequest,
    MarkSentResponse,
    OpsActivateOneRequest,
    OpsRecycleOneRequest,
    OpsUnfreezePassportOneRequest,
    PendingNotification,
    PendingNotificationsResponse,
)
from agentclaw.community.core.bot_dormant.internal_service import DormantInternalService  # noqa: E402
from agentclaw.community.core.bot_dormant.ops_service import DormantOpsService  # noqa: E402
from agentclaw.community.core.bot_dormant.service import DormantBotService  # noqa: E402


internal_router = APIRouter(
    prefix="/api/internal/dormant", tags=["bot-dormant-internal"]
)


@internal_router.get(
    "/pending-notifications", response_model=PendingNotificationsResponse
)
async def list_pending_notifications(
    limit: int = 200,
    dt: str | None = None,
    include_dry_run: bool = False,
    _: None = Depends(verify_dormant_internal_token),
    service: DormantInternalService = Injected(DormantInternalService),
) -> PendingNotificationsResponse:
    """Pull pending dormant notifications for the container-side sender.

    Query params:
      - limit:           max rows returned (default 200)
      - dt:              filter by 'YYYYMMDD'; defaults to all dates
      - include_dry_run: pre/dev only — set true to also receive dry_run=1
                         rows so the in-container sender can be tested
                         against the morning scan output without a real
                         recycle. Production should always omit this.
    """
    rows = service.list_pending(
        limit=limit, dt=dt, include_dry_run=include_dry_run,
    )
    return PendingNotificationsResponse(
        data=[PendingNotification(**r) for r in rows],
        total=len(rows),
    )


@internal_router.post("/mark-sent", response_model=MarkSentResponse)
async def mark_notification_sent(
    body: MarkSentRequest,
    _: None = Depends(verify_dormant_internal_token),
    service: DormantInternalService = Injected(DormantInternalService),
) -> MarkSentResponse:
    """Container side reports per-notification send result."""
    try:
        outcome = service.mark_sent(
            notify_log_id=body.id,
            success=body.success,
            error_msg=body.error_msg,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="notify_log id not found")
    return MarkSentResponse(ok=True, status=outcome)


@internal_router.post("/recycle-one")
async def recycle_one(
    body: OpsRecycleOneRequest,
    response: Response,
    _: None = Depends(verify_dormant_internal_token),
    service: DormantOpsService = Injected(DormantOpsService),
) -> dict:
    """Ops-only helper: run exactly one bot through the dormant recycle path."""
    logger.info(
        "[dormant.ops.recycle_one] request bot_id=%s owner_id=%s dry_run=%s reason=%s",
        body.bot_id, body.owner_id, body.dry_run, body.reason,
    )
    try:
        data = await run_in_threadpool(  # allow-run-in-threadpool: synchronous ops admission
            service.recycle_one,
            bot_id=body.bot_id,
            owner_id=body.owner_id,
            dry_run=body.dry_run,
            reason=body.reason,
        )
        if data.get("operation_id") is not None:
            response.status_code = 202
        return {"ok": True, "data": data}
    except BotNotFoundError as e:
        raise HTTPException(status_code=404, detail="Bot not found") from e
    except BotInvalidLifecycleStateError as e:
        raise HTTPException(status_code=409, detail="Bot lifecycle is busy or incompatible") from e
    except RecycleUnavailable as e:
        raise HTTPException(status_code=503, detail="Recycle acceptance unavailable") from e
    except (ValueError, BotOperationNotAllowedError) as e:
        logger.warning(
            "[dormant.ops.recycle_one] rejected bot_id=%s owner_id=%s error=%s",
            body.bot_id, body.owner_id, e,
        )
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception(
            "[dormant.ops.recycle_one] failed bot_id=%s owner_id=%s",
            body.bot_id, body.owner_id,
        )
        raise HTTPException(status_code=500, detail=str(e)) from e


@internal_router.get("/bots/{bot_id}/recycle-operations/{operation_id}")
async def get_recycle_operation(
    bot_id: str,
    operation_id: str,
    owner_id: str = Query(...),
    _: None = Depends(verify_dormant_internal_token),
    service: BotDormantRecycleOperationProtocol = Injected(BotDormantRecycleOperationProtocol),
) -> dict:
    """Read the same latest operation as OpenAPI; HTTP 200 is not task success."""
    try:
        data = await run_in_threadpool(  # allow-run-in-threadpool: synchronous Protocol method
            service.get_operation,
            bot_id=bot_id, owner_id=owner_id, operation_id=operation_id,
        )
        return {"ok": True, "data": data}
    except BotNotFoundError as e:
        raise HTTPException(status_code=404, detail="Recycle operation not found") from e
    except Exception as e:
        logger.exception("[dormant.ops.get_recycle_operation] failed bot_id=%s", bot_id)
        raise HTTPException(status_code=500, detail="Unable to read recycle operation") from e


@internal_router.post("/unfreeze-passport-one")
async def unfreeze_passport_one(
    body: OpsUnfreezePassportOneRequest,
    _: None = Depends(verify_dormant_internal_token),
    service: DormantOpsService = Injected(DormantOpsService),
) -> dict:
    """Ops-only helper: bring one Bot passport online without activation."""
    logger.info(
        "[dormant.ops.unfreeze_passport_one] request "
        "bot_id=%s owner_id=%s reason=%s",
        body.bot_id,
        body.owner_id,
        body.reason,
    )
    try:
        data = service.unfreeze_passport_one(
            bot_id=body.bot_id,
            owner_id=body.owner_id,
            reason=body.reason,
        )
        return {"ok": True, "data": data}
    except Exception as e:
        logger.exception(
            "[dormant.ops.unfreeze_passport_one] failed "
            "bot_id=%s owner_id=%s reason=%s",
            body.bot_id,
            body.owner_id,
            body.reason,
        )
        raise HTTPException(status_code=500, detail=str(e)) from e


@internal_router.post("/activate-one")
async def activate_one(
    body: OpsActivateOneRequest,
    _: None = Depends(verify_dormant_internal_token),
    service: ActivateBotService = Injected(ActivateBotService),
) -> dict:
    """Ops-only helper: reuse the normal RECYCLED bot activation path."""
    logger.info(
        "[dormant.ops.activate_one] request bot_id=%s owner_id=%s nick_name=%s",
        body.bot_id, body.owner_id, body.nick_name,
    )
    try:
        data = service.activate(
            bot_id=body.bot_id,
            owner_id=body.owner_id,
            owner_name=body.nick_name,
        )
        message = (
            "Bot 已激活" if data.status == "ACTIVE" else "激活中，请稍候"
        )
        return {
            "ok": True,
            "data": {"status": data.status, "message": message},
        }
    except (BotInvalidLifecycleStateError, BotOperationNotAllowedError) as e:
        logger.warning(
            "[dormant.ops.activate_one] rejected bot_id=%s owner_id=%s error=%s",
            body.bot_id, body.owner_id, e,
        )
        detail = (
            f"Bot 必须处于回收状态才能激活，当前状态: {e.current_status}"
            if isinstance(e, BotInvalidLifecycleStateError)
            else str(e)
        )
        raise HTTPException(status_code=400, detail=detail) from e
    except Exception as e:
        logger.exception(
            "[dormant.ops.activate_one] failed bot_id=%s owner_id=%s",
            body.bot_id, body.owner_id,
        )
        raise HTTPException(status_code=500, detail=str(e)) from e


# ---------------------------------------------------------------------------
# Internal: manual scan trigger (test/debug only — same token, no rate limit)
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402
import threading  # noqa: E402
import uuid  # noqa: E402

from agentclaw.community.utils.avernet_tenant import bind_current_avernet_tenant  # noqa: E402


def _run_scan_in_thread(
    service: DormantBotService,
    env: str,
    lock_token: str,
    dry_run: bool,
    run_id: str,
) -> None:
    """Execute a manual scan on a dedicated daemon thread with its own event loop.

    Matches DormantBotLifecycle._run_scan so sync DB/RPC calls inside
    process_run never block the FastAPI main event loop. Lock renewal and
    release live inside process_run_with_lock's try/finally, with a fallback
    release if asyncio.run fails before entering process_run_with_lock.
    """
    entered = False
    try:
        async def _runner() -> None:
            nonlocal entered
            entered = True
            await service.process_run_with_lock(
                env=env,
                lock_token=lock_token,
                dry_run=dry_run,
                run_id=run_id,
            )

        asyncio.run(_runner())
    except Exception:
        logger.exception(
            "[trigger-scan] background process_run crashed run_id=%s", run_id,
        )
    finally:
        if not entered:
            service.release_scan_lock(env, lock_token)


@internal_router.post("/trigger-scan")
async def trigger_scan_now(
    dry_run: bool | None = None,
    _: None = Depends(verify_dormant_internal_token),
    service: DormantBotService = Injected(DormantBotService),
) -> dict:
    """Manually fire one dormant-bot scan (fire-and-forget).

    Returns immediately with the run_id. Shares the database-backed distributed
    scan lock (``ac_bot_restart_lock``, ``(__system__, dormant_scan)``) with
    the scheduled cron; returns 409 when another scan is already running.

    Query params:
      - dry_run: override ac_common_config scan_policy.dry_run for this single run only.
                 Omit to read dynamic scan_policy from ac_common_config.

    Auth: same Bearer token as the other /api/internal/dormant/* endpoints.
    """
    # Resolve policy before acquiring the distributed lock so policy errors
    # never leak the 1800s scan lease.
    effective_dry_run = service.is_dry_run() if dry_run is None else dry_run

    acquired = service.acquire_scan_lock(holder="dormant_scan:manual")
    if acquired is None:
        raise HTTPException(
            status_code=409,
            detail="Dormant scan is already in progress",
        )
    lock_env, lock_token = acquired
    run_id = str(uuid.uuid4())

    # Fire-and-forget on a dedicated daemon thread (matching lifecycle.py)
    # so sync DB/RPC work inside process_run never blocks FastAPI's event loop.
    try:
        thread = threading.Thread(
            target=bind_current_avernet_tenant(_run_scan_in_thread),
            args=(service, lock_env, lock_token, effective_dry_run, run_id),
            name=f"dormant-trigger-scan-{run_id[:8]}",
            daemon=True,
        )
        thread.start()
    except Exception:
        service.release_scan_lock(lock_env, lock_token)
        raise
    logger.info(
        "[trigger-scan] dispatched background run_id=%s dry_run=%s",
        run_id, effective_dry_run,
    )

    return {
        "ok": True,
        "run_id": run_id,
        "dry_run": effective_dry_run,
        "message": (
            "scan dispatched; grep log for 'dormant.run="
            + run_id
            + "' or poll ac_bot_dormant_check_audit for progress"
        ),
    }
