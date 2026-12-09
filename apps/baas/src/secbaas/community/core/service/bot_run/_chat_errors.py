"""Request rejection shared by chat orchestration and wire adapters."""

from typing import Any

from secbaas.community.api.bot_runtime import BotRateLimitError, BotServiceError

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
    """The current chat attempt received a rate_limit notification before final."""

    def __init__(
        self,
        message: str,
        *,
        content: str = "",
        rate_limit_message: str = "",
        ws_error_code: str | None = "LLM_CALL_RATE_LIMIT_EXCEEDED",
    ) -> None:
        super().__init__(message, ws_error_code=ws_error_code)
        self.content = content
        self.rate_limit_message = rate_limit_message or message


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
