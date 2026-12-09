"""Publish REST API routes.

Exposes PublishService methods as HTTP endpoints.

Endpoints:
- POST /api/v1/publishes - Create a new publish
- GET /api/v1/publishes/{publish_id} - Get publish details
- GET /api/v1/publishes/{publish_id}/progress - Get publish progress
- POST /api/v1/publishes/{publish_id}/submit - Submit for approval
- POST /api/v1/publishes/{publish_id}/approve - Approve current stage
- POST /api/v1/publishes/{publish_id}/reject - Reject publish
- POST /api/v1/publishes/{publish_id}/revoke - Revoke publish
- POST /api/v1/publishes/{publish_id}/execute - Execute current stage
- POST /api/v1/publishes/{publish_id}/complete - Complete publish
- POST /api/v1/publishes/{publish_id}/retry - Retry failed publish (recovery)

Callback endpoints (``/api/v1/publish`` prefix, no publish_id in path):
- POST /api/v1/publish/device-callback - Handle device start-hook callback from
  async workers or external systems. Body: ``DeviceCallbackRequest``. Idempotent;
  404 if device_uuid not found.
- POST /api/v1/publish/teclaw-callback - Handle async-task callback from the
  TeClaw platform. Body: ``TeclawCallbackRequest``. Converts to
  ``DeviceCallbackRequest`` and delegates to ``handle_device_callback``.
  Idempotent; 404 if device not found; 400 if callback_context missing keys.
"""

from typing import Annotated, Any

from dependency_injector.wiring import inject
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from secbaas.community.api import ApiResponse, BaseRequest
from secbaas.community.api.bot_manage import BotStartProgressResponse
from secbaas.community.api.bot_runtime import (
    BotFetchStartProgressDispatcher,
)
from secbaas.community.api.publish_manage import (
    DeviceCallbackRequest,
    PublishConfig,
    PublishNotFoundError,
    PublishProgressResponse,
    PublishResponse,
    PublishService,
    PublishType,
)
from secbaas.community.bootstrap import ApplicationContainer, Provide
from secbaas.community.logger import get_logger

from .start_progress_error_handler import (
    _map_start_progress_error,
)

logger = get_logger("router")

router = APIRouter(prefix="/api/v1/publishes", tags=["发布管理"])


# ==============================================================================
# Request/Response Models
# ==============================================================================


class ErrorResponse(BaseModel):
    """Error response model."""

    error_code: str
    message: str


class CreatePublishRequest(BaseRequest):
    """Request model for creating a new publish."""

    bot_id: int = Field(..., gt=0, description="Bot ID to publish")
    publish_type: PublishType = Field(..., description="Type of publish operation")
    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User creating the publish",
    )
    config: PublishConfig | None = Field(
        default=None,
        description="Optional stage/drain config override",
    )


class ApproveRequest(BaseRequest):
    """Request model for approving a publish stage."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User approving the publish",
    )
    comment: str | None = Field(
        default=None,
        max_length=512,
        description="Optional approval comment",
    )


class RejectRequest(BaseRequest):
    """Request model for rejecting a publish."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User rejecting the publish",
    )
    reason: str = Field(
        ...,
        min_length=1,
        max_length=512,
        description="Reason for rejection",
    )


class RevokeRequest(BaseRequest):
    """Request model for revoking a publish."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User revoking the publish",
    )
    reason: str | None = Field(
        default=None,
        max_length=512,
        description="Optional reason for revocation",
    )


class ExecuteRequest(BaseRequest):
    """Request model for executing a publish stage."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User executing the stage",
    )


class CompleteRequest(BaseRequest):
    """Request model for completing a publish."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User completing the publish",
    )


class RetryRequest(BaseRequest):
    """Request model for retrying a failed publish."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User retrying the publish",
    )
    config: PublishConfig | None = Field(
        default=None,
        description="Optional new config (uses original if not provided)",
    )


class RetryDeviceRequest(BaseRequest):
    """Request model for retrying one failed device inside a publish."""

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User performing the device retry",
    )
    max_manual_retries: int = Field(
        default=3,
        ge=1,
        le=10,
        description=(
            "Cap on operator-authorized retries for this record, independent of "
            "the publish's automatic publish_max_retry_times budget"
        ),
    )


