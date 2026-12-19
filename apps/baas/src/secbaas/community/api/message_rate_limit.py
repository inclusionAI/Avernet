"""Admission boundary for OpenAPI message rate limiting.

Adapters depend on this narrow protocol instead of importing the core service,
keeping the web layer free of concrete domain-service imports. The core service
implements it structurally.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class MessageRateLimitAdmissionOutcome:
    """Result of one bot-message admission decision."""

    allowed: bool
    retry_after_seconds: float = 0.0

    @property
    def should_reject(self) -> bool:
        """True only for a confirmed rejection — the one case that blocks the call."""
        return not self.allowed


@runtime_checkable
class BotMessageRateLimitAdmission(Protocol):
    """Admission seam used by the OpenAPI message adapters."""

    async def admit(self, *, bot_id: str) -> MessageRateLimitAdmissionOutcome:
        """Decide whether one message request for *bot_id* may proceed."""
        ...
