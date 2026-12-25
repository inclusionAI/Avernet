"""Unit tests for the bot_qpm_config policy provider."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from secbaas.community.plugins.message_rate_limit_policy import (
    BotQpmConfigMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limit_policy import (
    BotMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy


class _Repo:
    def __init__(self, record=None, error=None):
        self._record = record
        self._error = error

    def get_by_bot_id(self, bot_id: str):
        if self._error is not None:
            raise self._error
        return self._record


def _provider(record=None, *, error=None):
    return BotQpmConfigMessageRateLimitPolicyProvider(
        repository=_Repo(record, error),
    )


def test_provider_satisfies_the_spi_contract() -> None:
    assert isinstance(_provider(), BotMessageRateLimitPolicyProvider)


@pytest.mark.asyncio
async def test_ingress_qpm_maps_to_token_bucket_policy() -> None:
    provider = _provider(SimpleNamespace(ingress_qpm=600))

    policy = await provider.resolve(bot_id="bot-a")

    assert policy == MessageRateLimitPolicy(rate=10.0, burst=600)


@pytest.mark.asyncio
async def test_missing_ingress_qpm_is_unlimited() -> None:
    provider = _provider(SimpleNamespace(ingress_qpm=None))

    assert await provider.resolve(bot_id="bot-a") is None


@pytest.mark.asyncio
async def test_missing_row_is_unlimited() -> None:
    provider = _provider(None)

    assert await provider.resolve(bot_id="bot-a") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ingress_qpm", [0, -1])
async def test_non_positive_ingress_qpm_is_unlimited(ingress_qpm: int) -> None:
    provider = _provider(SimpleNamespace(ingress_qpm=ingress_qpm))

    assert await provider.resolve(bot_id="bot-a") is None


@pytest.mark.asyncio
async def test_repository_error_is_unlimited(caplog) -> None:
    provider = _provider(error=RuntimeError("db down"))

    assert await provider.resolve(bot_id="bot-a") is None
    assert "bot_qpm_config policy lookup failed for bot-a" in caplog.text


@pytest.mark.asyncio
async def test_close_is_idempotent() -> None:
    provider = _provider()

    assert await provider.close() is None
    assert await provider.close() is None
