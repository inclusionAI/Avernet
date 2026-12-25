"""Semantic contract for bot-message admission storage providers.

The core admission logic depends only on this interface. A provider (Redis Lua,
TBase's native ``RATELIMITER`` command, …) is a drop-in replacement and changes
no business logic.

Atomicity requirement: :meth:`BotMessageRateLimiter.try_acquire` MUST refill,
check, consume and persist the bucket state as one atomic operation on the
shared backend. A read-then-write under a process-local lock does not serialise
two BaaS replicas sharing one backend and would oversell the budget.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ._models import MessageRateLimitDecision, MessageRateLimitPolicy


@runtime_checkable
class BotMessageRateLimiter(Protocol):
    """Distributed token-bucket admission control keyed by target bot id."""

    async def try_acquire(
        self,
        *,
        bot_id: str,
        policy: MessageRateLimitPolicy,
    ) -> MessageRateLimitDecision:
        """Attempt to admit one message request for *bot_id*.

        Each call accounts for exactly one HTTP request — a streaming/SSE
        response is one admission, not one per chunk. Callers never refund a
        token for an upstream failure.

        Returns an allowed decision when a token was consumed, or a rejected
        decision carrying the time until a token refills.

        Raises
        ------
        MessageRateLimiterUnavailableError
            When the backend is unreachable, a bounded timeout expires, or it
            returns an unusable response. On an ambiguous timeout the provider
            must not retry (the token may already be consumed) and must raise
            with ``ambiguous=True``.
        """
        ...

    async def close(self) -> None:
        """Release backend resources. Must be idempotent."""
        ...
