"""Errors raised by bot-message rate limiter providers."""

from __future__ import annotations


class MessageRateLimiterError(Exception):
    """Base class for bot-message rate limiter failures."""


class MessageRateLimiterUnavailableError(MessageRateLimiterError):
    """The limiter backend could not decide whether a token was available.

    This is a dependency failure, not a rejection: admission callers fail open
    (forward the request) and record it separately from quota exhaustion.

    ``ambiguous`` marks a timeout where the backend may already have consumed a
    token; the provider must not auto-retry such a command.
    """

    def __init__(self, message: str, *, ambiguous: bool = False) -> None:
        super().__init__(message)
        self.ambiguous = ambiguous
