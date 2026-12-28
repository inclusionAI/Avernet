"""Unified terminal chat failure model shared across chat orchestration and persistence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from secbaas.community.api.sse import StreamChunk

ChatFailureCategory = Literal["error", "rate_limit", "aborted"]

LLM_RATE_LIMIT_ERROR_CODE = "LLM_CALL_RATE_LIMIT_EXCEEDED"
BOT_RUN_ABORTED_ERROR_CODE = "BOT_RUN_ABORTED"
BOT_SESSION_CONNECTION_LOST_ERROR_CODE = "BOT_SESSION_CONNECTION_LOST"

# Transport-level disconnect sources (WS recv-loop close, a2a fallback leg
# loss) share one machine-readable code so availability failures stay
# distinguishable from engine business errors in baas_bot_run.error_code.
TRANSPORT_DISCONNECT_ERROR_CODES: dict[str, str] = {
    "disconnect": BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
    "fallback_disconnect": BOT_SESSION_CONNECTION_LOST_ERROR_CODE,
}


class _UnsetErrorCode:
    """Sentinel distinguishing "derive from the source map" from explicit ``None``.

    ``from_error`` must tell apart callers that omit ``error_code`` (engine
    payload events keep ``None`` unless the source is a transport disconnect)
    from callers that deliberately withhold it (COSEC pending/withheld WS
    frames pass ``None`` and must never get a fabricated code).
    """

    __slots__ = ()


_UNSET_ERROR_CODE = _UnsetErrorCode()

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


def nonblank_error_code(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def default_rate_limit_error_code(error_code: str | None = None) -> str:
    """Return a verified nonblank code or the canonical LLM rate-limit fallback."""
    return nonblank_error_code(error_code) or LLM_RATE_LIMIT_ERROR_CODE


def format_failure_message(
    error_msg: str,
    *,
    source: str,
    category: ChatFailureCategory,
    raw_error_code: str = "",
) -> str:
    msg = error_msg or f"{source} {category}"
    if raw_error_code and category == "error" and source != "error":
        return f"{raw_error_code} - {msg}"
    return msg


@dataclass(frozen=True, slots=True)
class ChatFailure:
    """Unified terminal chat failure with ``category`` as the single source of truth.

    ``__post_init__`` upgrades ``category="error"`` to ``"rate_limit"`` whenever a
    rate-limit ``error_code`` is attached (including via ``with_error_code``), while
    never fabricating an ``error_code`` so COSEC attribution stripping stays intact.
    """

    category: ChatFailureCategory
    message: str
    error_code: str | None = None
    source: str = "chat"
    stop_reason: str | None = None

    def __post_init__(self) -> None:
        if self.category == "error" and is_rate_limit_error_code(self.error_code):
            object.__setattr__(self, "category", "rate_limit")
            if not self.stop_reason:
                object.__setattr__(self, "stop_reason", "rate_limit")

    def with_error_code(self, error_code: str | None) -> ChatFailure:
        return ChatFailure(
            category=self.category,
            message=self.message,
            error_code=error_code,
            source=self.source,
            stop_reason=self.stop_reason,
        )

    @property
    def is_rate_limit(self) -> bool:
        return self.category == "rate_limit"

    @property
    def is_aborted(self) -> bool:
        return self.category == "aborted"

    def to_stream_chunk(self) -> StreamChunk:
        """Convert this failure into a StreamChunk.

        DefaultStreamConverter whitelists only public SSE fields (errorKind /
        stopReason), so carrying a verified error_code in chunk metadata keeps
        SSE frames unchanged while allowing unified DB persistence.
        """
        if self.category == "rate_limit":
            meta: dict[str, Any] = {"stopReason": self.stop_reason or "rate_limit"}
            if self.error_code:
                meta["error_code"] = self.error_code
            return StreamChunk(type="rate_limit", content=self.message, metadata=meta)

        if self.category == "aborted":
            meta = {"stopReason": self.stop_reason} if self.stop_reason else {}
            return StreamChunk(
                type="aborted",
                content=self.message,
                metadata=meta or None,
            )

        meta = {"error_code": self.error_code} if self.error_code is not None else {}
        return StreamChunk(
            type="error",
            content=self.message,
            metadata=meta or None,
        )

    @classmethod
    def from_stream_chunk(cls, chunk: StreamChunk) -> ChatFailure | None:
        """Extract a ChatFailure from a terminal StreamChunk, or None for other chunks."""
        meta = chunk.metadata if isinstance(chunk.metadata, dict) else {}
        if chunk.type == "aborted":
            return cls(
                category="aborted",
                message=chunk.content or "aborted",
                error_code=BOT_RUN_ABORTED_ERROR_CODE,
                stop_reason=meta.get("stopReason"),
            )
        if chunk.type == "rate_limit":
            return cls(
                category="rate_limit",
                message=chunk.content or "Rate limit exceeded",
                error_code=nonblank_error_code(meta.get("error_code")),
                stop_reason=meta.get("stopReason") or "rate_limit",
            )
        if chunk.type == "error":
            return cls(
                category="error",
                message=chunk.content or "stream error",
                error_code=nonblank_error_code(meta.get("error_code")),
            )
        return None

    @classmethod
    def from_error(
        cls,
        error_msg: str,
        *,
        source: str,
        raw_error_code: str = "",
        error_code: str | None | _UnsetErrorCode = _UNSET_ERROR_CODE,
    ) -> ChatFailure:
        """Materialize the terminal ``ChatFailure`` for a plain payload error.

        When ``error_code`` is omitted it is derived from the
        transport-disconnect attribution map for this ``source`` (transport
        disconnects get ``BOT_SESSION_CONNECTION_LOST``, engine sources stay
        ``None``). An explicit ``None`` or string always wins: COSEC
        pending/withheld WS frames rely on ``None`` staying ``None``.
        """
        resolved = (
            TRANSPORT_DISCONNECT_ERROR_CODES.get(source)
            if error_code is _UNSET_ERROR_CODE
            else error_code
        )
        return cls(
            category="error",
            message=format_failure_message(
                error_msg,
                source=source,
                category="error",
                raw_error_code=raw_error_code,
            ),
            error_code=resolved,
            source=source,
        )

    @classmethod
    def from_rate_limit_payload(cls, payload: dict[str, Any]) -> ChatFailure:
        reason = payload.get("stopReason") or "rate_limit"
        code = nonblank_error_code(payload.get("errorCode"))
        return cls(
            category="rate_limit",
            message=format_failure_message(
                payload.get("errorMessage", ""),
                source="chat",
                category="rate_limit",
            ),
            error_code=code,
            source="chat",
            stop_reason=reason,
        )

    @classmethod
    def from_aborted_payload(cls, payload: dict[str, Any]) -> ChatFailure:
        return cls(
            category="aborted",
            message=format_failure_message(
                payload.get("errorMessage", "aborted"),
                source="chat",
                category="aborted",
            ),
            error_code=BOT_RUN_ABORTED_ERROR_CODE,
            source="chat",
            stop_reason=payload.get("stopReason"),
        )
