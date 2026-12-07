"""BCN error envelope contract after ADR-0020.

``bcn_exception_handler`` must emit a non-5xx status while keeping
``retryable`` meaningful, derived from the subclass attribute rather than from
the status class.
"""

import json
from unittest.mock import MagicMock

import pytest

from secbaas.community.adapters.web.routers.bcn_downlink.bcn_router import (
    bcn_exception_handler,
)
from secbaas.community.api.bcn import (
    BcnError,
    BcnIdempotencyConflictError,
    BcnInvalidRequestError,
    BcnUnsupportedMethodError,
)


@pytest.mark.asyncio
async def test_transient_bcn_error_is_400_and_retryable() -> None:
    exc = BcnError("upstream unavailable")

    response = await bcn_exception_handler(MagicMock(), exc)

    assert response.status_code == 400
    body = json.loads(response.body.decode())
    assert body["error"]["retryable"] is True


@pytest.mark.asyncio
async def test_unsupported_method_is_400_and_not_retryable() -> None:
    exc = BcnUnsupportedMethodError("PUT")

    response = await bcn_exception_handler(MagicMock(), exc)

    assert response.status_code == 400
    body = json.loads(response.body.decode())
    assert body["error"]["code"] == "unsupported_method"
    assert body["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [BcnInvalidRequestError("bad"), BcnIdempotencyConflictError("dup")],
)
async def test_client_bcn_errors_are_4xx_and_not_retryable(exc: BcnError) -> None:
    response = await bcn_exception_handler(MagicMock(), exc)

    assert 400 <= response.status_code < 500
    body = json.loads(response.body.decode())
    assert body["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_declared_status_is_propagated_to_the_callers_class() -> None:
    """A 4xx BCN status is passed through untouched."""

    class Unauthorized(BcnError):
        http_status = 401
        retryable = False

    response = await bcn_exception_handler(MagicMock(), Unauthorized("nope"))

    assert response.status_code == 401
