"""Terminal outcome persistence helpers for bot_run (COMPLETED / FAILED / RATE_LIMIT)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from secbaas.community.api.sse import StreamChunk

from ._chat_errors import (
    exception_ws_error_code,
    is_rate_limit_error,
    is_rate_limit_error_code,
)
from ._ws_failure import WsErrorChunk

LLM_RATE_LIMIT_ERROR_CODE = "LLM_CALL_RATE_LIMIT_EXCEEDED"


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
    """Persist pre-dispatch delivery failure as RATE_LIMIT or FAILED."""
    msg = (
        fallback_message
        if fallback_message is not None
        else f"{type(error).__name__}: {error}"
    )
    record_run_failure(repo, run_id, error, fallback_message=msg, use_error_code=False)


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


class StreamRunOutcomeTracker:
    """Tracks final / error / rate_limit chunks across a streaming run."""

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
