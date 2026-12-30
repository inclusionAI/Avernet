"""Value types for the bot-message rate limiter SPI.

These are the only shapes that cross the semantic seam between BaaS's admission
logic and a rate-limit storage provider. They describe *what* the limiter
decides — a budget for one target bot and an allow/reject outcome — and say
nothing about *how* a provider stores or computes it: no Redis key, client,
command or credential appears here or in any implementation's public surface.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MessageRateLimitPolicy:
    """A token-bucket budget for one bot's message admissions.

    - ``rate``: sustained admissions per second once any burst is spent.
    - ``burst``: bucket capacity — the most requests admissible instantaneously
      from a full bucket.

    ``rate`` must be > 0 and ``burst`` must be >= 1: a budget that can admit
    nothing is a configuration error, never a runtime state.
    """

    rate: float
    burst: int

    def __post_init__(self) -> None:
        if not self.rate > 0:
            raise ValueError(
                f"MessageRateLimitPolicy.rate must be > 0, got {self.rate!r}"
            )
        if self.burst < 1:
            raise ValueError(
                f"MessageRateLimitPolicy.burst must be >= 1 request, got {self.burst!r}"
            )


@dataclass(frozen=True)
class MessageRateLimitDecision:
    """The outcome of a single admission attempt.

    A decision is only ever *allowed* or *confirmed rejected*. A storage failure
    or timeout is not a decision — it is a dependency failure raised as
    :class:`MessageRateLimiterUnavailableError`, so callers can tell "the budget
    is exhausted" apart from "the limiter could not answer" and fail open.

    - ``allowed``: whether this request consumed a token and may proceed.
    - ``retry_after_seconds``: for a rejection, the time until enough tokens
      have refilled for one admission; ``0.0`` for an allowed decision.
    - ``remaining_tokens``: tokens left in the bucket after this attempt, for
      observability. Fractional when the provider refills continuously.
    """

    allowed: bool
    retry_after_seconds: float
    remaining_tokens: float

    @classmethod
    def allow(cls, *, remaining_tokens: float) -> MessageRateLimitDecision:
        return cls(
            allowed=True,
            retry_after_seconds=0.0,
            remaining_tokens=remaining_tokens,
        )

    @classmethod
    def reject(
        cls,
        *,
        retry_after_seconds: float,
        remaining_tokens: float,
    ) -> MessageRateLimitDecision:
        return cls(
            allowed=False,
            retry_after_seconds=max(0.0, retry_after_seconds),
            remaining_tokens=remaining_tokens,
        )
