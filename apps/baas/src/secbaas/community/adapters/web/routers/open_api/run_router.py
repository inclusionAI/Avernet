"""Open API Run Router

Provides Open API endpoints for single-turn conversations.
"""

import time
from typing import Any

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, HTTPException, status

from secbaas.community.adapters.web.routers.open_api.dependencies import (
    get_bot_chat_context,
    prepare_caller_identity_metadata,
    validate_api_key,
)
from secbaas.community.adapters.web.routers.open_api.model import (
    ExtraInfo,
    RunAbortResponse,
    RunAbortResponseData,
    RunRequest,
    RunResponse,
    RunResponseData,
    RunResultData,
    RunResultResponse,
    RunResultResponseData,
)
from secbaas.community.adapters.web.session_id import extract_response_session_id
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_runtime import (
    BotBindingNotFoundError,
    BotChatContext,
    BotNotAvailableError,
    BotNotFoundError,
    BotRunAbortService,
    BotRunner,
    BotServiceError,
    TooManyRequestsError,
)
from secbaas.community.api.open_api import OpenAPICode
from secbaas.community.bootstrap import ApplicationContainer
from secbaas.community.logger import get_logger

logger = get_logger("router-open-api")

router = APIRouter(prefix="/openapi/v1", tags=["runs"])


