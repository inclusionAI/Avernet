"""Open API Session Router

Provides session query Open API endpoints.
"""

from typing import Annotated, Any, Literal

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status

from secbaas.community.adapters.web.routers.open_api.dependencies import (
    get_bot_chat_context,
    resolve_bot_id_from_api_key,
    validate_api_key,
    validate_policy,
)
from secbaas.community.adapters.web.routers.open_api.model import (
    MessageItem,
    SessionListItem,
    SessionListResponse,
    SessionListResponseData,
    SessionMessagesResponse,
    SessionMessagesResponseData,
    SessionQueryResponse,
    SessionQueryResponseData,
    SessionRuntimeStatusResponse,
)
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_runtime import (
    BotBindingNotFoundError,
    BotChatContext,
    BotNotFoundError,
    BotRunner,
    BotServiceError,
    SessionNotFoundError,
)
from secbaas.community.api.open_api import OpenAPICode, get_code_message
from secbaas.community.bootstrap import ApplicationContainer
from secbaas.community.logger import get_logger

logger = get_logger("router-open-api")

router = APIRouter(prefix="/openapi/v1", tags=["sessions"])


EvalEnvTag = Annotated[
    str | None,
    Header(
        alias="X-Agentclaw-Default-Tag",
        pattern=r"^(?:default|eval(?:[-_].+)?)$",
        description=(
            "For service Bot session reads, 'default', 'eval', 'eval_<name>' and "
            "'eval-<name>' select the eval stage and the exact named binding. "
            "The suffix, if present, must be nonempty. These tags override a valid "
            "lifecycle_stage; an invalid header returns HTTP 422."
        ),
    ),
]


def _session_read_target(
    key: APIKeyRecord,
    bot_id: str,
    stage: str,
    eval_env_tag: str | None,
    *,
    require_own_bot: bool = False,
) -> tuple[str, dict[str, Any]]:
    if key.app_type != "bot":
        bot_id = validate_policy(key, bot_id)
    elif (
        eval_env_tag is not None or require_own_bot
    ) and bot_id != resolve_bot_id_from_api_key(key):
        # A tag selects an environment; it cannot expand the Bot key's scope.
        raise HTTPException(status_code=403, detail="Bot access denied")
    if eval_env_tag is not None:
        return bot_id, {
            "bot_options": {"lifecycle_stage": "eval"},
            # The binding resolver reads the existing metadata key.
            "default_tag": eval_env_tag,
        }
    return bot_id, {"bot_options": {"lifecycle_stage": stage}}


def _check_app_type(api_key_record: APIKeyRecord) -> None:
    """Check that the API key app_type is authorized for session endpoints."""
    if api_key_record.app_type not in ("system", "app", "bot"):
        logger.warning(
            f"Session endpoint forbidden: app_type={api_key_record.app_type}"
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": OpenAPICode.FORBIDDEN,
                "message": get_code_message(OpenAPICode.FORBIDDEN),
            },
        )


