"""Unit tests for bot-message admission: config, policy provider, service, fail-open."""

from __future__ import annotations

import logging
import time

import pytest
from pydantic import ValidationError

from secbaas.community.api import ConfigError
from secbaas.community.core.service.message_rate_limit import (
    MessageRateLimitSettings,
    build_bot_message_rate_limit_service,
)
from secbaas.community.core.service.message_rate_limit._service import (
    BotMessageRateLimitService,
)
from secbaas.community.plugins.message_rate_limit_policy import (
    BotQpmConfigMessageRateLimitPolicyProvider,
)
from secbaas.community.plugins.message_rate_limit_policy.config_file._config_file import (
    ConfigFileMessageRateLimitPolicyProvider,
)
from secbaas.community.plugins.message_rate_limiter import NoopMessageRateLimiter
from secbaas.community.spi.message_rate_limit_policy import (
    BotMessageRateLimitPolicyProvider,
)
from secbaas.community.spi.message_rate_limiter import (
    BotMessageRateLimiter,
    MessageRateLimitDecision,
    MessageRateLimiterUnavailableError,
    MessageRateLimitPolicy,
)


class _TokenBucketLimiter:
    """In-memory fixed-window limiter mirroring TBase RATELIMITER semantics."""

    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, int]] = {}
        self.calls: list[tuple[str, MessageRateLimitPolicy]] = []

    async def try_acquire(
        self, *, bot_id: str, policy: MessageRateLimitPolicy
    ) -> MessageRateLimitDecision:
        self.calls.append((bot_id, policy))
        now = time.monotonic()
        window = policy.burst / policy.rate
        tokens, window_start = self._buckets.get(bot_id, (float(policy.burst), now))
        if now - window_start >= window:
            tokens, window_start = float(policy.burst), now
        if tokens >= 1:
            tokens -= 1
            self._buckets[bot_id] = (tokens, window_start)
            return MessageRateLimitDecision.allow(remaining_tokens=tokens)
        self._buckets[bot_id] = (tokens, window_start)
        retry_after = max(1.0, window - (now - window_start))
        return MessageRateLimitDecision.reject(
            retry_after_seconds=retry_after, remaining_tokens=tokens
        )

    async def close(self) -> None:
        """Test-local no-op stub; deliberately distinct from production."""
        return None


class _UnavailableLimiter:
    async def try_acquire(self, *, bot_id, policy):
        raise MessageRateLimiterUnavailableError("backend down", ambiguous=True)

    async def close(self) -> None:
        """Test-local no-op stub; deliberately distinct from production."""
        return None


def test_in_memory_limiter_satisfies_the_spi_contract() -> None:
    assert isinstance(_TokenBucketLimiter(), BotMessageRateLimiter)


def test_config_file_provider_satisfies_the_spi_contract() -> None:
    assert isinstance(_policy_provider(), BotMessageRateLimitPolicyProvider)


def _policy_provider(
    default_burst: int = 3, **overrides: int
) -> ConfigFileMessageRateLimitPolicyProvider:
    return ConfigFileMessageRateLimitPolicyProvider(
        section={
            "enabled": True,
            "default": {"rate": 1.0, "burst": default_burst},
            "overrides": {
                bot_id: {"rate": 1.0, "burst": burst}
                for bot_id, burst in overrides.items()
            },
        }
    )


# ── configuration ───────────────────────────────────────────────────────────


def test_settings_allows_enabled_without_default_budget() -> None:
    settings = MessageRateLimitSettings.model_validate({"enabled": True})
    assert settings.enabled is True
    assert settings.default is None


def test_config_file_provider_requires_default_when_enabled() -> None:
    with pytest.raises(ConfigError, match="invalid"):
        ConfigFileMessageRateLimitPolicyProvider(section={"enabled": True})


def test_builder_requires_default_for_config_file_provider() -> None:
    with pytest.raises(ConfigError, match="default"):
        build_bot_message_rate_limit_service(
            section={"enabled": True},
            limiter=_TokenBucketLimiter(),
            limiter_provider_name="tbase",
            policy_provider_name="config_file",
            policy_provider=_policy_provider(),
        )