async def _execute_run_chat(
    *,
    request: RunRequest,
    api_key_record: APIKeyRecord,
    context: BotChatContext,
    bot_runner: BotRunner,
    metadata: dict[str, Any],
) -> RunResponse:
    """Run one single-turn conversation and build the success response."""
    logger.info(
        f"run_chat: bot_id={api_key_record.app_id}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )
    t_start = time.monotonic()
    run_id = await bot_runner.chat(
        bot_id=api_key_record.app_id,
        message=request.message,
        context=context,
        metadata=metadata,
    )
    elapsed_ms = (time.monotonic() - t_start) * 1000
    logger.info(
        f"run_chat success: bot_id={api_key_record.app_id}, run_id={run_id}, "
        f"elapsed={elapsed_ms:.1f}ms"
    )
    return RunResponse(code=0, message="success", data=RunResponseData(run_id=run_id))


@router.post(
    "/runs",
    response_model=RunResponse,
    summary="Single-turn conversation",
    description="Invoke a Bot for a single-turn conversation using a Bearer Token-authenticated API Key",
    responses={
        200: {"description": "Conversation successful"},
        400: {"description": "Invalid parameters"},
        401: {"description": "Authentication failed"},
        404: {"description": "Bot not found"},
        409: {"description": "Bot unavailable"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def run_chat(
    request: RunRequest,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
) -> RunResponse:
    """Single-turn conversation endpoint

    Args:
        request: Conversation request
        api_key_record: Record from API Key validation, containing bot_id (app_id), api_key_prefix, etc.
        context: Request context (identity authentication, caller info, etc.)
        bot_runner: BotRunner instance

    Returns:
        RunResponse: Conversation response
    """
    # Gate the acting-user identity before the catch-all: its HTTPException
    # (400/403) is a client contract error, never a 500.
    metadata = prepare_caller_identity_metadata(request.metadata, context)

    try:
        return await _execute_run_chat(
            request=request,
            api_key_record=api_key_record,
            context=context,
            bot_runner=bot_runner,
            metadata=metadata,
        )

    except BotBindingNotFoundError as e:
        logger.warning(
            f"run_chat binding not found: bot_id={api_key_record.app_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": 60001, "message": str(e)},
        )
    except TooManyRequestsError as e:
        logger.warning(
            f"run_chat too many requests: bot_id={api_key_record.app_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": 42901, "message": str(e)},
        )
    except BotNotFoundError as e:
        logger.warning(
            f"run_chat bot not found: bot_id={api_key_record.app_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotNotAvailableError as e:
        logger.warning(
            f"run_chat bot not available: bot_id={api_key_record.app_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        logger.error(
            f"run_chat bot service error: bot_id={api_key_record.app_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except HTTPException:
        # Preserve contract-level 400/403 raised inside the try (for example by
        # bot_runner validation) instead of masking them as 500.
        raise
    except Exception as e:
        logger.error(
            f"run_chat unexpected error: bot_id={api_key_record.app_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": 50001, "message": f"Internal server error: {str(e)}"},
        )


@router.get(
    "/runs/{run_id}",
    response_model=RunResultResponse,
    summary="Query conversation result",
    description="Query the execution result of a conversation task by run_id",
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        404: {"description": "Run not found"},
    },
)
@inject
async def get_run_result(
    run_id: str,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
) -> RunResultResponse:
    """Query conversation result endpoint

    Args:
        run_id: Run ID
        api_key_record: Record from API Key validation
        bot_runner: BotRunner instance

    Returns:
        RunResultResponse: Run result response
    """
    try:
        logger.info(
            f"get_run_result: run_id={run_id}, api_key_prefix={api_key_record.api_key_prefix}"
        )

        run_info = bot_runner.get_result(run_id)

        # Verify run ownership to prevent horizontal privilege escalation
        if (
            run_info.api_key_prefix != api_key_record.api_key_prefix
            or run_info.bot_id != api_key_record.app_id
        ):
            logger.warning(
                f"get_run_result ownership mismatch: run_id={run_id}, "
                f"expected api_key_prefix={api_key_record.api_key_prefix}/bot_id={api_key_record.app_id}, "
                f"actual api_key_prefix={run_info.api_key_prefix}/bot_id={run_info.bot_id}"
            )
            return RunResultResponse(
                code=OpenAPICode.BUSINESS_ERROR,
                message=f"Run not found: {run_id}",
                data=None,
            )

        # Build result data
        result_data = None
        if run_info.result_content:
            extra = None
            if run_info.result_extra:
                extra = ExtraInfo(usage=run_info.result_extra.get("usage"))
            result_data = RunResultData(
                content=run_info.result_content,
                extra=extra,
            )

        session_id = extract_response_session_id(
            run_info.metadata, run_info.result_extra
        )

        logger.info(
            f"get_run_result success: run_id={run_id}, status={run_info.status}"
        )

        return RunResultResponse(
            code=0,
            message="success",
            data=RunResultResponseData(
                run_id=run_info.run_id,
                bot_id=run_info.bot_id,
                session_id=session_id,
                status=run_info.status,
                created_at=run_info.gmt_create,
                completed_at=run_info.completed_at,
                result=result_data,
                error=run_info.error,
            ),
        )

    except KeyError:
        logger.warning(f"get_run_result not found: run_id={run_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 40401, "message": f"Run not found: {run_id}"},
        )


@router.post(
    "/runs/{run_id}/abort",
    response_model=RunAbortResponse,
    summary="Abort conversation run",
    description="Best-effort abort a running conversation by run_id",
    responses={
        200: {"description": "Abort request accepted"},
        401: {"description": "Authentication failed"},
        404: {"description": "Run not found"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def abort_run(
    run_id: str,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    bot_run_abort_service: BotRunAbortService = Depends(
        Provide[ApplicationContainer.services.bot_run_abort_service]
    ),
) -> RunAbortResponse:
    """Abort run endpoint

    Args:
        run_id: Run ID
        api_key_record: Record from API Key validation
        bot_runner: BotRunner instance

    Returns:
        RunAbortResponse: Abort response
    """
    try:
        logger.info(
            f"abort_run: run_id={run_id}, "
            f"api_key_prefix={api_key_record.api_key_prefix}"
        )

        run_info = bot_runner.get_result(run_id)

        # Verify run ownership to prevent horizontal privilege escalation
        if (
            run_info.api_key_prefix != api_key_record.api_key_prefix
            or run_info.bot_id != api_key_record.app_id
        ):
            logger.warning(
                f"abort_run ownership mismatch: run_id={run_id}, "
                f"expected api_key_prefix={api_key_record.api_key_prefix}/"
                f"bot_id={api_key_record.app_id}, "
                f"actual api_key_prefix={run_info.api_key_prefix}/"
                f"bot_id={run_info.bot_id}"
            )
            return RunAbortResponse(
                code=OpenAPICode.BUSINESS_ERROR,
                message=f"Run not found: {run_id}",
                data=None,
            )

        # Extract session_id from the run record
        if run_info.metadata and "session_id" in run_info.metadata:
            session_id = run_info.metadata.get("session_id", "")
        elif run_info.result_extra and "session_id" in run_info.result_extra:
            session_id = run_info.result_extra.get("session_id", "")
        else:
            session_id = ""

        await bot_run_abort_service.abort_run(run_id)

        logger.info(f"abort_run accepted: run_id={run_id}, session_id={session_id}")

        return RunAbortResponse(
            code=0,
            message="success",
            data=RunAbortResponseData(ok=True),
        )

    except KeyError:
        logger.warning(f"abort_run not found: run_id={run_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 40401, "message": f"Run not found: {run_id}"},
        )
    except Exception as e:
        logger.error(
            f"abort_run unexpected error: run_id={run_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": 50001, "message": f"Internal server error: {str(e)}"},
        )
