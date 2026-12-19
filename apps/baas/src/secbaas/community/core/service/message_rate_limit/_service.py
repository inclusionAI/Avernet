"""Provider-agnostic admission logic for bot-message rate limiting.

The service decides *which* budget applies to a target bot and *how a storage
failure is handled* (fail open, never a 429). It knows nothing about HTTP or
about any storage backend; the router maps a confirmed rejection to 429 and the
plugin is injected.
"""

from __future__ import annotations

from secbaas.community.api.message_rate_limit import MessageRateLimitAdmissionOutcome
from secbaas.community.logger import get_logger
from secbaas.community.spi.message_rate_limiter import (
    BotMessageRateLimiter,
    MessageRateLimiterUnavailableError,
)

from ._resolver import BotMessageRateLimitPolicyResolver

logger = get_logger("core-service")


_ALLOWED = MessageRateLimitAdmissionOutcome(allowed=True)


class BotMessageRateLimitService:
    """Decides admission for one target bot's OpenAPI message request.

    Args:
        limiter: the semantic rate limiter (TBase-backed in production).
        resolver: resolves the budget per bot; ``None`` when disabled, in which
            case every request is admitted without touching the backend.
    """

    def __init__(
        self,
        *,
        limiter: BotMessageRateLimiter,
        resolver: BotMessageRateLimitPolicyResolver | None,
    ) -> None:
        self._limiter = limiter
        self._resolver = resolver

    @property
    def enabled(self) -> bool:
        return self._resolver is not None

    async def admit(self, *, bot_id: str) -> MessageRateLimitAdmissionOutcome:
        if self._resolver is None:
            return _ALLOWED
        if not bot_id or not bot_id.strip():
            # Never invent a shared empty-key bucket; such a request keeps its
            # pre-existing behaviour and is forwarded.
            logger.warning(
                "message rate limit skipped: empty bot_id; forwarding without limiting"
            )
            return _ALLOWED

        policy = self._resolver.resolve(bot_id)
        try:
            decision = await self._limiter.try_acquire(bot_id=bot_id, policy=policy)
        except MessageRateLimiterUnavailableError as exc:
            # Fail OPEN: a storage failure must never be reported as quota
            # exhaustion. Record it distinctly from a rejection and forward.
            logger.warning(
                "message rate limit dependency failure (ambiguous=%s) bot_id=%s; "
                "failing open: %s",
                exc.ambiguous,
                bot_id,
                exc,
            )
            return _ALLOWED

        if decision.allowed:
            logger.info(
                "rate_limit decision=allow bot_id=%s remaining=%.3f burst=%d",
                bot_id,
                decision.remaining_tokens,
                policy.burst,
            )
            return _ALLOWED

        logger.info(
            "rate_limit decision=reject bot_id=%s remaining=%.3f burst=%d "
            "retry_after=%.3fs",
            bot_id,
            decision.remaining_tokens,
            policy.burst,
            decision.retry_after_seconds,
        )
        return MessageRateLimitAdmissionOutcome(
            allowed=False,
            retry_after_seconds=decision.retry_after_seconds,
        )
