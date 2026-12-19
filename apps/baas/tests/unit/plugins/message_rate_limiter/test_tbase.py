"""Unit tests for the TBaseProxy-backed bot-message rate limiter."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from redis.exceptions import AuthenticationError, RedisError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from secbaas.community.plugins.message_rate_limiter import (
    ProxyMode,
    TbaseMessageRateLimiter,
)
from secbaas.community.spi.message_rate_limiter import (
    MessageRateLimiterUnavailableError,
    MessageRateLimitPolicy,
)

_POLICY = MessageRateLimitPolicy(rate=2.0, burst=4)


class _SecretResolver:
    def __init__(self, value: str = "pw") -> None:
        self.value = value
        self.calls = 0

    def get_secret(self, secret_name: str) -> str:
        self.calls += 1
        return self.value


class _FakeClient:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.commands: list[tuple] = []
        self.closed = False

    async def execute_command(self, *args):
        self.commands.append(args)
        if self.error is not None:
            raise self.error
        return self.result

    async def aclose(self) -> None:
        self.closed = True


def _make_limiter(**overrides) -> TbaseMessageRateLimiter:
    kwargs = {
        "namespace": "prod",
        "secret_resolver": _SecretResolver(),
        "secret_name": "tbase-secret",
        "host": "proxy.internal",
        "port": 6379,
        "mode": "exclusive",
    }
    kwargs.update(overrides)
    return TbaseMessageRateLimiter(**kwargs)


def _attach_client(limiter: TbaseMessageRateLimiter, client: _FakeClient) -> None:
    limiter._build_client = lambda: client  # type: ignore[method-assign]


# ── static configuration validation ─────────────────────────────────────────


@pytest.mark.parametrize(
    "overrides",
    [
        {"namespace": ""},
        {"key_prefix": ""},
        {"host": ""},
        {"host": "bad host"},
        {"host": "user@host"},
        {"port": 0},
        {"port": 65536},
        {"mode": "unknown"},
        {"mode": "shared", "tenant": ""},
        {"secret_name": " "},
        {"socket_timeout": 0},
    ],
)
def test_constructor_rejects_invalid_configuration(overrides) -> None:
    with pytest.raises(ValueError):
        _make_limiter(**overrides)


def test_client_is_built_lazily_so_startup_never_contacts_tbase() -> None:
    limiter = _make_limiter()
    assert limiter._redis is None


# ── protocol mapping ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_allow_maps_ratelimiter_response() -> None:
    limiter = _make_limiter()
    client = _FakeClient(result=[0, 1800, 2])
    _attach_client(limiter, client)

    decision = await limiter.try_acquire(bot_id="bot-1:entity-1", policy=_POLICY)

    assert decision.allowed is True
    assert decision.remaining_tokens == 2.0
    # burst=4, rate=2 -> window = 2s
    assert client.commands == [
        ("RATELIMITER", "ratelimit:message:prod:bot-1%3Aentity-1", 4, 1, "PX", 2000)
    ]


@pytest.mark.asyncio
async def test_reject_carries_window_retry_after() -> None:
    limiter = _make_limiter()
    _attach_client(limiter, _FakeClient(result=[1, 1500, 0]))

    decision = await limiter.try_acquire(bot_id="bot-1:entity-1", policy=_POLICY)

    assert decision.allowed is False
    assert decision.retry_after_seconds == 1.5
    assert decision.remaining_tokens == 0.0


@pytest.mark.asyncio
async def test_bot_ids_are_percent_encoded_so_they_cannot_collide() -> None:
    limiter = _make_limiter()
    client = _FakeClient(result=[0, 1000, 1])
    _attach_client(limiter, client)

    await limiter.try_acquire(bot_id="a:b", policy=_POLICY)
    await limiter.try_acquire(bot_id="a%3Ab", policy=_POLICY)

    first = client.commands[0][1]
    second = client.commands[1][1]
    assert first != second
    assert first.endswith("a%3Ab")
    assert second.endswith("a%253Ab")


# ── dependency failures: always unavailable, never a rejection ──────────────


@pytest.mark.asyncio
async def test_timeout_is_ambiguous_and_never_retried() -> None:
    limiter = _make_limiter()
    client = _FakeClient(error=RedisTimeoutError("timed out"))
    client.execute_command = AsyncMock(side_effect=RedisTimeoutError("timed out"))
    _attach_client(limiter, client)

    with pytest.raises(MessageRateLimiterUnavailableError) as exc:
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)

    assert exc.value.ambiguous is True
    assert client.execute_command.await_count == 1


@pytest.mark.asyncio
async def test_auth_failure_evicts_cached_client() -> None:
    limiter = _make_limiter()
    client = _FakeClient(error=AuthenticationError("bad password"))
    _attach_client(limiter, client)
    limiter._redis = client

    with pytest.raises(MessageRateLimiterUnavailableError):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)

    assert limiter._redis is None
    assert client.closed is True


@pytest.mark.asyncio
async def test_connection_failure_is_unavailable() -> None:
    limiter = _make_limiter()
    _attach_client(limiter, _FakeClient(error=RedisConnectionError("down")))

    with pytest.raises(MessageRateLimiterUnavailableError, match="unreachable"):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)


@pytest.mark.asyncio
async def test_backend_error_never_leaks_the_secret() -> None:
    limiter = _make_limiter(secret_resolver=_SecretResolver("s3cr3t-pw"))
    # The injected fake client bypasses _build_client, so seed the same scrub
    # set the real build path would have produced.
    limiter._scrub_values = ("s3cr3t-pw",)
    _attach_client(limiter, _FakeClient(error=RedisError("boom s3cr3t-pw")))

    with pytest.raises(MessageRateLimiterUnavailableError) as exc:
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)

    assert "s3cr3t-pw" not in str(exc.value)
    assert "<redacted>" in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [None, [], [0, 1], [2, 1, 1], [0, 1, "x"], [0, -5, 1]],
)
async def test_unusable_response_is_unavailable(result) -> None:
    limiter = _make_limiter()
    _attach_client(limiter, _FakeClient(result=result))

    with pytest.raises(MessageRateLimiterUnavailableError):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)


@pytest.mark.asyncio
async def test_secret_resolution_failure_is_unavailable() -> None:
    class _BrokenSecret:
        def get_secret(self, secret_name: str) -> str:
            raise RuntimeError("mist unavailable")

    limiter = _make_limiter(secret_resolver=_BrokenSecret())

    with pytest.raises(MessageRateLimiterUnavailableError, match="secret resolution"):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)


@pytest.mark.asyncio
async def test_shared_mode_uses_tenant_prefixed_password() -> None:
    limiter = _make_limiter(mode=ProxyMode.SHARED, tenant="t1")
    built = {}

    def _fake_build():
        built["user"] = limiter._build_credentials("pw")
        return _FakeClient(result=[0, 1000, 1])

    limiter._build_client = _fake_build  # type: ignore[method-assign]
    await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)

    assert built["user"] == (None, "t1:pw")


def test_build_client_resolves_secret_and_scrubs_it(monkeypatch) -> None:
    captured = {}

    class _CapturingRedis:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(
        "secbaas.community.plugins.message_rate_limiter.tbase._plugin."
        "redis_asyncio.Redis",
        _CapturingRedis,
    )
    limiter = _make_limiter(secret_resolver=_SecretResolver("s3cr3t-pw"))

    client = limiter._build_client()

    assert isinstance(client, _CapturingRedis)
    assert captured["password"] == "s3cr3t-pw"
    assert captured["host"] == "proxy.internal"
    assert limiter._scrub_values == ("s3cr3t-pw",)


def test_secret_name_placeholder_is_rejected() -> None:
    with pytest.raises(ValueError, match="placeholder"):
        _make_limiter(secret_name="${TBASE_SECRET}")


def test_shared_mode_username_with_nul_is_rejected() -> None:
    with pytest.raises(ValueError, match="username"):
        _make_limiter(mode="shared", tenant="t1", username="user\x00")


@pytest.mark.asyncio
async def test_empty_secret_is_unavailable() -> None:
    limiter = _make_limiter(secret_resolver=_SecretResolver(""))

    with pytest.raises(MessageRateLimiterUnavailableError, match="empty"):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)


@pytest.mark.asyncio
async def test_shared_mode_named_user_is_used() -> None:
    limiter = _make_limiter(mode="shared", tenant="t1", username="svc")
    assert limiter._build_credentials("pw") == ("t1:svc", "pw")


@pytest.mark.asyncio
async def test_close_is_idempotent_and_swallows_driver_errors() -> None:
    limiter = _make_limiter()
    client = _FakeClient()
    client.aclose = AsyncMock(side_effect=RuntimeError("socket gone"))
    _attach_client(limiter, client)
    limiter._redis = client

    await limiter.close()
    await limiter.close()

    assert limiter._redis is None


@pytest.mark.asyncio
async def test_auth_eviction_swallows_close_errors() -> None:
    limiter = _make_limiter()
    client = _FakeClient(error=AuthenticationError("bad password"))
    client.aclose = AsyncMock(side_effect=RuntimeError("socket gone"))
    _attach_client(limiter, client)
    limiter._redis = client

    with pytest.raises(MessageRateLimiterUnavailableError):
        await limiter.try_acquire(bot_id="bot-1", policy=_POLICY)

    assert limiter._redis is None
