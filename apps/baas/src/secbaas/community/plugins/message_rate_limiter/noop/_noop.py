"""No-op bot-message rate limiter — the default, unlimited provider."""

from __future__ import annotations

from secbaas.community.spi.message_rate_limiter import (
    MessageRateLimitDecision,
    MessageRateLimitPolicy,
)


class NoopMessageRateLimiter:
    """Admits every request without touching any backend.

    Selected by ``plugins.message_rate_limiter: "noop"``. Enabling
    ``message_rate_limit`` with this provider is refused at composition time, so
    this class can never silently stand in for a real limiter.
    """

    async def try_acquire(
        self,
        *,
        bot_id: str,
        policy: MessageRateLimitPolicy,
    ) -> MessageRateLimitDecision:
        return MessageRateLimitDecision.allow(remaining_tokens=float(policy.burst))

    async def close(self) -> None:
        return None