class SkipDeviceRequest(BaseRequest):
    """Request model for accepting (skipping) failed devices in a publish.

    ``reason`` is mandatory: skipping records a decision to let a publish finish
    with fewer working devices, so it must say why.
    """

    operator: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="User accepting the failure",
    )
    reason: str = Field(
        ...,
        min_length=1,
        max_length=512,
        description="Why this failure is being accepted",
    )


class DrainResultResponse(BaseModel):
    """Response model for drain/execute result."""

    success: bool = Field(
        ..., description="Whether the operation completed successfully"
    )
    sessions_remaining: int = Field(..., ge=0, description="Active sessions remaining")
    duration_seconds: float = Field(
        ..., ge=0, description="Operation duration in seconds"
    )
    timeout_reached: bool = Field(
        default=False, description="Whether timeout was reached"
    )


# ==============================================================================
# Endpoints
# ==============================================================================


@router.get(
    "/{publish_id}/start-progress",
    response_model=ApiResponse[BotStartProgressResponse],
    summary="Query bot device startup progress via publish ID",
    description=(
        "Query the container startup progress for a bot's active device using "
        "publish_id. Internally resolves publish_id to bot_uuid via "
        "PublishService.get_publish_bot_uuid() then delegates to "
        "BotFetchStartProgressDispatcher. Only supported on LOCAL platform."
    ),
)
@inject
async def get_publish_start_progress(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant for isolation")],
    device_affinity: Annotated[
        str | None,
        Query(
            description="Device affinity key for consistent hashing-based sticky device selection"
        ),
    ] = None,
    publish_service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
    dispatcher: BotFetchStartProgressDispatcher = Depends(
        Provide[ApplicationContainer.services.bot_fetch_start_progress_dispatcher]
    ),
) -> ApiResponse[BotStartProgressResponse]:
    """Query the container startup progress for a bot's active device via publish_id.

    Args:
        publish_id: Publish ID to look up
        tenant: Tenant for multi-tenancy isolation
        device_affinity: Optional affinity key for sticky device selection
        publish_service: Injected publish service for publish_id -> bot_uuid resolution
        dispatcher: Injected bot fetch-start-progress dispatcher

    Returns:
        BotStartProgressResponse with progress and optional extra fields

    Raises:
        HTTPException 404: Publish not found, bot not found, or no devices found
        HTTPException 501: Operation not supported for this platform
        HTTPException 404: No active devices available
        HTTPException 500: Internal error or PaaS error
    """
    logger.info(
        f"Fetching start progress via publish: publish_id={publish_id}, "
        f"tenant={tenant}, "
        f"device_affinity={device_affinity!r}"
    )

    bot_uuid: str | None = None
    try:
        bot_uuid = await publish_service.get_publish_bot_uuid(
            tenant=tenant, publish_id=publish_id
        )

        result = await dispatcher.dispatch_bot_fetch_start_progress(
            bot_uuid=bot_uuid,
            tenant=tenant,
            device_affinity=device_affinity,
        )

        logger.info(
            f"Start progress fetched via publish: publish_id={publish_id}, "
            f"bot_uuid={bot_uuid}, progress={result.progress}"
        )

        return ApiResponse(data=result)

    except Exception as e:
        raise _map_start_progress_error(e, bot_uuid=bot_uuid, publish_id=publish_id)


@router.post("", response_model=ApiResponse[PublishResponse])
@inject
async def create_publish(
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: CreatePublishRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Create a new publish operation.

    Creates a publish record with PENDING status (awaiting approval) and generates
    batch configuration based on publish type.

    Returns the created publish with ID and status.
    """
    publish = await service.create_publish(
        tenant=tenant,
        bot_id=request.bot_id,
        publish_type=request.publish_type,
        operator=request.operator,
        config=request.config,
        request_id=request.request_id,
    )
    return ApiResponse(data=publish)


@router.get(
    "/{publish_id}/progress", response_model=ApiResponse[PublishProgressResponse]
)
@inject
async def get_publish_progress(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    include_devices: Annotated[
        bool, Query(description="Include device-level details for retry")
    ] = False,
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishProgressResponse]:
    """Get detailed progress information for a publish operation.

    Returns aggregated progress statistics including:
    - Overall progress percentage
    - Stage-by-stage breakdown
    - Device operation counts (success/failure)
    - Timeline information
    - Device-level details (when include_devices=true)

    Use include_devices=true to get detailed device results for retry scenarios.
    """
    progress = await service.get_publish_progress(
        tenant=tenant,
        publish_id=publish_id,
        include_devices=include_devices,
    )

    if progress is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "PUBLISH_NOT_FOUND",
                "message": f"Publish not found or access denied: {publish_id}",
            },
        )

    return ApiResponse(data=progress)


@router.get("/{publish_id}", response_model=ApiResponse[PublishResponse])
@inject
async def get_publish(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Get publish details by ID."""
    publish = await service.get_publish(
        tenant=tenant,
        publish_id=publish_id,
    )

    if publish is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "PUBLISH_NOT_FOUND",
                "message": f"Publish not found or access denied: {publish_id}",
            },
        )

    return ApiResponse(data=publish)


