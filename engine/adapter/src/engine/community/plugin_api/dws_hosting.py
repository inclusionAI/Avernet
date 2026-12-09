"""Persistence Plugin API, called by future hosting orchestration, not HTTP."""

from __future__ import annotations

from typing import Protocol

from engine.community.kernel.dws_hosting import (
    Binding,
    DirectMessage,
    IntakeResult,
    Turn,
    TurnOutcome,
)


class HostingStateStore(Protocol):
    """Atomic local state operations. Errors propagate; no external side effects.

    All times are trusted scheduler UTC epoch milliseconds. The caller owns
    authorization, time-of-day scheduling and history-reconciliation barriers.
    This port must not be exposed as a public management API without those gates.
    """

    def bind(self, binding: Binding) -> None:
        """Create disabled binding; exact retries succeed, identity changes fail."""
        ...

    def confirm_rule(self, binding_id: str, text: str) -> int:
        """Persist a confirmed rule and return its monotonically increasing version."""
        ...

    def set_enabled(self, binding_id: str, enabled: bool, *, now_ms: int) -> None:
        """Change enable epoch; discard queued work, never revive it on re-enable."""
        ...

    def set_takeover(
        self,
        binding_id: str,
        conversation_id: str,
        taken_over: bool,
        *,
        now_ms: int,
    ) -> None:
        """Change only this conversation's epoch and discard its queued work."""
        ...

    def ingest(
        self,
        binding_id: str,
        message: DirectMessage,
        *,
        now_ms: int,
    ) -> IntakeResult:
        """Deduplicate then persist; old, disabled and owner messages are not queued.

        Queued messages may wait durably for a batch slot. Backpressure must not
        discard eligible messages or prevent history reconciliation; storage bounds
        still apply. Messages expire five minutes after their source timestamp,
        not receipt/retry time; expired inputs retain deduplication but never queue.
        """
        ...

    def claim_ready(self, binding_id: str, *, now_ms: int) -> Turn | None:
        """Claim one due batch with current rule and only unexpired messages.

        Retire expired unsent backlog, including deferred work; preserve history.
        Frozen turns use their earliest message deadline and cannot be extended.
        """
        ...

    def get_turn(self, binding_id: str, turn_id: str) -> Turn:
        """Read the original snapshot after restart; never reissue it automatically."""
        ...

    def is_current(self, binding_id: str, turn_id: str) -> bool:
        """Check enabled/takeover epochs, not latest rule version; NOT a send lease."""
        ...

    def finish_turn(self, binding_id: str, turn_id: str, outcome: TurnOutcome) -> None:
        """Unknown keeps the conversation blocked; confirmed completion releases it."""
        ...
