"""Database-backed bot-message rate limit policy provider.

Selected by ``plugins.message_rate_limit_policy: "bot_qpm_config"``. Reads a
positive ``baas_bot_qpm_config.ingress_qpm`` for the target bot and maps that
per-minute budget to a token bucket (``rate = ingress_qpm / 60``, ``burst =
ingress_qpm``). A bot without a record or without a positive ``ingress_qpm``
has no configured budget, so the provider returns ``None`` and admission
leaves that bot unlimited.
"""

from __future__ import annotations

from secbaas.community.core.repository.bot_qpm import BotQpmRecord, BotQpmRepository
from secbaas.community.logger import get_logger
from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy

logger = get_logger("plugin-message-rate-limit-policy")


class BotQpmConfigMessageRateLimitPolicyProvider:
    """Resolve a bot's ingress budget from ``baas_bot_qpm_config``."""

    def __init__(self, *, repository: BotQpmRepository) -> None:
        self._repository = repository

    async def resolve(self, *, bot_id: str) -> MessageRateLimitPolicy | None:
        record = self._load_record(bot_id)
        if record is None:
            return None
        ingress_qpm = record.ingress_qpm
        if ingress_qpm is None or ingress_qpm <= 0:
            return None
        return MessageRateLimitPolicy(
            rate=ingress_qpm / 60.0,
            burst=ingress_qpm,
        )

    def _load_record(self, bot_id: str) -> BotQpmRecord | None:
        try:
            return self._repository.get_by_bot_id(bot_id)
        except Exception as exc:  # noqa: BLE001 - a DB failure leaves the bot unlimited
            logger.warning(
                "bot_qpm_config policy lookup failed for %s; treating the bot "
                "as unlimited: %s",
                bot_id,
                exc,
            )
            return None

    async def close(self) -> None:
        return None


__all__ = ["BotQpmConfigMessageRateLimitPolicyProvider"]
