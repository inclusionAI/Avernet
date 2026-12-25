"""Database-backed bot-message rate limit policy provider.

Selected by ``plugins.message_rate_limit_policy: "bot_qpm_config"``. Reads a
positive ``baas_bot_qpm_config.ingress_qpm`` for the target bot and maps that
per-minute budget to a token bucket (``rate = ingress_qpm / 60``, ``burst =
ingress_qpm``). Bots without a configured ``ingress_qpm`` fall back to the
static ``message_rate_limit.default`` budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from secbaas.community.api import ConfigError
from secbaas.community.core.repository.bot_qpm import BotQpmRecord, BotQpmRepository
from secbaas.community.logger import get_logger
from secbaas.community.spi.message_rate_limit_policy import (
    MessageRateLimitSettings,
)
from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy

logger = get_logger("plugin-message-rate-limit-policy")


class BotQpmConfigMessageRateLimitPolicyProvider:
    """Resolve a bot's ingress budget from ``baas_bot_qpm_config``."""

    def __init__(
        self,
        *,
        repository: BotQpmRepository,
        section: Mapping[str, Any] | None = None,
    ) -> None:
        self._repository = repository
        try:
            settings = MessageRateLimitSettings.model_validate(dict(section or {}))
        except ValidationError as exc:
            raise ConfigError(f"message_rate_limit config is invalid: {exc}") from exc
        self._default = (
            MessageRateLimitPolicy(
                rate=settings.default.rate,
                burst=settings.default.burst,
            )
            if settings.default is not None
            else None
        )

    async def resolve(self, *, bot_id: str) -> MessageRateLimitPolicy:
        record = self._load_record(bot_id)
        if record is not None and record.ingress_qpm is not None:
            ingress_qpm = record.ingress_qpm
            if ingress_qpm > 0:
                return MessageRateLimitPolicy(
                    rate=ingress_qpm / 60.0,
                    burst=ingress_qpm,
                )
        if self._default is None:
            raise ConfigError(
                "message_rate_limit has no default budget; "
                "policy resolution is unavailable"
            )
        return self._default

    def _load_record(self, bot_id: str) -> BotQpmRecord | None:
        try:
            return self._repository.get_by_bot_id(bot_id)
        except Exception as exc:  # noqa: BLE001 - a DB failure falls back to the static default
            logger.warning(
                "bot_qpm_config policy lookup failed for %s; falling back to "
                "static message_rate_limit.default: %s",
                bot_id,
                exc,
            )
            return None

    async def close(self) -> None:
        return None


__all__ = ["BotQpmConfigMessageRateLimitPolicyProvider"]
