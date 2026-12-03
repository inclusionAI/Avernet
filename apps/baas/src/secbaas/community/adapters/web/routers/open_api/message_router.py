"""Open API Message Router

Provides Open API endpoints for message delivery.
"""

import json
import time

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from fastapi.responses import StreamingResponse

from secbaas.community.adapters.web.routers.open_api.dependencies import (
    get_bot_chat_context,
    normalize_bot_id,
    normalize_owner_message_bot_id,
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
    MessagePollResponse,
    MessagePollResponseData,
    MessageRequest,
    MessageResponse,
    MessageResponseData,
    MessageResultData,
    OwnerMessageRequest,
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
    BotRunner,
    BotServiceError,
    OwnerMessageService,
    OwnerMessageUnconfirmedError,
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

logger = get_logger("router-open-api")


router = APIRouter(prefix="/openapi/v1", tags=["messages"])


def _require_message_app(api_key_record: APIKeyRecord) -> None:
    if api_key_record.app_type not in ("system", "app"):
        logger.warning(
            "deliver_message forbidden: app_type=%s", api_key_record.app_type
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": OpenAPICode.FORBIDDEN,
                "message": get_code_message(OpenAPICode.FORBIDDEN),
            },
        )


def _require_owner_message_app(api_key_record: APIKeyRecord) -> None:
    _require_message_app(api_key_record)
    if not (api_key_record.tenant or "").strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": OpenAPICode.FORBIDDEN, "message": "BaaS tenant required"},
        )


def _authorize_message_bot(
    api_key_record: APIKeyRecord, requested_bot_id: str, *, exact_target: bool = False
) -> str:
    if exact_target:
        _require_owner_message_app(api_key_record)
    else:
        _require_message_app(api_key_record)
    if exact_target:
        bot_id = normalize_owner_message_bot_id(requested_bot_id)
        return validate_policy(api_key_record, bot_id, exact_target=True)
    return validate_policy(api_key_record, normalize_bot_id(requested_bot_id))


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
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_session_log: EvalSessionLog = Depends(
        Provide[ApplicationContainer.services.eval_session_log]
    ),
    x_eval_id: str | None = Header(None, alias="X-Eval-Id"),
    x_default_tag: str | None = Header(None, alias="X-Agentclaw-Default-Tag"),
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
    bot_id = _authorize_message_bot(api_key_record, request.bot_id)

    metadata = request.metadata or {}
    callback = None

    # 注入 eval 路由 Header 到 metadata — 委托 EvalSessionLogProtocol Plugin
    if x_eval_id or x_default_tag:
        metadata = eval_session_log.extract_eval_headers(
            metadata=metadata,
            x_eval_id=x_eval_id,
            x_default_tag=x_default_tag,
        )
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
    except TooManyRequestsError as e:
        logger.warning(f"deliver_message too many requests: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": 42901, "message": str(e)},
        )
    except BotNotAvailableError as e:
        logger.warning(f"deliver_message bot not available: bot_id={bot_id}, error={e}")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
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


@router.head(
    "/messages/owner",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Check that the authenticated owner-message API is available",
    responses={
        400: {"description": "Malformed Bearer header"},
        401: {"description": "Missing or invalid API key"},
        403: {"description": "Caller is not an app/system key with a BaaS tenant"},
    },
)
async def check_owner_message_endpoint(
    api_key_record: APIKeyRecord = Depends(validate_api_key),
) -> Response:
    """Probe the route without resolving a target or sending a message."""
    _require_owner_message_app(api_key_record)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"}
    )


def _owner_delivery_error(
    status_code: int, message: str, *, unconfirmed: bool = False
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={
            "disposition": "unconfirmed" if unconfirmed else "not_sent",
            "message": message,
        },
    )


@router.post(
    "/messages/owner",
    response_model=MessageResponse,
    summary="Deliver an owner message to the exact BaaS device",
    description="Returns only after the pinned device acknowledges chat.send.",
    responses={
        400: {"description": "Malformed Bearer header"},
        401: {"description": "Missing or invalid API key"},
        403: {"description": "Caller or exact Bot/owner not authorized"},
        404: {"description": "Bot or stage binding not found; not_sent"},
        409: {
            "description": "Target unavailable, changed, or request ID already used; not_sent"
        },
        502: {"description": "Delivery failed; see detail.disposition"},
        504: {"description": "Delivery timed out; see detail.disposition"},
    },
)
@inject
async def deliver_owner_message(
    request: OwnerMessageRequest,
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    service: OwnerMessageService = Depends(
        Provide[ApplicationContainer.services.owner_message_service]
    ),
) -> MessageResponse:
    bot_id = _authorize_message_bot(api_key_record, request.bot_id, exact_target=True)

    try:
        message_id, session_id = await service.deliver(
            bot_id=bot_id,
            expected_device_id=request.expected_device_id,
            lifecycle_stage=request.metadata.bot_options.lifecycle_stage,
            session_id=request.metadata.session_id,
            message_id=request.message_id,
            message=request.message,
            context=context,
        )
    except (BotBindingNotFoundError, BotNotFoundError) as exc:
        raise _owner_delivery_error(404, str(exc)) from exc
    except BotNotAvailableError as exc:
        raise _owner_delivery_error(409, str(exc)) from exc
    except OwnerMessageUnconfirmedError as exc:
        logger.warning("Owner delivery not confirmed: bot_id=%s", bot_id, exc_info=True)
        raise _owner_delivery_error(
            504 if exc.timed_out else 502, str(exc), unconfirmed=True
        ) from exc
    except TimeoutError as exc:
        raise _owner_delivery_error(
            504, "Owner delivery timed out before chat.send"
        ) from exc
    except Exception as exc:
        logger.exception("Owner delivery failed before chat.send: bot_id=%s", bot_id)
        raise _owner_delivery_error(
            502, "Owner delivery failed before chat.send"
        ) from exc

    return MessageResponse(
        code=0,
        message="success",
        data=MessageResponseData(message_id=message_id, session_id=session_id),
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
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    converter_factory: SseConverterFactory = Depends(
        Provide[ApplicationContainer.services.stream_converter_factory]
    ),
    eval_session_log: EvalSessionLog = Depends(
        Provide[ApplicationContainer.services.eval_session_log]
    ),
    x_eval_id: str | None = Header(None, alias="X-Eval-Id"),
    x_default_tag: str | None = Header(None, alias="X-Agentclaw-Default-Tag"),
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
    if x_eval_id or x_default_tag:
        metadata = eval_session_log.extract_eval_headers(
            metadata=metadata,
            x_eval_id=x_eval_id,
            x_default_tag=x_default_tag,
        )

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
    except TooManyRequestsError as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": 42901, "message": str(e)},
        )
    except BotNotAvailableError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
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
        if message_info.status == "FAILED":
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