@router.post("/{publish_id}/approve", response_model=ApiResponse[PublishResponse])
@inject
async def approve_stage(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: ApproveRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Approve current stage and proceed.

    - For PENDING status: transitions to ACTIVE
    - For APPROVING status: proceeds to next stage

    Returns updated publish status.
    """
    publish = await service.approve_stage(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
        comment=request.comment,
    )
    return ApiResponse(data=publish)


@router.post("/{publish_id}/reject", response_model=ApiResponse[PublishResponse])
@inject
async def reject_publish(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: RejectRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Reject a publish at an approval gate.

    Can only reject publishes in PENDING or APPROVING status.
    Transitions to REJECTED status.
    """
    publish = await service.reject_publish(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
        reason=request.reason,
    )
    return ApiResponse(data=publish)


@router.post("/{publish_id}/revoke", response_model=ApiResponse[PublishResponse])
@inject
async def revoke_publish(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: RevokeRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Revoke a publish after approval.

    Can only revoke publishes in APPROVING status.
    Transitions to REVOKED status.
    """
    publish = await service.revoke_publish(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
        reason=request.reason,
    )
    return ApiResponse(data=publish)


@router.post("/{publish_id}/execute", response_model=ApiResponse[DrainResultResponse])
@inject
async def execute_stage(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: ExecuteRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[DrainResultResponse]:
    """Execute current stage batches.

    Processes the current stage's pending batches with device drain
    and rolling update. Can only execute in ACTIVE status.

    Returns execution result including drain status.
    """
    result = await service.execute_stage(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
    )
    return ApiResponse(
        data=DrainResultResponse(
            success=result.success,
            sessions_remaining=result.sessions_remaining,
            duration_seconds=result.duration_seconds,
            timeout_reached=result.timeout_reached,
        )
    )


@router.post("/{publish_id}/complete", response_model=ApiResponse[PublishResponse])
@inject
async def complete_publish(
    publish_id: Annotated[int, Path(description="Publish ID")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: CompleteRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Mark publish as successfully completed.

    Transitions to SUCCESS status and increments bot version.
    Should be called after all stages are complete.
    """
    publish = await service.complete_publish(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
    )
    return ApiResponse(data=publish)


@router.post("/{publish_id}/retry", response_model=ApiResponse[PublishResponse])
@inject
async def retry_publish(
    publish_id: Annotated[int, Path(description="Original publish ID to retry")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: RetryRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[PublishResponse]:
    """Retry a failed publish by creating a new publish.

    Creates a new publish with the same bot_id, publish_type, and config
    as the original failed publish. The new publish starts in PENDING status.

    Only works for FAILED publishes. For other terminal states, create a new publish.
    """
    publish = await service.retry_publish(
        tenant=tenant,
        publish_id=publish_id,
        operator=request.operator,
        request_id=request.request_id,
        config=request.config,
    )
    return ApiResponse(data=publish)


# Error-code prefixes raised by PublishService.retry_device, mapped to HTTP codes.
_RETRY_DEVICE_ERROR_STATUS = {
    "PUBLISH_NOT_FOUND": 404,
    "DEVICE_NOT_IN_PUBLISH": 404,
    "PUBLISH_TERMINAL": 409,
    "RECORD_NOT_FAILED": 409,
    "PROVIDER_RETRY_UNSUPPORTED": 409,
    "MANUAL_RETRY_EXHAUSTED": 409,
}


@router.post(
    "/{publish_id}/devices/skip-failed",
    response_model=ApiResponse[dict[str, Any]],
)
@inject
async def skip_failed_publish_devices(
    publish_id: Annotated[int, Path(description="Publish ID whose devices to skip")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: SkipDeviceRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Accept every genuine failure of a publish so it can continue.

    Bulk counterpart of ``.../devices/{device_uuid}/skip``. Skipped devices keep
    their FAILED status; only the publish records become SKIPPED, which stops
    them from blocking their batches. Reports ``skipped`` and ``failed``
    per device; one refusal never aborts the rest.
    """
    try:
        result = await service.skip_failed_devices(
            tenant=tenant,
            publish_id=publish_id,
            operator=request.operator,
            reason=request.reason,
        )
        return ApiResponse(data=result)
    except ValueError as exc:
        code, _, detail = str(exc).partition(": ")
        if code not in _RETRY_DEVICE_ERROR_STATUS:
            raise
        raise HTTPException(
            status_code=_RETRY_DEVICE_ERROR_STATUS[code],
            detail={"error_code": code, "message": detail or code},
        )


@router.post(
    "/{publish_id}/devices/{device_uuid}/skip",
    response_model=ApiResponse[dict[str, Any]],
)
@inject
async def skip_publish_device(
    publish_id: Annotated[int, Path(description="Publish ID containing the device")],
    device_uuid: Annotated[str, Path(description="Device UUID to skip")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: SkipDeviceRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Accept one failed device's failure so the publish can continue.

    The device stays FAILED and no provisioning happens; the publish record
    becomes SKIPPED so its batch can complete and later batches can run.
    """
    try:
        result = await service.skip_device(
            tenant=tenant,
            publish_id=publish_id,
            device_uuid=device_uuid,
            operator=request.operator,
            reason=request.reason,
        )
        return ApiResponse(data=result)
    except ValueError as exc:
        code, _, detail = str(exc).partition(": ")
        if code not in _RETRY_DEVICE_ERROR_STATUS:
            raise
        raise HTTPException(
            status_code=_RETRY_DEVICE_ERROR_STATUS[code],
            detail={"error_code": code, "message": detail or code},
        )


@router.post(
    "/{publish_id}/devices/retry-failed",
    response_model=ApiResponse[dict[str, Any]],
)
@inject
async def retry_failed_publish_devices(
    publish_id: Annotated[int, Path(description="Publish ID whose devices to retry")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: RetryDeviceRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Retry every failed device of a publish.

    Bulk counterpart of ``POST /{publish_id}/devices/{device_uuid}/retry``: it
    applies the same operator-authorized retry to each failed device and reports
    a per-device outcome. One device being refused never aborts the others, so
    the response distinguishes what was accepted from what was skipped and why.
    """
    try:
        result = await service.retry_failed_devices(
            tenant=tenant,
            publish_id=publish_id,
            operator=request.operator,
            max_manual_retries=request.max_manual_retries,
        )
        return ApiResponse(data=result)
    except ValueError as exc:
        code, _, detail = str(exc).partition(": ")
        if code not in _RETRY_DEVICE_ERROR_STATUS:
            raise
        raise HTTPException(
            status_code=_RETRY_DEVICE_ERROR_STATUS[code],
            detail={"error_code": code, "message": detail or code},
        )


@router.post(
    "/{publish_id}/devices/{device_uuid}/retry",
    response_model=ApiResponse[dict[str, Any]],
)
@inject
async def retry_publish_device(
    publish_id: Annotated[int, Path(description="Publish ID containing the device")],
    device_uuid: Annotated[str, Path(description="Device UUID to retry")],
    tenant: Annotated[str, Query(description="Tenant name")] = ...,  # type: ignore[assignment]
    request: RetryDeviceRequest = ...,  # type: ignore[assignment]
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Retry one failed device inside an existing publish.

    Re-provisions only the named device through the same per-device
    orchestrator the automatic retry path uses, instead of rebuilding the whole
    publish. The retry budget is operator-authorized and independent of
    ``publish_max_retry_times``, so a publish with automatic retry disabled
    (the default) can still be recovered.

    Once the device reports success and no real failure remains in the stage,
    the publish is reconciled back from ``FAILED`` and continues advancing.
    """
    try:
        result = await service.retry_device(
            tenant=tenant,
            publish_id=publish_id,
            device_uuid=device_uuid,
            operator=request.operator,
            max_manual_retries=request.max_manual_retries,
        )
        return ApiResponse(data=result)
    except ValueError as exc:
        code, _, detail = str(exc).partition(": ")
        if code not in _RETRY_DEVICE_ERROR_STATUS:
            raise
        raise HTTPException(
            status_code=_RETRY_DEVICE_ERROR_STATUS[code],
            detail={"error_code": code, "message": detail or code},
        )


# Separate router for device callback (different prefix, no publish_id in path)
callback_router = APIRouter(prefix="/api/v1/publish", tags=["发布管理"])


class TeclawCallbackData(BaseModel):
    schema_version: int = Field(..., description="TeClaw envelope schema version")
    callback_context: dict[str, Any] = Field(
        ...,
        description="Echo of the callback_context BaaS sent at initial POST — carries device_uuid, publish_id, tenant",
    )
    task_id: str = Field(..., description="TeClaw-side task ID for async correlation")
    operation: str = Field(
        ..., description="emergencyOnline operation: CREATE / UPDATE / DELETE"
    )
    task_status: str = Field(
        ..., description="Terminal status: SUCCESS / FAILED / DELETED / etc."
    )
    bot_id: str | None = Field(default=None)
    version: int | None = Field(default=None)
    logical_id: str | None = Field(default=None)
    stage: str | None = Field(default=None)
    tenant: str | None = Field(default=None)
    env: str | None = Field(default=None)
    cluster: str | None = Field(default=None)


class TeclawCallbackRequest(BaseModel):
    success: bool = Field(..., description="True if the async operation succeeded")
    data: TeclawCallbackData = Field(..., description="Inner payload")
    error: str | None = Field(default=None)
    error_code: str | None = Field(default=None)


@callback_router.post("/device-callback", response_model=ApiResponse[dict[str, Any]])
@inject
async def device_callback(
    request: DeviceCallbackRequest,
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Handle device start hook callback.

    Receives start hook execution results from async workers or external systems.
    Drives the state update chain: device → publish_record → batch → publish → bot.

    Idempotent: ignores callbacks for already-processed records.
    Returns 404 if device_uuid not found.
    """
    try:
        result = await service.handle_device_callback(request)
        return ApiResponse(data=result)
    except Exception as e:
        if "not found" in str(e).lower():
            raise HTTPException(
                status_code=404,
                detail={
                    "error_code": "DEVICE_NOT_FOUND",
                    "message": str(e),
                },
            )
        raise


@callback_router.post("/teclaw-callback", response_model=ApiResponse[dict[str, Any]])
@inject
async def teclaw_callback(
    request: TeclawCallbackRequest,
    service: PublishService = Depends(
        Provide[ApplicationContainer.services.publish_service]
    ),
) -> ApiResponse[dict[str, Any]]:
    """Handle async-task callback from the TeClaw platform.

    Converts the TeClaw callback envelope to a ``DeviceCallbackRequest`` and
    delegates to ``service.handle_device_callback`` for the publish_record
    PROCESSING→SUCCESS|FAILED transition, device status update, and
    batch/stage cascade. Idempotency is provided by the publish_record
    PROCESSING guard in ``handle_device_callback``.

    See design.md D3 (callback envelope).
    """
    data = request.data
    ctx = data.callback_context or {}
    device_uuid = ctx.get("device_uuid")
    publish_id_raw = ctx.get("publish_id")
    tenant = ctx.get("tenant")

    if not device_uuid:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "INVALID_CALLBACK_CONTEXT",
                "message": "callback.data.callback_context must contain 'device_uuid'",
            },
        )
    if not publish_id_raw:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "INVALID_CALLBACK_CONTEXT",
                "message": "callback.data.callback_context must contain 'publish_id'",
            },
        )
    if not tenant:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "INVALID_CALLBACK_CONTEXT",
                "message": "callback.data.callback_context must contain 'tenant'",
            },
        )
    try:
        publish_id = int(publish_id_raw)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "INVALID_CALLBACK_CONTEXT",
                "message": f"callback.data.callback_context.publish_id is not an integer: {publish_id_raw!r}",
            },
        )

    device_callback_request = DeviceCallbackRequest(
        device_uuid=device_uuid,
        publish_id=publish_id,
        event_type="start",
        result_status="SUCCESS" if request.success else "FAILED",
        stderr=request.error if not request.success else None,
        tenant=tenant,
    )

    try:
        result = await service.handle_device_callback(device_callback_request)
        return ApiResponse(data=result)
    except PublishNotFoundError as e:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "DEVICE_NOT_FOUND",
                "message": str(e),
            },
        )
    except Exception as e:
        if "not found" in str(e).lower():
            raise HTTPException(
                status_code=404,
                detail={
                    "error_code": "DEVICE_NOT_FOUND",
                    "message": str(e),
                },
            )
        raise
