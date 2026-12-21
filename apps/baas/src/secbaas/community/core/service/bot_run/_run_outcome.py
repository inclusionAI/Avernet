"""Terminal outcome persistence helpers for bot_run (COMPLETED / FAILED / RATE_LIMIT)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from secbaas.community.api.sse import StreamChunk
from secbaas.community.logger import get_logger

from ._chat_errors import (
    exception_ws_error_code,
    is_rate_limit_error,
    is_rate_limit_error_code,
)
from ._session_state import SessionState
from ._ws_failure import WsErrorChunk, WsFrame

logger = get_logger("core-bot-run")

LLM_RATE_LIMIT_ERROR_CODE = "LLM_CALL_RATE_LIMIT_EXCEEDED"


def apply_terminal_event(
    state: SessionState,
    session_key: str,
    error_msg: str,
    source: str,
    emit: Callable[[SessionState, StreamChunk], None],
    *,
    tracer: Any,
    terminal_state: str = "error",
    error_code: str = "",
    ws_error_code: str | None = None,
    pending_frame: WsFrame | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Apply a terminal WS chat/agent event (error or rate_limit) to SessionState.

    恢复该 session 捕获的 trace context，使终态日志的 traceid 关联原始请求
    （断连回调在后台 task 中执行，无活跃 context；引擎事件经 _with_session_trace
    已恢复，重复 attach 同一 context 幂等无害）。
    """
    msg = error_msg or f"{source} {terminal_state}"
    if error_code:
        msg = f"{error_code} - {msg}"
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
            source,
            terminal_state,
            session_key,
            msg,
        )
        state.state = terminal_state
        state.error_message = msg
        state.error_code = ws_error_code or (error_code or None)
        state.chat_complete.set()
        state.ws_error = None
        if terminal_state == "error" and (
            ws_error_code is not None or pending_frame is not None
        ):
            state.ws_error = WsErrorChunk(
                type="error",
                content=msg,
                error_code=ws_error_code,
                pending_frame=pending_frame,
            )
        chunk = state.ws_error or StreamChunk(
            type=terminal_state, content=msg, metadata=metadata
        )
        emit(state, chunk)
    finally:
        if token is not None:
            tracer.detach_context(token)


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
    if code == "BOT_RUN_ABORTED":
        repo.update_aborted(run_id, str(error))
        return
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
    """Persist pre-dispatch delivery failure as RATE_LIMIT or FAILED."""
    msg = (
        fallback_message
        if fallback_message is not None
        else f"{type(error).__name__}: {error}"
    )
    record_run_failure(repo, run_id, error, fallback_message=msg, use_error_code=False)


class StreamRunOutcomeTracker:
    """Tracks terminal final / error / rate_limit chunk across a streaming run."""

    def __init__(self) -> None:
        self.final_content: str = ""
        self.error_chunk: StreamChunk | None = None
        self.rate_limit_chunk: StreamChunk | None = None
        self.aborted_chunk: StreamChunk | None = None
        self.chunk_count: int = 0
        self.terminal: bool = False

    def observe(self, chunk: StreamChunk) -> None:
        self.chunk_count += 1
        if chunk.type == "aborted":
            self.aborted_chunk = chunk
            self.terminal = True
        elif chunk.type == "rate_limit":
            self.rate_limit_chunk = chunk
            self.terminal = True
        elif chunk.type == "final":
            self.final_content = chunk.content
            self.terminal = True
        elif chunk.type == "error":
            self.error_chunk = chunk
            self.terminal = True

    def finalize(
        self,
        repo: Any,
        run_id: str,
        *,
        extra: dict[str, Any] | None,
        update_error_fn: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        if self.aborted_chunk is not None:
            repo.update_aborted(run_id, self.aborted_chunk.content or "aborted")
        elif self.rate_limit_chunk is not None:
            meta = self.rate_limit_chunk.metadata or {}
            error_code = meta.get("error_code") or LLM_RATE_LIMIT_ERROR_CODE
            repo.update_rate_limit(
                run_id=run_id,
                error=self.rate_limit_chunk.content or "Rate limit exceeded",
                error_code=error_code,
            )
        elif self.error_chunk is not None:
            error_code = (
                self.error_chunk.error_code
                if isinstance(self.error_chunk, WsErrorChunk)
                else None
            )
            if is_rate_limit_error_code(error_code):
                repo.update_rate_limit(
                    run_id=run_id,
                    error=self.error_chunk.content or "Rate limit exceeded",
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
        else:
            repo.update_result(
                run_id=run_id,
                content_long=self.final_content,
                extra=extra,
            )