def test_builder_allows_bot_qpm_config_without_default() -> None:
    class _Repo:
        def get_by_bot_id(self, bot_id: str):
            """Test-local stub; deliberately distinct from production."""
            return None

    service = build_bot_message_rate_limit_service(
        section={"enabled": True},
        limiter=_TokenBucketLimiter(),
        limiter_provider_name="tbase",
        policy_provider_name="bot_qpm_config",
        policy_provider=BotQpmConfigMessageRateLimitPolicyProvider(repository=_Repo()),
    )
    assert service.enabled is True


@pytest.mark.parametrize("override_key", ["", " bot:1", "bot:1 ", "bot\x001"])
def test_override_keys_must_match_normalized_bot_id(override_key: str) -> None:
    with pytest.raises(ValidationError, match="overrides key"):
        MessageRateLimitSettings.model_validate(
            {
                "enabled": True,
                "default": {"rate": 1.0, "burst": 1},
                "overrides": {override_key: {"rate": 1.0, "burst": 1}},
            }
        )


def test_override_keys_must_be_strings() -> None:
    with pytest.raises(ValidationError, match="bot_id strings"):
        MessageRateLimitSettings.model_validate(
            {"enabled": True, "overrides": {123: {"rate": 1.0, "burst": 1}}}
        )


@pytest.mark.parametrize("budget", [{"rate": 0, "burst": 1}, {"rate": 1, "burst": 0}])
def test_policy_rejects_unusable_budget(budget: dict) -> None:
    with pytest.raises(ValidationError):
        MessageRateLimitSettings.model_validate({"enabled": True, "default": budget})


def test_builder_disabled_keeps_service_off() -> None:
    service = build_bot_message_rate_limit_service(
        section={"enabled": False},
        limiter=NoopMessageRateLimiter(),
        limiter_provider_name="noop",
        policy_provider_name="config_file",
        policy_provider=_policy_provider(),
    )
    assert service.enabled is False


def test_builder_refuses_enabled_with_noop_provider() -> None:
    with pytest.raises(ConfigError, match="noop"):
        build_bot_message_rate_limit_service(
            section={"enabled": True, "default": {"rate": 1.0, "burst": 1}},
            limiter=NoopMessageRateLimiter(),
            limiter_provider_name="noop",
            policy_provider_name="config_file",
            policy_provider=_policy_provider(),
        )


def test_builder_parses_default_and_overrides() -> None:
    service = build_bot_message_rate_limit_service(
        section={
            "enabled": True,
            "default": {"rate": 10.0, "burst": 10},
            "overrides": {"bot-x:1": {"rate": 1.0, "burst": 1}},
        },
        limiter=_TokenBucketLimiter(),
        limiter_provider_name="tbase",
        policy_provider_name="config_file",
        policy_provider=ConfigFileMessageRateLimitPolicyProvider(
            section={
                "enabled": True,
                "default": {"rate": 10.0, "burst": 10},
                "overrides": {"bot-x:1": {"rate": 1.0, "burst": 1}},
            }
        ),
    )
    assert service.enabled is True


# ── admission behaviour (AC-1 / AC-2 / AC-6) ────────────────────────────────


@pytest.mark.asyncio
async def test_burst_three_allows_three_then_rejects() -> None:
    limiter = _TokenBucketLimiter()
    service = BotMessageRateLimitService(
        limiter=limiter, policy_provider=_policy_provider(3)
    )

    outcomes = [await service.admit(bot_id="bot-a:1") for _ in range(5)]

    assert [o.allowed for o in outcomes] == [True, True, True, False, False]
    assert outcomes[3].should_reject is True
    assert outcomes[3].retry_after_seconds >= 1.0


@pytest.mark.asyncio
async def test_each_bot_has_an_independent_bucket() -> None:
    service = BotMessageRateLimitService(
        limiter=_TokenBucketLimiter(),
        policy_provider=_policy_provider(default_burst=3, **{"bot-a:1": 1}),
    )

    assert (await service.admit(bot_id="bot-a:1")).allowed is True
    assert (await service.admit(bot_id="bot-a:1")).allowed is False
    # A different bot is untouched by bot A's exhausted bucket.
    for _ in range(3):
        assert (await service.admit(bot_id="bot-b:1")).allowed is True


@pytest.mark.asyncio
async def test_override_budget_wins_over_default() -> None:
    limiter = _TokenBucketLimiter()
    service = BotMessageRateLimitService(
        limiter=limiter,
        policy_provider=_policy_provider(default_burst=10, **{"bot-x:1": 1}),
    )

    assert (await service.admit(bot_id="bot-x:1")).allowed is True
    assert (await service.admit(bot_id="bot-x:1")).allowed is False
    # Bot Y still gets the default burst of 10.
    for _ in range(10):
        assert (await service.admit(bot_id="bot-y:1")).allowed is True


