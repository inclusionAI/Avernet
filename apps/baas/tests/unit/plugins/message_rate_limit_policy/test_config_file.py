"""Unit tests for the config-file bot-message rate limit policy provider."""

from __future__ import annotations

import pytest

from secbaas.community.api import ConfigError
from secbaas.community.plugins.message_rate_limit_policy import (
    ConfigFileMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limit_policy import (
    BotMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limiter import MessageRateLimitPolicy


def test_config_file_provider_satisfies_the_spi_contract() -> None:
    provider = ConfigFileMessageRateLimitPolicyProvider(section={"enabled": False})
    assert isinstance(provider, BotMessageRateLimitPolicyProvider)


@pytest.mark.asyncio
async def test_resolves_default_budget_for_unlisted_bot() -> None:
    provider = ConfigFileMessageRateLimitPolicyProvider(
        section={
            "enabled": True,
            "default": {"rate": 10.0, "burst": 5},
        }
    )

    assert await provider.resolve(bot_id="bot-a:1") == MessageRateLimitPolicy(
        rate=10.0, burst=5
    )


@pytest.mark.asyncio
async def test_exact_override_wins_over_default() -> None:
    provider = ConfigFileMessageRateLimitPolicyProvider(
        section={
            "enabled": True,
            "default": {"rate": 10.0, "burst": 10},
            "overrides": {"bot-x:1": {"rate": 1.0, "burst": 1}},
        }
    )

    assert await provider.resolve(bot_id="bot-x:1") == MessageRateLimitPolicy(
        rate=1.0, burst=1
    )
    assert await provider.resolve(bot_id="bot-y:1") == MessageRateLimitPolicy(
        rate=10.0, burst=10
    )


def test_enabled_requires_default_budget() -> None:
    with pytest.raises(ConfigError, match="invalid"):
        ConfigFileMessageRateLimitPolicyProvider(section={"enabled": True})


def test_invalid_budget_is_rejected_at_construction() -> None:
    with pytest.raises(ConfigError, match="invalid"):
        ConfigFileMessageRateLimitPolicyProvider(
            section={"enabled": True, "default": {"rate": 0, "burst": 1}}
        )


def test_disabled_section_without_default_is_valid() -> None:
    provider = ConfigFileMessageRateLimitPolicyProvider(section={"enabled": False})
    assert isinstance(provider, BotMessageRateLimitPolicyProvider)


@pytest.mark.asyncio
async def test_close_is_idempotent() -> None:
    provider = ConfigFileMessageRateLimitPolicyProvider(
        section={"enabled": True, "default": {"rate": 1.0, "burst": 1}}
    )

    await provider.close()
    await provider.close()
