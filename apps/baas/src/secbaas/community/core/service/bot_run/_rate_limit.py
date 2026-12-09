"""Shared helpers for TEClaw rate-limit handling across bot_run components."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from secbaas.community.api.bot_runtime import BotRateLimitError, BotResponse
from secbaas.community.api.sse import StreamChunk
from secbaas.community.logger import get_logger

from ._chat_errors import (
    BotSessionRateLimitError,
    ChatRequestError,
    exception_ws_error_code,
    is_rate_limit_error,
    is_rate_limit_error_code,
)
from ._session_state import SessionState
from ._ws_failure import WsErrorChunk, ack_error_code

logger = get_logger("core-bot-run")

LLM_RATE_LIMIT_ERROR_CODE = "LLM_CALL_RATE_LIMIT_EXCEEDED"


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


def handle_chat_rate_limit(
    state: SessionState,
    payload: dict[str, Any],
    session_key: str,
    event_run_id: Any,
    emit: Callable[[SessionState, StreamChunk], None],
) -> None:
    """Handle a non-terminal WS chat/state=rate_limit notification frame."""
    rate_limit_msg = payload.get("errorMessage") or ""
    stop_reason = payload.get("stopReason") or "rate_limit"
    state.rate_limited = True
    state.rate_limit_message = rate_limit_msg
    logger.warning(
        "[chat] rate_limit: sessionKey=%s, runId=%s, stopReason=%s, errorMessage=%s",
        session_key,
        event_run_id,
        stop_reason,
        rate_limit_msg,
    )
    emit(
        state,
        StreamChunk(
            type="rate_limit",
            content=rate_limit_msg,
            metadata={"stopReason": stop_reason},
        ),
    )


def build_final_stream_chunk(state: SessionState, text: str) -> StreamChunk:
    """Build a final StreamChunk, preserving rate-limit provenance if observed."""
    meta = (
        {"rate_limited": True, "rate_limit_message": state.rate_limit_message}
        if state.rate_limited
        else None
    )
    return StreamChunk(type="final", content=text, metadata=meta)


def to_rate_limit_bot_response(exc: BotSessionRateLimitError) -> BotResponse:
    """Convert a non-streaming LLM rate-limit exception into a tagged BotResponse."""
    return BotResponse(
        content=exc.content,
        metadata={
            "rate_limited": True,
            "rate_limit_message": exc.rate_limit_message,
            "rate_limit_error_code": exc.ws_error_code,
        },
    )


def to_bot_rate_limit_error(exc: ChatRequestError) -> BotRateLimitError | None:
    """Translate a rate-limit ChatRequestError into a domain BotRateLimitError."""
    if not is_rate_limit_error(exc):
        return None
    return BotRateLimitError(
        exc.error_message or str(exc),
        error_code=exc.error_code or exc.ws_error_code,
        details=exc.details,
        retryable=True if exc.retryable is None else bool(exc.retryable),
        retry_after_ms=exc.retry_after_ms,
    )


def record_run_failure(
    repo: Any,
    run_id: str,
    error: BaseException,
    *,
    fallback_message: str | None = None,
    use_error_code: bool = True,
) -> None:
    """Persist run failure as RATE_LIMIT for rate-limit errors, else FAILED."""
    code = exception_ws_error_code(error)
    if is_rate_limit_error(error):
        repo.update_rate_limit(run_id=run_id, error=str(error), error_code=code)
        return
    msg = fallback_message if fallback_message is not None else str(error)
    if use_error_code and code is not None:
        repo.update_error(run_id=run_id, error=msg, error_code=code)
    else:
        repo.update_error(run_id=run_id, error=msg)


def record_deliver_failure(
    repo: Any,
    run_id: str,
    error: BaseException,
    fallback_message: str | None = None,
) -> None:
    """Persist BCN/Runner pre-dispatch delivery failure as RATE_LIMIT or FAILED."""
    msg = (
        fallback_message
        if fallback_message is not None
        else f"{type(error).__name__}: {error}"
    )
    record_run_failure(repo, run_id, error, fallback_message=msg, use_error_code=False)


def translate_send_error(
    exc: Exception,
    session_id: str,
    baas_session_id: str | None,
    mark_failed: Callable[..., None],
    safe_msg: Callable[[BaseException], str],
    concurrent_exc_cls: type[BaseException],
) -> BaseException:
    """Translate BaasBotService.send_message exceptions with rate-limit support."""
    from secbaas.community.api.bot_runtime import BotServiceError

    if isinstance(exc, concurrent_exc_cls):
        mark_failed(baas_session_id, err_msg=f"Concurrent request: {exc}")
        return BotServiceError(f"Concurrent request on session {session_id}: {exc}")
    mark_failed(baas_session_id, err_msg=safe_msg(exc))
    if isinstance(exc, ChatRequestError):
        rl = to_bot_rate_limit_error(exc)
        if rl is not None:
            return rl
    logger.warning("Failed to send message: %s", exc)
    return BotServiceError(f"Failed to send message: {safe_msg(exc)}")


def record_run_result(
    repo: Any,
    run_id: str,
    response: Any,
    extra: dict[str, Any] | None,
) -> None:
    """Persist a completed BotResponse as RATE_LIMIT if tagged, else COMPLETED."""
    meta = response.metadata if isinstance(response.metadata, dict) else {}
    if meta.get("rate_limited"):
        repo.update_rate_limit(
            run_id=run_id,
            error=meta.get("rate_limit_message") or "Rate limit exceeded",
            error_code=meta.get("rate_limit_error_code") or LLM_RATE_LIMIT_ERROR_CODE,
            content_long=response.content,
            extra=extra,
        )
    else:
        repo.update_result(run_id=run_id, content_long=response.content, extra=extra)


class StreamRateLimitTracker:
    """Tracks rate_limit / final / error chunks across a streaming run."""

    def __init__(self) -> None:
        self.final_content: str = ""
        self.error_chunk: StreamChunk | None = None
        self.rate_limited: bool = False
        self.rate_limit_message: str = ""

    def observe(self, chunk: StreamChunk) -> None:
        if chunk.type == "rate_limit":
            self.rate_limited = True
            if chunk.content:
                self.rate_limit_message = chunk.content
        elif chunk.type == "final":
            self.final_content = chunk.content
            if chunk.metadata and chunk.metadata.get("rate_limited"):
                self.rate_limited = True
                if chunk.metadata.get("rate_limit_message"):
                    self.rate_limit_message = str(chunk.metadata["rate_limit_message"])
        elif chunk.type == "error":
            self.error_chunk = chunk

    def finalize(
        self,
        repo: Any,
        run_id: str,
        *,
        extra: dict[str, Any] | None,
        update_error_fn: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        if self.error_chunk is not None:
            error_code = (
                self.error_chunk.error_code
                if isinstance(self.error_chunk, WsErrorChunk)
                else None
            )
            if self.rate_limited or is_rate_limit_error_code(error_code):
                repo.update_rate_limit(
                    run_id=run_id,
                    error=self.error_chunk.content
                    or self.rate_limit_message
                    or "rate limit",
                    error_code=error_code,
                )
            elif update_error_fn is not None:
                update_error_fn(
                    run_id, self.error_chunk.content or "stream error", error_code
                )
            else:
                repo.update_error(
                    run_id=run_id,
                    error=self.error_chunk.content or "stream error",
                    error_code=error_code,
                )
        elif self.rate_limited:
            repo.update_rate_limit(
                run_id=run_id,
                error=self.rate_limit_message or "LLM call rate limited",
                error_code=LLM_RATE_LIMIT_ERROR_CODE,
                content_long=self.final_content,
                extra=extra,
            )
        else:
            repo.update_result(
                run_id=run_id,
                content_long=self.final_content,
                extra=extra,
            )
