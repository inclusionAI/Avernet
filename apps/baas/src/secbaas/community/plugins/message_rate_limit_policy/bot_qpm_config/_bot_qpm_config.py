"""Database-backed bot-message rate limit policy provider.

Selected by ``plugins.message_rate_limit_policy: "bot_qpm_config"``. Reads a
positive ``baas_bot_qpm_config.ingress_qpm`` for the target bot and maps that
per-minute budget to a token bucket (``rate = ingress_qpm / 60``, ``burst =
ingress_qpm``). Bots without a configured ``ingress_qpm`` fall back to the
static ``message_rate_limit.default`` / ``overrides`` budgets.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from secbaas.community.core.repository.bot_qpm import BotQpmRepository
from secbaas.community.logger import get_logger
from secbaas.community.plugins.message_rate_limit_policy.config_file import (
    ConfigFileMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limit_policy import (
    BotMessageRateLimitPolicyProvider,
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
        self._fallback = ConfigFileMessageRateLimitPolicyProvider(section=section)

    async def resolve(self, *, bot_id: str) -> MessageRateLimitPolicy:
        record = self._load_record(bot_id)
        ingress_qpm = (
            getattr(record, "ingress_qpm", None) if record is not None else None
        )
        if (
            isinstance(ingress_qpm, int)
            and not isinstance(ingress_qpm, bool)
            and ingress_qpm > 0
        ):
            return MessageRateLimitPolicy(
                rate=ingress_qpm / 60.0,
                burst=ingress_qpm,
            )
        return await self._fallback.resolve(bot_id=bot_id)

    def _load_record(self, bot_id: str):
        try:
            return self._repository.get_by_bot_id(bot_id)
        except Exception as exc:  # noqa: BLE001 - a DB failure falls back to static config
            logger.warning(
                "bot_qpm_config policy lookup failed for %s; falling back to "
                "static message_rate_limit config: %s",
                bot_id,
                exc,
            )
            return None

    async def close(self) -> None:
        return None


__all__ = ["BotQpmConfigMessageRateLimitPolicyProvider"]
