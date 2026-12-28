"""Request rejection and domain error translation shared by chat orchestration."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from secbaas.community.api.bot_runtime import (
    BotChatExecutionError,
    BotRateLimitError,
    BotResponse,
    BotServiceError,
)
from secbaas.community.api.sse import StreamChunk
from secbaas.community.logger import get_logger

from ._chat_failure import (
    BOT_RUN_ABORTED_ERROR_CODE,
    RATE_LIMIT_ERROR_CODES,
    ChatFailure,
    default_rate_limit_error_code,
    is_rate_limit_error_code,
)
from ._chat_result import ChatResult
from ._ws_failure import ack_error_code

logger = get_logger("core-bot-run")

__all__ = [
    "ChatCredentialRefreshError",
    "ChatRequestError",
    "NotConnectedError",
    "RATE_LIMIT_ERROR_CODES",
    "RateLimitChatRequestError",
    "RequestNotSentError",
    "build_chat_request_error",
    "chat_request_error_chunk",
    "chat_request_error_failure",
    "exception_ws_error_code",
    "is_rate_limit_error",
    "is_rate_limit_error_code",
    "to_bot_rate_limit_error",
    "translate_chat_failure",
    "translate_claw_send_error",
    "translate_inject_error",
    "translate_request_error",
    "translate_send_error",
    "unwrap_chat_result",
]


class ChatRequestError(Exception):
    """chat.send / chat.inject 响应 ok=False 时抛出。

    当服务器返回的响应中 ok 字段为 False 时（例如会话验证失败、服务不可用），
    由 wire client 或公共编排层抛出此异常，避免静默失败。

    Attributes:
        error_code: 服务器返回的错误码（如 "UNAVAILABLE"），可能为 None
        error_message: 服务器返回的错误信息，可能为 None
        retryable: 服务器指示是否可重试，可能为 None
        details: 服务器返回的结构化详情，可能为 None
        retry_after_ms: 建议重试等待毫秒数，可能为 None
    """

    def __init__(
        self,
        message: str,
        error_code: str | None = None,
        error_message: str | None = None,
        retryable: bool | None = None,
        *,
        ws_error_code: str | None = None,
        details: dict[str, Any] | None = None,
        retry_after_ms: int | None = None,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.error_message = error_message
        self.retryable = retryable
        self.ws_error_code = ws_error_code
        self.details = details
        self.retry_after_ms = retry_after_ms


class RateLimitChatRequestError(ChatRequestError):
    """Wire-classified rate-limit rejection from chat.send / chat.inject ACK."""


class NotConnectedError(Exception):
    """No usable transport connection is available for the operation."""


class ChatCredentialRefreshError(Exception):
    """A main reconnect could not re-mint the proxypass credential snapshot.

    Raised by ``ChatTransportBase._refresh_minted_auth`` when an injected
    minter fails or times out. Replaying the construction-time snapshot
    would only defer the rejection to the WS handshake (the proxy enforces
    the token TTL and answers HTTP 403), so a refresh failure fails the
    reconnect attempt itself rather than sending a credential that is
    already known to be unusable. An empty mint result for direct or
    credential-less targets still keeps the last-known header and does
    not raise.
    """


class RequestNotSentError(Exception):
    """请求帧未写出（连接在 write 前已关闭），可以安全重放一次。

    由 wire client 在 ``send()`` 入口发现连接已非 OPEN 时抛出：websockets
    在该状态下不会写出任何数据，对端没有收到请求。等待响应期间断链等
    结果未知的场景不得使用本异常，调用方不得据此透明重放。
    """


def exception_ws_error_code(error: BaseException) -> str | None:
    """Extract verified upstream error_code from domain or chat request exceptions."""
    if isinstance(error, BotRateLimitError):
        return error.error_code
    if isinstance(error, BotChatExecutionError):
        return BOT_RUN_ABORTED_ERROR_CODE if error.aborted else error.chat_error_code
    if isinstance(error, BotServiceError) and error.__cause__ is not None:
        error = error.__cause__
    if isinstance(error, BotRateLimitError):
        return error.error_code
    if isinstance(error, BotChatExecutionError):
        return BOT_RUN_ABORTED_ERROR_CODE if error.aborted else error.chat_error_code
    if isinstance(error, ChatRequestError):
        return error.ws_error_code
    return None


def is_rate_limit_error(error: BaseException) -> bool:
    """Type-driven rate-limit classification across domain and wire boundaries."""
    if isinstance(error, (BotRateLimitError, RateLimitChatRequestError)):
        return True
    if isinstance(error, BotServiceError) and error.__cause__ is not None:
        return isinstance(
            error.__cause__, (BotRateLimitError, RateLimitChatRequestError)
        )
    return False


def build_chat_request_error(
    send_result: dict[str, Any], *, method: str = "chat.send"
) -> ChatRequestError:
    """Single wire-boundary classifier for ok=False chat.send / chat.inject ACKs."""
    raw_error = send_result.get("error")
    err = raw_error if isinstance(raw_error, dict) else {}
    raw_retry_ms = err.get("retryAfterMs")
    retry_after_ms = (
        int(raw_retry_ms)
        if isinstance(raw_retry_ms, (int, float)) and not isinstance(raw_retry_ms, bool)
        else None
    )
    details = err.get("details") if isinstance(err.get("details"), dict) else None
    code = err.get("code")
    ws_code = ack_error_code(send_result)
    cls: type[ChatRequestError] = (
        RateLimitChatRequestError
        if is_rate_limit_error_code(code or ws_code)
        else ChatRequestError
    )
    return cls(
        message=f"{method} failed: {code} - {err.get('message')}",
        error_code=code,
        error_message=err.get("message"),
        retryable=err.get("retryable"),
        ws_error_code=ws_code,
        details=details,
        retry_after_ms=retry_after_ms,
    )


def _parse_retryable(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"false", "0", "no"}:
            return False
        if lowered in {"true", "1", "yes"}:
            return True
    return bool(value)


def to_bot_rate_limit_error(exc: ChatRequestError) -> BotRateLimitError | None:
    """Translate a RateLimitChatRequestError into a domain BotRateLimitError."""
    if not isinstance(exc, RateLimitChatRequestError):
        return None
    return BotRateLimitError(
        exc.error_message or str(exc),
        error_code=default_rate_limit_error_code(exc.error_code or exc.ws_error_code),
        details=exc.details,
        retryable=_parse_retryable(exc.retryable, default=True),
        retry_after_ms=exc.retry_after_ms,
    )


def translate_chat_failure(
    failure: ChatFailure,
    *,
    session_id: str,
    baas_session_id: str | None = None,
    mark_failed: Callable[..., None] | None = None,
) -> BotServiceError:
    """Translate a ChatResult.failure into a domain exception at the service boundary."""
    if failure.is_rate_limit:
        msg = failure.message or "rate limit"
        if mark_failed is not None:
            mark_failed(baas_session_id, err_msg=msg)
        return BotRateLimitError(
            msg,
            error_code=default_rate_limit_error_code(failure.error_code),
        )

    if failure.is_aborted:
        detail_msg = failure.message or "aborted"
        if mark_failed is not None:
            mark_failed(baas_session_id, err_msg=detail_msg)
        logger.warning("Failed to send message: %s", detail_msg)
        return BotChatExecutionError(
            f"Failed to send message: {detail_msg}",
            chat_error_code=BOT_RUN_ABORTED_ERROR_CODE,
            source=failure.source,
            aborted=True,
        )

    detail = f", error={failure.message}" if failure.message else ""
    session_msg = f"session ended with error state: session_key={session_id}{detail}"
    if mark_failed is not None:
        mark_failed(baas_session_id, err_msg=session_msg)
    logger.warning("Failed to send message: %s", session_msg)
    return BotChatExecutionError(
        f"Failed to send message: {session_msg}",
        chat_error_code=failure.error_code,
        source=failure.source,
    )


def translate_request_error(
    exc: ChatRequestError,
    *,
    action: str = "send",
    safe_msg: Callable[[BaseException], str] | None = None,
) -> BotServiceError:
    """Translate a synchronous ChatRequestError (ok=False ACK) into a domain error."""
    rl = to_bot_rate_limit_error(exc)
    if rl is not None:
        return rl
    text = safe_msg(exc) if safe_msg is not None else str(exc)
    logger.warning("Failed to %s message: %s", action, exc)
    return BotChatExecutionError(
        f"Failed to {action} message: {text}",
        chat_error_code=exc.ws_error_code,
        source="chat",
    )


def unwrap_chat_result(
    result: ChatResult,
    *,
    session_id: str,
    baas_session_id: str | None = None,
    mark_failed: Callable[..., None] | None = None,
) -> BotResponse:
    """Return BotResponse on success or raise a domain exception on failure."""
    if result.failure is not None:
        raise translate_chat_failure(
            result.failure,
            session_id=session_id,
            baas_session_id=baas_session_id,
            mark_failed=mark_failed,
        )
    return BotResponse(content=result.content)


def translate_inject_error(
    exc: Exception,
    *,
    baas_session_id: str | None = None,
    mark_failed: Callable[..., None] | None = None,
    safe_msg: Callable[[BaseException], str] | None = None,
) -> BotServiceError:
    """Translate inject_message exceptions at the service boundary."""
    text = safe_msg(exc) if safe_msg is not None else str(exc)
    if mark_failed is not None:
        mark_failed(baas_session_id, err_msg=text)
    if isinstance(exc, ChatRequestError):
        return translate_request_error(exc, action="inject", safe_msg=safe_msg)
    logger.warning("Failed to inject message: %s", exc)
    return BotServiceError(f"Failed to inject message: {text}")


def translate_claw_send_error(
    exc: Exception,
    session_id: str,
    concurrent_exc_cls: type[BaseException],
) -> BotServiceError:
    """Translate ClawBotService.send_message exceptions at the service boundary."""
    if isinstance(exc, concurrent_exc_cls):
        return BotServiceError(f"Concurrent request on session {session_id}: {exc}")
    if isinstance(exc, ChatRequestError):
        return translate_request_error(exc, action="send")
    return BotServiceError(f"Failed to send message: {exc}")


def translate_send_error(
    exc: Exception,
    session_id: str,
    baas_session_id: str | None,
    mark_failed: Callable[..., None],
    safe_msg: Callable[[BaseException], str],
    concurrent_exc_cls: type[BaseException],
) -> BaseException:
    """Translate BaasBotService.send_message exceptions with rate-limit support."""
    if isinstance(exc, concurrent_exc_cls):
        mark_failed(baas_session_id, err_msg=f"Concurrent request: {exc}")
        return BotServiceError(f"Concurrent request on session {session_id}: {exc}")
    mark_failed(baas_session_id, err_msg=safe_msg(exc))
    if isinstance(exc, ChatRequestError):
        return translate_request_error(exc, action="send", safe_msg=safe_msg)
    logger.warning("Failed to send message: %s", exc)
    return BotServiceError(f"Failed to send message: {safe_msg(exc)}")


def chat_request_error_failure(exc: ChatRequestError) -> ChatFailure:
    """Convert a ChatRequestError into a unified ChatFailure."""
    if isinstance(exc, RateLimitChatRequestError):
        return ChatFailure(
            category="rate_limit",
            message=exc.error_message or str(exc),
            error_code=exc.ws_error_code or exc.error_code,
            source="chat",
            stop_reason="rate_limit",
        )
    content = f"chat.send failed: {exc.error_code} - {exc.error_message}"
    # Only carry verified WS ACK error codes; never persist A2A synthetic codes.
    return ChatFailure(
        category="error",
        message=content,
        error_code=exc.ws_error_code,
        source="chat",
    )


def chat_request_error_chunk(exc: ChatRequestError) -> StreamChunk:
    """Convert a ChatRequestError into a terminal StreamChunk."""
    return chat_request_error_failure(exc).to_stream_chunk()
