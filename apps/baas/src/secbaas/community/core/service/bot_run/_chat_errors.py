"""Request rejection shared by chat orchestration and wire adapters."""

from collections.abc import Callable
from typing import Any

from secbaas.community.api.bot_runtime import BotRateLimitError, BotServiceError
from secbaas.community.logger import get_logger

from ._ws_failure import ack_error_code

logger = get_logger("core-bot-run")

RATE_LIMIT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ACTIVE_SESSION_LIMIT_EXCEEDED",
        "ACTIVE_SESSION_RATE_LIMIT_UNAVAILABLE",
        "LLM_CALL_RATE_LIMIT_EXCEEDED",
        "LLM_CALL_RATE_LIMIT_UNAVAILABLE",
    }
)


def is_rate_limit_error_code(error_code: str | None) -> bool:
    return bool(error_code and error_code in RATE_LIMIT_ERROR_CODES)


class BotSessionError(Exception):
    """The current chat attempt finished in an error state."""

    def __init__(self, message: str, *, ws_error_code: str | None = None) -> None:
        super().__init__(message)
        self.ws_error_code = ws_error_code


class BotSessionRateLimitError(BotSessionError):
    """The current chat attempt ended with a chat/state=rate_limit frame."""

    def __init__(
        self,
        message: str,
        *,
        ws_error_code: str | None = "LLM_CALL_RATE_LIMIT_EXCEEDED",
    ) -> None:
        super().__init__(message, ws_error_code=ws_error_code)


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


class NotConnectedError(Exception):
    """No usable transport connection is available for the operation."""


class RequestNotSentError(Exception):
    """请求帧未写出（连接在 write 前已关闭），可以安全重放一次。

    由 wire client 在 ``send()`` 入口发现连接已非 OPEN 时抛出：websockets
    在该状态下不会写出任何数据，对端没有收到请求。等待响应期间断链等
    结果未知的场景不得使用本异常，调用方不得据此透明重放。
    """


def exception_ws_error_code(error: BaseException) -> str | None:
    """Unwrap only the standard BotService wrapper, not retry/transport chains."""
    if isinstance(error, BotRateLimitError):
        return error.error_code
    if isinstance(error, BotServiceError) and error.__cause__ is not None:
        error = error.__cause__
    if isinstance(error, BotRateLimitError):
        return error.error_code
    if isinstance(error, (ChatRequestError, BotSessionError)):
        return error.ws_error_code
    return None


def is_rate_limit_error(error: BaseException) -> bool:
    """Return True when the error represents an upstream engine rate-limit rejection."""
    if isinstance(error, BotRateLimitError):
        return True
    if isinstance(error, BotServiceError) and error.__cause__ is not None:
        error = error.__cause__
    if isinstance(error, BotRateLimitError):
        return True
    if isinstance(error, ChatRequestError):
        return is_rate_limit_error_code(error.error_code or error.ws_error_code)
    if isinstance(error, BotSessionError):
        return is_rate_limit_error_code(error.ws_error_code)
    return False


def build_chat_request_error(send_result: dict[str, Any]) -> ChatRequestError:
    """Build a ChatRequestError from a WS res.ok=false frame."""
    raw_error = send_result.get("error")
    err = raw_error if isinstance(raw_error, dict) else {}
    raw_retry_ms = err.get("retryAfterMs")
    retry_after_ms = (
        int(raw_retry_ms)
        if isinstance(raw_retry_ms, (int, float)) and not isinstance(raw_retry_ms, bool)
        else None
    )
    details = err.get("details") if isinstance(err.get("details"), dict) else None
    return ChatRequestError(
        message=f"chat.send failed: {err.get('code')} - {err.get('message')}",
        error_code=err.get("code"),
        error_message=err.get("message"),
        retryable=err.get("retryable"),
        ws_error_code=ack_error_code(send_result),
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
    """Translate a rate-limit ChatRequestError into a domain BotRateLimitError."""
    if not is_rate_limit_error(exc):
        return None
    return BotRateLimitError(
        exc.error_message or str(exc),
        error_code=exc.error_code or exc.ws_error_code,
        details=exc.details,
        retryable=_parse_retryable(exc.retryable, default=True),
        retry_after_ms=exc.retry_after_ms,
    )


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
    if isinstance(exc, BotSessionRateLimitError):
        return BotRateLimitError(str(exc), error_code=exc.ws_error_code)
    if isinstance(exc, ChatRequestError):
        rl = to_bot_rate_limit_error(exc)
        if rl is not None:
            return rl
    logger.warning("Failed to send message: %s", exc)
    return BotServiceError(f"Failed to send message: {safe_msg(exc)}")


def chat_request_error_chunk(exc: ChatRequestError) -> Any:
    """Convert a ChatRequestError into a terminal stream chunk (rate_limit or error)."""
    from secbaas.community.api.sse import StreamChunk

    from ._ws_failure import WsErrorChunk

    resolved_code = exc.ws_error_code or exc.error_code
    if is_rate_limit_error(exc):
        return StreamChunk(
            type="rate_limit",
            content=exc.error_message or str(exc),
            metadata={"stopReason": "rate_limit", "error_code": resolved_code},
        )
    content = f"chat.send failed: {exc.error_code} - {exc.error_message}"
    if resolved_code is not None:
        return WsErrorChunk(type="error", content=content, error_code=resolved_code)
    return StreamChunk(type="error", content=content)
