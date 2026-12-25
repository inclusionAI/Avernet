"""Bot-message rate limiting (OpenAPI message entry, target-bot token bucket)."""

from secbaas.community.api.message_rate_limit import MessageRateLimitAdmissionOutcome
from secbaas.community.spi.message_rate_limit_policy import (
    MessageRateLimitPolicySettings,
    MessageRateLimitSettings,
)

from ._builder import build_bot_message_rate_limit_service
from ._service import BotMessageRateLimitService

__all__ = [
    "BotMessageRateLimitService",
    "MessageRateLimitAdmissionOutcome",
    "MessageRateLimitPolicySettings",
    "MessageRateLimitSettings",
    "build_bot_message_rate_limit_service",
]