@router.get(
    "/sessions",
    response_model=SessionListResponse,
    summary="List sessions",
    description="List sessions for a specified Bot using a Bearer Token-authenticated API Key",
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        403: {"description": "Access denied"},
        404: {"description": "Bot not found"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def list_sessions(
    bot_id: str | None = Query(
        default=None,
        description="Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.",
    ),
    lifecycle_stage: str = Query(
        default="online",
        description="Bot lifecycle stage. Options: online, verify, draft, all",
    ),
    limit: int = Query(
        default=20, ge=1, le=100, description="Maximum number of sessions to return"
    ),
    offset: int = Query(default=0, ge=0, description="Number of sessions to skip"),
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_env_tag: EvalEnvTag = None,
) -> SessionListResponse:
    """List sessions endpoint

    Args:
        bot_id: Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.
        lifecycle_stage: Bot lifecycle stage. Options: online, verify, draft, all. Default: online
        limit: Maximum number of sessions to return. Default 20, range 1-100
        offset: Number of sessions to skip. Default 0
        api_key_record: Record obtained from API Key validation
        context: Request context (authentication, caller identity, etc.)
        bot_runner: BotRunner instance

    Returns:
        SessionListResponse: Session list response
    """
    # Only app_type=bot can resolve bot_id from the API Key; other types must pass it explicitly
    if bot_id:
        resolved_bot_id = bot_id
    elif api_key_record.app_type == "bot":
        resolved_bot_id = resolve_bot_id_from_api_key(api_key_record)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.BUSINESS_ERROR,
                "message": "bot_id is a required parameter",
            },
        )

    _check_app_type(api_key_record)
    resolved_bot_id, metadata = _session_read_target(
        api_key_record,
        resolved_bot_id,
        lifecycle_stage,
        eval_env_tag,
    )

    logger.info(
        f"list_sessions: bot_id={resolved_bot_id}, "
        f"lifecycle_stage={metadata['bot_options']['lifecycle_stage']}, limit={limit}, offset={offset}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )

    try:
        # Fetch limit+1 to determine has_more without extra count
        sessions = await bot_runner.list_sessions(
            bot_id=resolved_bot_id,
            context=context,
            metadata=metadata,
            limit=limit + 1,
            offset=offset,
        )

        has_more = len(sessions) > limit
        sessions = sessions[:limit]
        total = offset + len(sessions) + (1 if has_more else 0)

        session_items = [
            SessionListItem(
                session_id=s.session_id,
                bot_id=s.bot_id,
                status=s.status,
                created_at=s.created_at,
                updated_at=s.updated_at,
            )
            for s in sessions
        ]

        logger.info(
            f"list_sessions success: bot_id={resolved_bot_id}, "
            f"returned={len(session_items)}, has_more={has_more}"
        )

        return SessionListResponse(
            code=0,
            message="success",
            data=SessionListResponseData(
                items=session_items,
                total=total,
                has_more=has_more,
            ),
        )

    except BotBindingNotFoundError as e:
        logger.warning(
            f"list_sessions binding not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotNotFoundError as e:
        logger.warning(
            f"list_sessions bot not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        logger.error(
            f"list_sessions bot service error: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except Exception as e:
        logger.error(
            f"list_sessions unexpected error: bot_id={resolved_bot_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.INTERNAL_ERROR,
                "message": f"Internal server error: {str(e)}",
            },
        )


@router.get(
    "/sessions/runtime/status",
    response_model=SessionRuntimeStatusResponse,
    summary="Query session runtime activity",
)
@inject
async def get_session_runtime_status(
    session_id: str = Query(min_length=1),
    bot_id: str | None = Query(default=None),
    lifecycle_stage: Literal["online", "verify", "draft", "all"] = Query(
        default="online"
    ),
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_env_tag: EvalEnvTag = None,
) -> SessionRuntimeStatusResponse:
    _check_app_type(api_key_record)
    if bot_id:
        resolved_bot_id = bot_id
    elif api_key_record.app_type == "bot":
        resolved_bot_id = resolve_bot_id_from_api_key(api_key_record)
    else:
        raise HTTPException(status_code=400, detail="bot_id is required")
    resolved_bot_id, metadata = _session_read_target(
        api_key_record,
        resolved_bot_id,
        lifecycle_stage,
        eval_env_tag,
        require_own_bot=True,
    )
    try:
        observation = await bot_runner.get_session_runtime_status(
            bot_id=resolved_bot_id,
            session_id=session_id,
            context=context,
            metadata=metadata,
        )
        return SessionRuntimeStatusResponse(code=0, message="success", data=observation)
    except (BotNotFoundError, BotBindingNotFoundError, SessionNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Bot or session not found") from exc
    except BotServiceError as exc:
        raise HTTPException(
            status_code=400, detail="Runtime observation unavailable"
        ) from exc


@router.get(
    "/sessions/{session_id}",
    response_model=SessionQueryResponse,
    summary="Query session",
    description="Query a specific session's information using a Bearer Token-authenticated API Key",
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        403: {"description": "Access denied"},
        404: {"description": "Session not found"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def get_session(
    session_id: str,
    bot_id: str | None = Query(
        default=None,
        description="Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.",
    ),
    lifecycle_stage: str = Query(
        default="online",
        description="Bot lifecycle stage. Options: online, verify, draft, all",
    ),
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_env_tag: EvalEnvTag = None,
) -> SessionQueryResponse:
    """Query session endpoint

    Args:
        session_id: Session ID
        bot_id: Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.
        lifecycle_stage: Bot lifecycle stage. Options: online, verify, draft, all. Default: online
        api_key_record: Record obtained from API Key validation
        context: Request context (authentication, caller identity, etc.)
        bot_runner: BotRunner instance

    Returns:
        SessionQueryResponse: Session query response
    """
    # Only app_type=bot can resolve bot_id from the API Key; other types must pass it explicitly
    if bot_id:
        resolved_bot_id = bot_id
    elif api_key_record.app_type == "bot":
        resolved_bot_id = resolve_bot_id_from_api_key(api_key_record)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.BUSINESS_ERROR,
                "message": "bot_id is a required parameter",
            },
        )

    _check_app_type(api_key_record)
    resolved_bot_id, metadata = _session_read_target(
        api_key_record,
        resolved_bot_id,
        lifecycle_stage,
        eval_env_tag,
    )

    logger.info(
        f"get_session: session_id={session_id}, bot_id={resolved_bot_id}, "
        f"lifecycle_stage={metadata['bot_options']['lifecycle_stage']}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )

    try:
        session_info = await bot_runner.get_session_info(
            bot_id=resolved_bot_id,
            session_id=session_id,
            context=context,
            metadata=metadata,
        )

        return SessionQueryResponse(
            code=0,
            message="success",
            data=SessionQueryResponseData(
                session_id=session_info.session_id,
                bot_id=session_info.bot_id,
                status=session_info.status,
                created_at=session_info.created_at,
                updated_at=session_info.updated_at,
            ),
        )

    except SessionNotFoundError as e:
        logger.warning(
            f"get_session session not found: session_id={session_id}, bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": OpenAPICode.BUSINESS_ERROR,
                "message": str(e),
            },
        )
    except BotBindingNotFoundError as e:
        logger.warning(
            f"get_session binding not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotNotFoundError as e:
        logger.warning(
            f"get_session bot not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        logger.error(
            f"get_session bot service error: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except Exception as e:
        logger.error(
            f"get_session unexpected error: session_id={session_id}, bot_id={resolved_bot_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.INTERNAL_ERROR,
                "message": f"Internal server error: {str(e)}",
            },
        )


@router.get(
    "/sessions/{session_id}/messages",
    response_model=SessionMessagesResponse,
    summary="Query session messages",
    description="Query a specific session's message list using a Bearer Token-authenticated API Key",
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        403: {"description": "Access denied"},
        404: {"description": "Session not found"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def get_session_messages(
    session_id: str,
    limit: int = Query(
        default=1000, ge=1, le=1000, description="Maximum number of messages to return"
    ),
    bot_id: str | None = Query(
        default=None,
        description="Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.",
    ),
    lifecycle_stage: str = Query(
        default="online",
        description="Bot lifecycle stage. Options: online, verify, draft, all",
    ),
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_env_tag: EvalEnvTag = None,
) -> SessionMessagesResponse:
    """Query session messages endpoint

    Args:
        session_id: Session ID
        limit: Maximum number of messages to return. Default 1000, range 1-1000
        bot_id: Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.
        lifecycle_stage: Bot lifecycle stage. Options: online, verify, draft, all. Default: online
        api_key_record: Record obtained from API Key validation
        context: Request context (authentication, caller identity, etc.)
        bot_runner: BotRunner instance

    Returns:
        SessionMessagesResponse: Session messages list response
    """
    # Only app_type=bot can resolve bot_id from the API Key; other types must pass it explicitly
    if bot_id:
        resolved_bot_id = bot_id
    elif api_key_record.app_type == "bot":
        resolved_bot_id = resolve_bot_id_from_api_key(api_key_record)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.BUSINESS_ERROR,
                "message": "bot_id is a required parameter",
            },
        )

    _check_app_type(api_key_record)
    resolved_bot_id, metadata = _session_read_target(
        api_key_record,
        resolved_bot_id,
        lifecycle_stage,
        eval_env_tag,
    )

    logger.info(
        f"get_session_messages: session_id={session_id}, bot_id={resolved_bot_id}, "
        f"lifecycle_stage={metadata['bot_options']['lifecycle_stage']}, limit={limit}, "
        f"api_key_prefix={api_key_record.api_key_prefix}"
    )

    try:
        messages = await bot_runner.get_session_messages(
            bot_id=resolved_bot_id,
            session_id=session_id,
            context=context,
            metadata=metadata,
        )

        # Apply limit to slice results
        total = len(messages)
        sliced = messages[:limit]
        has_more = total > limit

        # Transform MessageInfo -> MessageItem
        message_items = [
            MessageItem(
                id=msg.id,
                session_id=msg.session_id,
                role=msg.role,
                content=msg.content,
                meta=msg.meta,
                created_at=msg.created_at,
                history_meta=msg.history_meta,
            )
            for msg in sliced
        ]

        logger.info(
            f"get_session_messages success: session_id={session_id}, "
            f"total={total}, returned={len(message_items)}, has_more={has_more}"
        )

        return SessionMessagesResponse(
            code=0,
            message="success",
            data=SessionMessagesResponseData(
                session_id=session_id,
                messages=message_items,
                total=total,
                has_more=has_more,
            ),
        )

    except SessionNotFoundError as e:
        logger.warning(
            f"get_session_messages session not found: session_id={session_id}, bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": OpenAPICode.BUSINESS_ERROR,
                "message": str(e),
            },
        )
    except BotBindingNotFoundError as e:
        logger.warning(
            f"get_session_messages binding not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotNotFoundError as e:
        logger.warning(
            f"get_session_messages bot not found: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": 60001, "message": str(e)},
        )
    except BotServiceError as e:
        logger.error(
            f"get_session_messages bot service error: bot_id={resolved_bot_id}, error={e}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": OpenAPICode.BUSINESS_ERROR, "message": str(e)},
        )
    except Exception as e:
        logger.error(
            f"get_session_messages unexpected error: session_id={session_id}, bot_id={resolved_bot_id}, error={e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": OpenAPICode.INTERNAL_ERROR,
                "message": f"Internal server error: {str(e)}",
            },
        )


@router.get(
    "/sessions/messages/query",
    response_model=SessionMessagesResponse,
    summary="Query session messages by query parameters",
    description=(
        "Query a session's message list using a Bearer Token-authenticated API Key. "
        "The session ID is passed as a query parameter instead of a path parameter, "
        "so session IDs containing characters that cannot appear in a URL path "
        "segment (such as '/', URL-encoded as %2F) are supported."
    ),
    responses={
        200: {"description": "Query successful"},
        401: {"description": "Authentication failed"},
        403: {"description": "Access denied"},
        404: {"description": "Session not found"},
        500: {"description": "Internal server error"},
    },
)
@inject
async def query_session_messages(
    session_id: str = Query(
        description=(
            "Session ID. Passed as a query parameter, so it may contain characters "
            "like '/' that are not allowed in path segments."
        )
    ),
    limit: int = Query(
        default=1000, ge=1, le=1000, description="Maximum number of messages to return"
    ),
    bot_id: str | None = Query(
        default=None,
        description="Bot ID, format: bot_id or default:staff_no. If omitted, resolved from the API Key.",
    ),
    lifecycle_stage: str = Query(
        default="online",
        description="Bot lifecycle stage. Options: online, verify, draft, all",
    ),
    api_key_record: APIKeyRecord = Depends(validate_api_key),
    context: BotChatContext = Depends(get_bot_chat_context),
    bot_runner: BotRunner = Depends(Provide[ApplicationContainer.services.bot_runner]),
    eval_env_tag: EvalEnvTag = None,
) -> SessionMessagesResponse:
    """Query session messages with session_id as a query parameter.

    Variant of /sessions/{session_id}/messages for session IDs that contain
    percent-encoded characters invalid in a path segment: the ASGI server
    percent-decodes the whole request path before routing, so a %2F inside a
    path parameter becomes a real segment separator and misses that route.
    """
    return await get_session_messages(
        session_id=session_id,
        limit=limit,
        bot_id=bot_id,
        lifecycle_stage=lifecycle_stage,
        api_key_record=api_key_record,
        context=context,
        bot_runner=bot_runner,
        eval_env_tag=eval_env_tag,
    )
