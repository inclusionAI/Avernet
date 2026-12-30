"""Open API Message Router — message delivery endpoints."""

import json
import time
from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import StreamingResponse

from secbaas.community.adapters.web.rate_limit import (
    build_rate_limit_http_exception,
)
from secbaas.community.adapters.web.routers.open_api.dependencies import (
    check_message_rate_limit,
    get_bot_chat_context,
    normalize_bot_id,
    validate_api_key,
    validate_policy,
)
from secbaas.community.adapters.web.routers.open_api.model import (
    ExtraInfo,
    InteractionResolveAcceptedPayload,
    InteractionResolveEnvelope,
    InteractionResolveError,
    InteractionResolveErrorEnvelope,
    InteractionResolveResponse,
    InteractionResolveSuccessEnvelope,
    MessageAbortResponse,
    MessageAbortResponseData,
    MessagePollResponse,
    MessagePollResponseData,
    MessageRequest,
    MessageResponse,
    MessageResponseData,
    MessageResultData,
    StreamMessageRequest,
)
from secbaas.community.adapters.web.session_id import extract_response_session_id
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_interaction import (
    BotInteractionService,
    InteractionResolution,
    InteractionServiceError,
)
from secbaas.community.api.bot_runtime import (
    BotBindingNotFoundError,
    BotChatContext,
    BotNotAvailableError,
    BotNotFoundError,
    BotRateLimitError,
    BotRunAbortService,
    BotRunAlreadyTerminatedError,
    BotRunner,
    BotServiceError,
    TooManyRequestsError,
)
from secbaas.community.api.open_api import OpenAPICode, get_code_message
from secbaas.community.api.sse import (
    SseConverterFactory,
    SseEvent,
    convert_chunks_to_sse,
    with_sse_heartbeat,
)
from secbaas.community.bootstrap import ApplicationContainer
from secbaas.community.logger import get_logger
from secbaas.community.spi.eval_env import EvalSessionLog

from .eval_selectors import (
    MessageEvalEnvDep,
    confirm_abort_eval_env,
    evaluation_metadata,
)

logger = get_logger("router-open-api")


router = APIRouter(prefix="/openapi/v1", tags=["messages"])


