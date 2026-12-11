"""Shared HTTP 429 response builder for OpenAPI & Gateway routers."""

from __future__ import annotations

from fastapi import HTTPException, status

from secbaas.community.api.bot_runtime import BotRateLimitError, TooManyRequestsError


def build_rate_limit_http_exception(
    exc: BotRateLimitError | TooManyRequestsError,
) -> HTTPException:
    if isinstance(exc, BotRateLimitError):
        headers = (
            {"Retry-After": str(exc.retry_after_seconds)}
            if exc.retry_after_seconds is not None
            else None
        )
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": 42901, "error_code": exc.error_code, "message": str(exc)},
            headers=headers,
        )
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={"code": 42901, "message": str(exc)},
    )
