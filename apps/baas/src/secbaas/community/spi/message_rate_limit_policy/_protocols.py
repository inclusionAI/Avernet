"""Semantic contract for bot-message rate limit policy providers.

The admission service asks the selected provider for the budget that applies
to a target bot. The community default (``config_file``) reads the static
``message_rate_limit`` section; enterprise overlays can register a provider
that loads budgets dynamically without changing core admission logic.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy


@runtime_checkable
class BotMessageRateLimitPolicyProvider(Protocol):
    """Resolves the applicable budget for a target bot id."""

    async def resolve(self, *, bot_id: str) -> MessageRateLimitPolicy:
        """Return the budget that applies to *bot_id*.

        Called only when message rate limiting is enabled. A provider returns
        the per-bot override when present and falls back to its default budget
        otherwise.
        """
        ...

    async def close(self) -> None:
        """Release provider resources. Must be idempotent."""
        ...
