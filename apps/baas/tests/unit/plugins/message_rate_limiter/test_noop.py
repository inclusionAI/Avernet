"""Unit tests for the default no-op message rate limiter."""

from __future__ import annotations

import pytest

from secbaas.community.plugins.message_rate_limiter import NoopMessageRateLimiter
from secbaas.community.spi.message_rate_limiter import (
    BotMessageRateLimiter,
    MessageRateLimitPolicy,
)


def test_noop_satisfies_the_spi_contract() -> None:
    assert isinstance(NoopMessageRateLimiter(), BotMessageRateLimiter)


@pytest.mark.asyncio
async def test_noop_admits_everything_and_closes_cleanly() -> None:
    limiter = NoopMessageRateLimiter()

    decision = await limiter.try_acquire(
        bot_id="bot-1", policy=MessageRateLimitPolicy(rate=1.0, burst=3)
    )
    await limiter.close()

    assert decision.allowed is True
    assert decision.remaining_tokens == 3.0