@router.post(
    "/messages",
    response_model=MessageResponse,
    summary="Message delivery",
    description="Deliver a message to a specified Bot using a Bearer Token-authenticated API Key",
    responses={
        200: {"description": "Delivery successful"},
        400: {"description": "Invalid parameters"},
        401: {"description": "Authentication failed"},
        404: {"description": "Bot not found"},
        409: {"description": "Bot unavailable"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def deliver_message(
    request: MessageRequest,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    _: None = Depends(check_message_rate_limit),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_session_log: EvalSessionLog = Depends(
        Provide[ApplicationContainer.services.eval_session_log]
    ),
    x_eval_id: Annotated[str | None, Header(alias="X-Eval-Id")] = None,
    eval_env: MessageEvalEnvDep = None,
) -> MessageResponse:
    """Message delivery endpoint

    Args:
        request: Message delivery request
        api_key_record: Record obtained from API Key validation
        context: Request context (identity authentication, caller info, etc.)
        bot_runner: BotRunner instance

    Returns:
        MessageResponse: Message delivery response
    """
    if api_key_record.app_type not in ("system", "app"):
        logger.warning(f"deliver_message forbidden: app_type={api_key_record.app_type}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": OpenAPICode.FORBIDDEN,
                "message": get_code_message(OpenAPICode.FORBIDDEN),
            },
        )

    bot_id = normalize_bot_id(request.bot_id)

    bot_id = validate_policy(api_key_record, bot_id)

    # 注入 eval 路由 Header 到 metadata — 委托 EvalSessionLogProtocol Plugin
    metadata = evaluation_metadata(
        request.metadata or {}, eval_session_log, x_eval_id, eval_env
    )
    callback = None
    if request.callback_url is not None:
        metadata["callback_url"] = request.callback_url
        callback = "http_callback"

    logger.info(
        f"deliver_message: bot_id={bot_id}, app_id={api_key_record.app_id}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )

    try:
        t_start = time.monotonic()
        message_id, inner_session_id = await bot_runner.deliver_message(
            bot_id=bot_id,
            message=request.message,
            context=context,
            metadata=metadata,
            callback=callback,
            message_id=request.message_id,
            attachments=[a.to_domain() for a in request.attachments or []],
        )
        elapsed_ms = (time.monotonic() - t_start) * 1000

        logger.info(
            f"deliver_message success: bot_id={bot_id}, message_id={message_id}, "
            f"session_id={inner_session_id}, elapsed={elapsed_ms:.1f}ms"
        )

        if inner_session_id is None:
            return MessageResponse(
                code=OpenAPICode.BUSINESS_ERROR,
                message="Session not exist",
                data=MessageResponseData(message_id=message_id),
            )

        return MessageResponse(
            code=0,
            message="success",
            data=MessageResponseData(
                message_id=message_id, session_id=inner_session_id
            ),
        )

    except BotNotFoundError as e:
        logger.warning(f"deliver_message bot not found: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except (BotRateLimitError, TooManyRequestsError) as e:
        logger.warning(f"deliver_message rate limited: bot_id={bot_id}, error={e}")
        raise build_rate_limit_http_exception(e)
    except BotNotAvailableError as e:
        logger.warning(f"deliver_message bot not available: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": 60001, "message": str(e)},
        )
    except BotBindingNotFoundError as e:
        logger.warning(f"deliver_message binding not found: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        logger.error(f"deliver_message bot service error: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except Exception as e:
        logger.error(
            f"deliver_message unexpected error: bot_id={bot_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": 50001, "message": f"Internal server error: {str(e)}"},
        )


@router.post(
    "/messages/stream",
    summary="Streaming message delivery",
    description="Deliver a message to a specified Bot using a Bearer Token-authenticated API Key, returning results as an SSE stream",
    response_model=None,
    responses={
        200: {"description": "Stream delivery successful"},
        400: {"description": "Invalid parameters"},
        401: {"description": "Authentication failed"},
        403: {"description": "Forbidden"},
        404: {"description": "Bot not found"},
        429: {"description": "Too many requests"},
        409: {"description": "Bot unavailable"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def deliver_message_stream(
    request: StreamMessageRequest,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    _: None = Depends(check_message_rate_limit),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    converter_factory: SseConverterFactory = Depends(
        Provide[ApplicationContainer.services.stream_converter_factory]
    ),
    eval_session_log: EvalSessionLog = Depends(
        Provide[ApplicationContainer.services.eval_session_log]
    ),
    x_eval_id: Annotated[str | None, Header(alias="X-Eval-Id")] = None,
    eval_env: MessageEvalEnvDep = None,
) -> StreamingResponse:
    """Streaming message delivery endpoint

    Uses the same authentication and validation logic as deliver_message,
    but calls deliver_message_stream to obtain an AsyncIterator[StreamChunk]
    and converts each chunk into an SSE event for return.
    """
    if api_key_record.app_type not in ("system", "app"):
        logger.warning(
            f"deliver_message_stream forbidden: app_type={api_key_record.app_type}"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": OpenAPICode.FORBIDDEN,
                "message": get_code_message(OpenAPICode.FORBIDDEN),
            },
        )

    bot_id = normalize_bot_id(request.bot_id)

    bot_id = validate_policy(api_key_record, bot_id)

    metadata = request.metadata or {}
    metadata["stream"] = "true"

    # 注入 eval 路由 Header 到 metadata — 委托 EvalSessionLogProtocol Plugin
    metadata = evaluation_metadata(metadata, eval_session_log, x_eval_id, eval_env)

    logger.info(
        f"deliver_message_stream: bot_id={bot_id}, app_id={api_key_record.app_id}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )

    try:
        message_id, session_id, chunk_iter = await bot_runner.deliver_message_stream(
            bot_id=bot_id,
            message=request.message,
            context=context,
            metadata=metadata,
            attachments=[a.to_domain() for a in request.attachments or []],
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except BotNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except (BotRateLimitError, TooManyRequestsError) as e:
        raise build_rate_limit_http_exception(e)
    except BotNotAvailableError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": 60001, "message": str(e)},
        )
    except BotBindingNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except Exception as e:
        logger.error(
            f"deliver_message_stream unexpected error: bot_id={bot_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": 50001, "message": f"Internal server error: {str(e)}"},
        )

    converter = converter_factory.create("default")

    ready_sse = SseEvent(
        event="ready",
        data=json.dumps(
            {"message_id": message_id, "session_id": session_id},
            ensure_ascii=False,
        ),
    ).to_sse()

    def on_error(e: Exception) -> str:
        logger.exception(
            "deliver_message_stream chunk error: message_id=%s", message_id
        )
        return SseEvent(
            event="error",
            data=json.dumps(
                {"message_id": message_id, "error": str(e)},
                ensure_ascii=False,
            ),
        ).to_sse()

    return StreamingResponse(
        with_sse_heartbeat(
            convert_chunks_to_sse(
                chunk_iter,
                converter,
                message_id,
                prefix=[ready_sse],
                on_error=on_error,
            )
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/messages/interactions/resolve",
    summary="Resolve an interaction requested on a message stream",
    response_model=InteractionResolveResponse,
    responses={
        200: {
            "description": "Resolve request accepted or rejected as RPC res envelope"
        },
        401: {"description": "Authentication failed"},
        403: {"description": "Forbidden"},
    },
)
@inject
async def resolve_message_interaction(
    request: InteractionResolveEnvelope,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    interaction_service: BotInteractionService = Depends(
        Provide[ApplicationContainer.services.bot_interaction_service]
    ),
) -> InteractionResolveResponse:
    """HTTP uplink for SSE stream interactions.

    The HTTP response is the protocol ``res`` envelope. ``ok=true`` means the
    answer was persisted and queued for the owner worker; final application is
    later pushed on the same SSE stream as ``interaction.resolved``.
    """
    if api_key_record.app_type not in ("system", "app"):
        logger.warning(
            "resolve_message_interaction forbidden: app_type=%s",
            api_key_record.app_type,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": OpenAPICode.FORBIDDEN,
                "message": get_code_message(OpenAPICode.FORBIDDEN),
            },
        )

    envelope = request.model_dump(by_alias=True)
    try:
        result = interaction_service.resolve(
            baas_interaction_id=request.params.interaction_id,
            resolution=InteractionResolution(decision=request.params.decision),
            request_envelope=envelope,
        )
    except InteractionServiceError as exc:
        return InteractionResolveErrorEnvelope(
            id=request.id,
            error=InteractionResolveError(code=exc.code, message=str(exc)),
        )
    return InteractionResolveSuccessEnvelope(
        id=request.id,
        payload=InteractionResolveAcceptedPayload(interaction_id=result.interaction_id),
    )


@router.get(
    "/messages/{message_id}",
    response_model=MessagePollResponse,
    summary="Query message result",
    description="Query the processing result of a message delivery by message_id",
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        404: {"description": "Message not found"},
    },
)
@inject
async def get_message_result(
    message_id: str,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
) -> MessagePollResponse:
    """Query message result endpoint

    Args:
        message_id: Message ID
        api_key_record: Record obtained from API Key validation
        bot_runner: BotRunner instance

    Returns:
        MessagePollResponse: Message result response
    """
    try:
        logger.info(
            f"get_message_result: message_id={message_id}, api_key_prefix={api_key_record.api_key_prefix}"
        )

        if api_key_record.app_type not in ("system", "app"):
            logger.warning(
                f"get_message_result forbidden: app_type={api_key_record.app_type}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": OpenAPICode.FORBIDDEN,
                    "message": get_code_message(OpenAPICode.FORBIDDEN),
                },
            )

        message_info = bot_runner.get_result(message_id)

        validate_policy(api_key_record, message_info.bot_id)

        # Validate message ownership to prevent horizontal privilege escalation
        if message_info.api_key_prefix != api_key_record.api_key_prefix:
            logger.warning(
                f"get_message_result api_key mismatch: message_id={message_id}, "
                f"expected={api_key_record.api_key_prefix}, actual={message_info.api_key_prefix}"
            )
            return MessagePollResponse(
                code=OpenAPICode.BUSINESS_ERROR,
                message=f"Message not found: {message_id}",
                data=None,
            )

        # Construct result data
        result_data = None
        if message_info.result_content:
            extra = None
            if message_info.result_extra:
                extra = ExtraInfo(usage=message_info.result_extra.get("usage"))
            result_data = MessageResultData(
                content=message_info.result_content,
                extra=extra,
            )

        session_id = extract_response_session_id(
            message_info.metadata, message_info.result_extra
        )

        logger.info(
            f"get_message_result success: message_id={message_id}, status={message_info.status}"
        )

        error_code = None
        if message_info.status in ("FAILED", "RATE_LIMIT"):
            error_code = message_info.error_code or "DEFAULT"

        return MessagePollResponse(
            code=0,
            message="success",
            data=MessagePollResponseData(
                message_id=message_info.run_id,
                bot_id=message_info.bot_id,
                session_id=session_id,
                status=message_info.status,
                created_at=message_info.gmt_create,
                completed_at=message_info.completed_at,
                result=result_data,
                error=message_info.error,
                error_code=error_code,
            ),
        )

    except KeyError:
        logger.warning(f"get_message_result not found: message_id={message_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 40401, "message": f"Message not found: {message_id}"},
        )


@router.post(
    "/messages/{message_id}/abort",
    response_model=MessageAbortResponse,
    summary="Abort message delivery",
    description=(
        "Best-effort abort running message runs by message_id, scoped to the "
        "message's bot and session"
    ),
    responses={
        200: {"description": "Abort request handled"},
        401: {"description": "Authentication failed"},
        403: {"description": "Forbidden"},
        404: {"description": "Message not found"},
        410: {"description": "Message run already terminated"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def abort_message(
    message_id: str,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    bot_run_abort_service: BotRunAbortService = Depends(
        Provide[ApplicationContainer.services.bot_run_abort_service]
    ),
    x_eval_id: Annotated[str | None, Header(alias="X-Eval-Id")] = None,
    eval_env: MessageEvalEnvDep = None,
) -> MessageAbortResponse:
    """Abort message delivery endpoint.

    Cancel the stored message's run by its ID (``message_id``) through the
    transport-neutral run-cancellation service. That service marks the run
    ``ABORTED``, finishes queue work when present, cancels local tasks and
    best-effort notifies the engine, so runs dispatched by non-queue
    dispatchers are covered as well. A run that already finished maps to 410.
    """
    try:
        logger.info(
            f"abort_message: message_id={message_id}, "
            f"api_key_prefix={api_key_record.api_key_prefix}"
        )

        if api_key_record.app_type not in ("system", "app"):
            logger.warning(
                f"abort_message forbidden: app_type={api_key_record.app_type}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": OpenAPICode.FORBIDDEN,
                    "message": get_code_message(OpenAPICode.FORBIDDEN),
                },
            )

        message_info = bot_runner.get_result(message_id)

        bot_id = validate_policy(api_key_record, message_info.bot_id)

        # Validate message ownership to prevent horizontal privilege escalation
        if message_info.api_key_prefix != api_key_record.api_key_prefix:
            logger.warning(
                f"abort_message api_key mismatch: message_id={message_id}, "
                f"expected={api_key_record.api_key_prefix}, "
                f"actual={message_info.api_key_prefix}"
            )
            return MessageAbortResponse(
                code=OpenAPICode.BUSINESS_ERROR,
                message=f"Message not found: {message_id}",
                data=None,
            )

        session_id = extract_response_session_id(
            message_info.metadata, message_info.result_extra
        )
        confirm_abort_eval_env(message_info.metadata, eval_env, message_id, x_eval_id)
        abort_result = await bot_run_abort_service.abort_by_run_id(bot_id, message_id)
        if abort_result.had_terminal:
            raise BotRunAlreadyTerminatedError(session_id)

        logger.info(
            f"abort_message handled: message_id={message_id}, "
            f"session_id={session_id}, aborted={abort_result.aborted}, "
            f"aborted_run_ids={abort_result.aborted_run_ids}"
        )

        return MessageAbortResponse(
            code=0,
            message="success",
            data=MessageAbortResponseData(
                aborted=abort_result.aborted,
                aborted_run_ids=abort_result.aborted_run_ids,
            ),
        )

    except BotRunAlreadyTerminatedError as e:
        logger.info(
            f"abort_message already terminated: message_id={message_id}, "
            f"session_id={e.session_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail={"code": "run_terminated", "message": str(e)},
        )
    except KeyError:
        logger.warning(f"abort_message not found: message_id={message_id}")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 40401, "message": f"Message not found: {message_id}"},
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"abort_message unexpected error: message_id={message_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": 50001, "message": f"Internal server error: {str(e)}"},
        )
