"""Bot-message rate limiting (OpenAPI message entry, target-bot token bucket)."""

from secbaas.community.api.message_rate_limit import MessageRateLimitAdmissionOutcome

from ._builder import build_bot_message_rate_limit_service
from ._config import MessageRateLimitPolicySettings, MessageRateLimitSettings
from ._resolver import BotMessageRateLimitPolicyResolver
from ._service import BotMessageRateLimitService

__all__ = [
    "BotMessageRateLimitPolicyResolver",
    "BotMessageRateLimitService",
    "MessageRateLimitAdmissionOutcome",
    "MessageRateLimitPolicySettings",
    "MessageRateLimitSettings",
    "build_bot_message_rate_limit_service",
]
