"""Bot-message rate limit policy provider SPI (per-bot budget resolution)."""

from ._protocols import BotMessageRateLimitPolicyProvider
from ._settings import MessageRateLimitPolicySettings, MessageRateLimitSettings

__all__ = [
    "BotMessageRateLimitPolicyProvider",
    "MessageRateLimitPolicySettings",
    "MessageRateLimitSettings",
]
