"""Config-file backed bot-message rate limit policy provider.

Selected by ``plugins.message_rate_limit_policy: "config_file"`` (the
community default). Reads the static ``message_rate_limit.default`` and
``message_rate_limit.overrides`` budgets: an exact-match override wins, every
other bot keeps the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from secbaas.community.api import ConfigError
from secbaas.community.spi.message_rate_limit_policy import (
    MessageRateLimitPolicySettings,
    MessageRateLimitSettings,
)
from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy


def _to_policy(settings: MessageRateLimitPolicySettings) -> MessageRateLimitPolicy:
    return MessageRateLimitPolicy(rate=settings.rate, burst=settings.burst)


class ConfigFileMessageRateLimitPolicyProvider:
    """Resolves per-bot budgets from the static ``message_rate_limit`` section."""

    def __init__(self, *, section: Mapping[str, Any] | None = None) -> None:
        try:
            settings = MessageRateLimitSettings.model_validate(dict(section or {}))
        except ValidationError as exc:
            raise ConfigError(f"message_rate_limit config is invalid: {exc}") from exc
        if settings.enabled and settings.default is None:
            raise ConfigError(
                "message_rate_limit config is invalid: enabled is true but "
                "default is unset; configure message_rate_limit.default.rate "
                "and .burst (no implicit unlimited default is applied)"
            )
        self._default = (
            _to_policy(settings.default) if settings.default is not None else None
        )
        self._overrides = {
            bot_id: _to_policy(policy) for bot_id, policy in settings.overrides.items()
        }

    async def resolve(self, *, bot_id: str) -> MessageRateLimitPolicy:
        if self._default is None:
            raise ConfigError(
                "message_rate_limit has no default budget; "
                "policy resolution is unavailable"
            )
        return self._overrides.get(bot_id, self._default)

    async def close(self) -> None:
        """No-op: stateless provider with no resources to release."""
        pass
