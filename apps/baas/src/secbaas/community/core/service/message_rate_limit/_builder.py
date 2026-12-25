"""Compose the bot-message admission service from configuration.

Configuration errors fail composition loudly: enabling rate limiting with the
``noop`` provider, or with the ``config_file`` policy provider and no default
budget, is a :class:`ConfigError` — the service never boots into a
silently-unlimited state. Runtime storage unavailability is a different
concern: it fails open inside the service.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from secbaas.community.api import ConfigError
from secbaas.community.spi.message_rate_limit_policy import (
    BotMessageRateLimitPolicyProvider,
    MessageRateLimitSettings,
)
from secbaas.community.spi.message_rate_limiter import BotMessageRateLimiter

from ._service import BotMessageRateLimitService


def build_bot_message_rate_limit_service(
    *,
    section: Mapping[str, Any] | None,
    limiter: BotMessageRateLimiter,
    limiter_provider_name: str,
    policy_provider_name: str,
    policy_provider: BotMessageRateLimitPolicyProvider,
) -> BotMessageRateLimitService:
    """Build the admission service, validating the configuration section."""
    try:
        settings = MessageRateLimitSettings.model_validate(dict(section or {}))
    except ValidationError as exc:
        raise ConfigError(f"message_rate_limit config is invalid: {exc}") from exc

    if not settings.enabled:
        return BotMessageRateLimitService(limiter=limiter, policy_provider=None)

    if limiter_provider_name == "noop":
        raise ConfigError(
            "message_rate_limit.enabled is true but plugins.message_rate_limiter "
            "selects no provider ('noop'). Select the 'tbase' provider; the "
            "service will not fall back to unlimited admission."
        )
    if policy_provider_name == "config_file" and settings.default is None:
        raise ConfigError(
            "message_rate_limit.enabled is true but message_rate_limit.default "
            "is unset: configure message_rate_limit.default.rate and .burst "
            "for the config_file policy provider"
        )

    return BotMessageRateLimitService(limiter=limiter, policy_provider=policy_provider)
