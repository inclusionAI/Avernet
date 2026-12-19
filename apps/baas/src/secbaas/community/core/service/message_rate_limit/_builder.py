"""Compose the bot-message admission service from configuration.

Configuration errors fail composition loudly: enabling rate limiting with the
``noop`` provider, or with no default budget, is a :class:`ConfigError` — the
service never boots into a silently-unlimited state. Runtime storage
unavailability is a different concern: it fails open inside the service.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from secbaas.community.api import ConfigError
from secbaas.community.spi.message_rate_limiter import (
    BotMessageRateLimiter,
    MessageRateLimitPolicy,
)

from ._config import MessageRateLimitSettings
from ._resolver import BotMessageRateLimitPolicyResolver
from ._service import BotMessageRateLimitService


def _to_policy(settings: Any) -> MessageRateLimitPolicy:
    return MessageRateLimitPolicy(rate=settings.rate, burst=settings.burst)


def build_bot_message_rate_limit_service(
    *,
    section: Mapping[str, Any] | None,
    limiter: BotMessageRateLimiter,
    provider_name: str,
) -> BotMessageRateLimitService:
    """Build the admission service, validating the configuration section."""
    try:
        settings = MessageRateLimitSettings.model_validate(dict(section or {}))
    except ValidationError as exc:
        raise ConfigError(f"message_rate_limit config is invalid: {exc}") from exc

    if not settings.enabled:
        return BotMessageRateLimitService(limiter=limiter, resolver=None)

    if provider_name == "noop":
        raise ConfigError(
            "message_rate_limit.enabled is true but plugins.message_rate_limiter "
            "selects no provider ('noop'). Select the 'tbase' provider; the "
            "service will not fall back to unlimited admission."
        )
    if settings.default is None:  # pragma: no cover - guarded by the schema
        raise ConfigError("message_rate_limit.enabled is true but default is unset")

    overrides = {
        bot_id: _to_policy(policy) for bot_id, policy in settings.overrides.items()
    }
    resolver = BotMessageRateLimitPolicyResolver(
        default=_to_policy(settings.default),
        overrides=overrides,
    )
    return BotMessageRateLimitService(limiter=limiter, resolver=resolver)