# ── fail-open / observability (AC-4 / AC-7) ─────────────────────────────────


@pytest.mark.asyncio
async def test_dependency_failure_fails_open_and_is_logged(caplog) -> None:
    service = BotMessageRateLimitService(
        limiter=_UnavailableLimiter(), policy_provider=_policy_provider(3)
    )
    with caplog.at_level(logging.WARNING, logger="core-service"):
        outcome = await service.admit(bot_id="bot-a:1")

    assert outcome.allowed is True
    assert outcome.should_reject is False
    assert "dependency failure" in caplog.text
    assert "ambiguous=True" in caplog.text


@pytest.mark.asyncio
async def test_allow_and_reject_emit_structured_log_lines(caplog) -> None:
    service = BotMessageRateLimitService(
        limiter=_TokenBucketLimiter(), policy_provider=_policy_provider(1)
    )
    with caplog.at_level(logging.INFO, logger="core-service"):
        await service.admit(bot_id="bot-a:1")
        await service.admit(bot_id="bot-a:1")

    assert "rate_limit decision=allow bot_id=bot-a:1" in caplog.text
    assert "rate_limit decision=reject bot_id=bot-a:1" in caplog.text


@pytest.mark.asyncio
async def test_unconfigured_bot_policy_allows_without_calling_limiter() -> None:
    limiter = _TokenBucketLimiter()
    service = BotMessageRateLimitService(
        limiter=limiter,
        policy_provider=BotQpmConfigMessageRateLimitPolicyProvider(
            repository=type("_Repo", (), {"get_by_bot_id": lambda self, bot_id: None})()
        ),
    )

    outcome = await service.admit(bot_id="bot-a:1")

    assert outcome.allowed is True
    assert limiter.calls == []


@pytest.mark.asyncio
async def test_disabled_service_never_calls_backend() -> None:
    limiter = _TokenBucketLimiter()
    service = BotMessageRateLimitService(limiter=limiter, policy_provider=None)

    assert (await service.admit(bot_id="bot-a:1")).allowed is True
    assert limiter.calls == []


@pytest.mark.asyncio
async def test_disabled_service_never_resolves_a_policy() -> None:
    limiter = _TokenBucketLimiter()
    provider = _policy_provider()
    service = build_bot_message_rate_limit_service(
        section={"enabled": False},
        limiter=limiter,
        limiter_provider_name="tbase",
        policy_provider_name="config_file",
        policy_provider=provider,
    )

    assert service.enabled is False
    assert (await service.admit(bot_id="bot-a:1")).allowed is True
    assert limiter.calls == []


@pytest.mark.asyncio
async def test_empty_bot_id_is_forwarded_without_a_shared_bucket() -> None:
    limiter = _TokenBucketLimiter()
    service = BotMessageRateLimitService(
        limiter=limiter, policy_provider=_policy_provider(1)
    )

    assert (await service.admit(bot_id="   ")).allowed is True
    assert limiter.calls == []


def test_builder_rejects_malformed_section() -> None:
    with pytest.raises(ConfigError, match="invalid"):
        build_bot_message_rate_limit_service(
            section={"enabled": "not-a-bool"},
            limiter=NoopMessageRateLimiter(),
            limiter_provider_name="tbase",
            policy_provider_name="config_file",
            policy_provider=_policy_provider(),
        )


def test_builder_rejects_non_mapping_overrides() -> None:
    with pytest.raises(ValidationError, match="mapping"):
        MessageRateLimitSettings.model_validate(
            {"enabled": True, "default": {"rate": 1.0, "burst": 1}, "overrides": []}
        )


def test_pre_validator_ignores_non_mapping_input() -> None:
    # Pydantic rejects the shape later with its own message; the pre-validator
    # must not crash on it.
    with pytest.raises(ValidationError):
        MessageRateLimitSettings.model_validate(["not", "a", "mapping"])


@pytest.mark.parametrize(("rate", "burst"), [(0.0, 1), (1.0, 0)])
def test_policy_value_type_rejects_unusable_budget(rate, burst) -> None:
    with pytest.raises(ValueError):
        MessageRateLimitPolicy(rate=rate, burst=burst)
