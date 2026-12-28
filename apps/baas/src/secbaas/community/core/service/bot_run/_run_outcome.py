"""Terminal outcome persistence helpers for bot_run (COMPLETED / FAILED / RATE_LIMIT / ABORTED)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from secbaas.community.api.sse import StreamChunk
from secbaas.community.logger import get_logger

from ._chat_errors import (
    exception_ws_error_code,
    is_rate_limit_error,
)
from ._chat_failure import (
    BOT_RUN_ABORTED_ERROR_CODE,
    ChatFailure,
    default_rate_limit_error_code,
)
from ._session_state import SessionState
from ._ws_failure import WsFrame, event_error_code, event_matches_ack

logger = get_logger("core-bot-run")


def apply_terminal_failure(
    state: SessionState,
    session_key: str,
    failure: ChatFailure,
    emit: Callable[[SessionState, StreamChunk], None],
    *,
    tracer: Any,
    pending_frame: WsFrame | None = None,
) -> None:
    """Apply a unified ChatFailure to SessionState and emit its StreamChunk.

    恢复该 session 捕获的 trace context，使终态日志的 traceid 关联原始请求
    （断连回调在后台 task 中执行，无活跃 context；引擎事件经 _with_session_trace
    已恢复，重复 attach 同一 context 幂等无害）。
    """
    if state.chat_complete.is_set():
        return
    token = (
        tracer.attach_context(state.trace_context)
        if state.trace_context is not None
        else None
    )
    try:
        logger.warning(
            "[%s] %s: sessionKey=%s, errMsg=%s",
            failure.source,
            failure.category,
            session_key,
            failure.message,
        )
        state.state = failure.category
        state.terminal_failure = failure
        state.pending_failure_frame = pending_frame
        state.chat_complete.set()
        emit(state, failure.to_stream_chunk())
    finally:
        if token is not None:
            tracer.detach_context(token)


def resolve_terminal_failure(
    state: SessionState,
    session_key: str,
    *,
    contending_claims: int = 0,
) -> ChatFailure | None:
    """Resolve SessionState.terminal_failure, validating any pending WS error frame.

    Never fabricates a default error_code; COSEC attribution stripping stays intact.
    ``contending_claims`` is the number of OTHER live sessions whose settled ACK
    also matches the pending frame; when more than one session claims the frame
    the code is withheld (delivery-side ambiguity must survive resolution too).
    """
    failure = state.terminal_failure
    if failure is None:
        return None
    if state.pending_failure_frame is not None:
        resolved_code = (
            event_error_code(state.pending_failure_frame)
            if event_matches_ack(state.pending_failure_frame, state.ws_ack, session_key)
            and contending_claims == 0
            else None
        )
        failure = failure.with_error_code(resolved_code)
        state.terminal_failure = failure
        state.pending_failure_frame = None
    return failure


def persist_run_failure(
    repo: Any,
    run_id: str,
    failure: ChatFailure,
    *,
    use_error_code: bool = True,
    update_error_fn: Callable[[str, str, str | None], None] | None = None,
) -> None:
    """Unified persistence entry point for both non-streaming and streaming failures."""
    if failure.is_aborted:
        repo.update_aborted(run_id, failure.message or "aborted")
        return
    if failure.is_rate_limit:
        repo.update_rate_limit(
            run_id=run_id,
            error=failure.message or "Rate limit exceeded",
            error_code=default_rate_limit_error_code(failure.error_code),
        )
        return
    msg = failure.message or "stream error"
    code = failure.error_code if use_error_code else None
    if update_error_fn is not None:
        update_error_fn(run_id, msg, code)
    elif code is not None:
        repo.update_error(run_id=run_id, error=msg, error_code=code)
    else:
        repo.update_error(run_id=run_id, error=msg)


def failure_from_exception(
    error: BaseException,
    *,
    fallback_message: str | None = None,
) -> ChatFailure:
    """Translate a raised exception into a ChatFailure for unified persistence."""
    code = exception_ws_error_code(error)
    if code == BOT_RUN_ABORTED_ERROR_CODE:
        return ChatFailure(
            category="aborted",
            message=str(error) or "aborted",
            error_code=BOT_RUN_ABORTED_ERROR_CODE,
        )
    if is_rate_limit_error(error):
        msg = fallback_message if fallback_message is not None else str(error)
        return ChatFailure(
            category="rate_limit",
            message=msg or "Rate limit exceeded",
            error_code=default_rate_limit_error_code(code),
            stop_reason="rate_limit",
        )
    msg = fallback_message if fallback_message is not None else str(error)
    return ChatFailure(category="error", message=msg, error_code=code)


def persist_stream_exception(
    repo: Any,
    run_id: str,
    error: BaseException,
    write_chunk: Callable[[StreamChunk], None],
    *,
    update_error_fn: Callable[[str, str, str | None], None] | None = None,
) -> None:
    """Emit a terminal chunk and persist a queued-stream exception via ChatFailure."""
    logger.exception("[BotRunExecutor] stream failed run_id=%s: %s", run_id, error)
    failure = failure_from_exception(
        error,
        fallback_message=None
        if is_rate_limit_error(error)
        else "stream execution failed",
    )
    write_chunk(failure.to_stream_chunk())
    persist_run_failure(repo, run_id, failure, update_error_fn=update_error_fn)


def record_run_failure(
    repo: Any,
    run_id: str,
    error: BaseException,
    *,
    fallback_message: str | None = None,
    use_error_code: bool = True,
) -> None:
    """Persist run failure via unified ChatFailure -> persist_run_failure()."""
    failure = failure_from_exception(error, fallback_message=fallback_message)
    persist_run_failure(repo, run_id, failure, use_error_code=use_error_code)


def record_deliver_failure(
    repo: Any,
    run_id: str,
    error: BaseException,
    fallback_message: str | None = None,
) -> None:
    """Persist pre-dispatch delivery failure as RATE_LIMIT or FAILED.

    Rate-limit notifications preserve the user-facing error message without a
    Python exception class prefix; unexpected errors keep the type prefix for
    diagnostics.
    """
    if is_rate_limit_error(error):
        msg = fallback_message if fallback_message is not None else str(error)
    else:
        msg = (
            fallback_message
            if fallback_message is not None
            else f"{type(error).__name__}: {error}"
        )
    record_run_failure(repo, run_id, error, fallback_message=msg, use_error_code=False)


class StreamRunOutcomeTracker:
    """Tracks terminal final or ChatFailure across a streaming run."""

    def __init__(self) -> None:
        self.final_content: str = ""
        self.terminal_failure: ChatFailure | None = None
        self.chunk_count: int = 0
        self.terminal: bool = False

    def observe(self, chunk: StreamChunk) -> None:
        self.chunk_count += 1
        if chunk.type == "final":
            self.final_content = chunk.content
            self.terminal = True
            return
        failure = ChatFailure.from_stream_chunk(chunk)
        if failure is not None:
            self.terminal_failure = failure
            self.terminal = True

    def finalize(
        self,
        repo: Any,
        run_id: str,
        *,
        extra: dict[str, Any] | None,
        update_error_fn: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        if self.terminal_failure is not None:
            persist_run_failure(
                repo,
                run_id,
                self.terminal_failure,
                update_error_fn=update_error_fn,
            )
            return
        repo.update_result(
            run_id=run_id,
            content_long=self.final_content,
            extra=extra,
        )
