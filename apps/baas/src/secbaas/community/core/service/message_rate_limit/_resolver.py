"""Policy resolution for bot-message admission.

The resolver holds only validated policies. Resolution is pure and synchronous:
a per-bot override wins over the default; every other bot keeps the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy


@dataclass(frozen=True)
class BotMessageRateLimitPolicyResolver:
    """Resolves the applicable budget for a target bot id."""

    default: MessageRateLimitPolicy
    overrides: Mapping[str, MessageRateLimitPolicy] = field(
        default_factory=lambda: dict[str, MessageRateLimitPolicy]()
    )

    def resolve(self, bot_id: str) -> MessageRateLimitPolicy:
        return self.overrides.get(bot_id, self.default)
