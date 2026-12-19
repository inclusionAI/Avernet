"""TBaseProxy-backed bot-message rate limiter.

Calls TBase's native ``ratelimiter`` module command over a standard Redis RESP
connection through TBaseProxy:

    RATELIMITER <key> <burst> 1 PX <max(1, ceil(burst / rate * 1000))>

Why this mapping:
- ``total_quota = policy.burst`` (>= 1) enforces the instantaneous burst ceiling
  atomically on the shared TBase shard;
- ``window_ms = max(1, ceil(policy.burst / policy.rate * 1000))`` makes the
  sustained average admission rate equal ``policy.rate`` QPS;
- ``RATELIMITER`` returns ``[limited, expire_time_ms, rest_token]``, where
  ``limited == 0`` means allowed and ``limited == 1`` means rejected.

TBase's ``ratelimiter`` module is a fixed-window counter: ``Retry-After`` is
window-granular and up to ``~2 * burst`` requests can pass across a window
boundary. This is the same contract as the gateway's enterprise provider.

Availability & security invariants:
- The client is built on first use, so a TBase outage does not block startup and
  a secret-resolution failure surfaces as a dependency failure (fail open).
- After an authentication failure the cached client is evicted, so a rotated
  secret is picked up on the next request without a restart.
- Automatic command retries are disabled (``Retry(NoBackoff(), 0)``): a timed-out
  ``RATELIMITER`` write may already have consumed a token on the shard and is
  flagged ``ambiguous=True`` rather than retried.
- Keys are ``<key_prefix>:message:<namespace>:<percent-encoded bot_id>``; no
  credential ever appears in a key or a log line.
"""

from __future__ import annotations

import asyncio
import math
from enum import StrEnum
from typing import Any, cast
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from redis import asyncio as redis_asyncio
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import AuthenticationError, RedisError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from secbaas.community.logger import get_logger
from secbaas.community.spi.message_rate_limiter import (
    MessageRateLimitDecision,
    MessageRateLimiterUnavailableError,
    MessageRateLimitPolicy,
)
from secbaas.community.spi.secret import SecretStorePlugin

logger = get_logger("core-service")


class ProxyMode(StrEnum):
    """TBaseProxy authentication mode."""

    #: Dedicated cluster (prepub/gray/prod): ``AUTH <password>`` (no tenant).
    EXCLUSIVE = "exclusive"
    #: Multi-tenant proxy (dev): ``AUTH <tenant>:<password>``.
    SHARED = "shared"


class _TbaseSettings(BaseModel):
    """Validated connection settings for one limiter instance."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    namespace: str = Field(min_length=1)
    host: str = Field(min_length=1)
    port: int = Field(default=6379, ge=1, le=65535)
    mode: ProxyMode = ProxyMode.EXCLUSIVE
    tenant: str = ""
    username: str = ""
    secret_name: str = Field(min_length=1)
    socket_timeout: float = Field(default=0.25, gt=0)
    socket_connect_timeout: float = Field(default=0.25, gt=0)
    max_connections: int = Field(default=32, ge=1)
    key_prefix: str = Field(default="ratelimit", min_length=1)

    @field_validator("host")
    @classmethod
    def _host_is_safe(cls, host: str) -> str:
        if any(ch.isspace() or ch in {"/", "@", "\x00"} for ch in host):
            raise ValueError(f"invalid TBaseProxy host: {host!r}")
        return host

    @field_validator("secret_name")
    @classmethod
    def _secret_name_is_expanded(cls, secret_name: str) -> str:
        if secret_name.startswith("${"):
            raise ValueError(
                "TbaseMessageRateLimiter requires a configured secret_name "
                "(got an unexpanded placeholder)"
            )
        return secret_name

    @model_validator(mode="after")
    def _shared_mode_needs_tenant(self) -> _TbaseSettings:
        if self.mode is ProxyMode.SHARED:
            if not self.tenant or ":" in self.tenant or "\x00" in self.tenant:
                raise ValueError(
                    "TbaseMessageRateLimiter shared mode requires a non-empty "
                    "tenant without ':' or NUL"
                )
            if "\x00" in self.username:
                raise ValueError(
                    "TbaseMessageRateLimiter username must not contain NUL"
                )
        return self


class TbaseMessageRateLimiter:
    """Distributed per-bot message rate limiter over TBaseProxy."""

    def __init__(
        self,
        *,
        namespace: str,
        secret_resolver: SecretStorePlugin,
        secret_name: str,
        host: str,
        port: int = 6379,
        mode: str | ProxyMode = ProxyMode.EXCLUSIVE,
        tenant: str = "",
        username: str = "",
        socket_timeout: float = 0.25,
        socket_connect_timeout: float = 0.25,
        max_connections: int = 32,
        key_prefix: str = "ratelimit",
    ) -> None:
        cfg = _TbaseSettings(
            namespace=namespace,
            host=host,
            port=port,
            mode=(
                mode
                if isinstance(mode, ProxyMode)
                else ProxyMode(str(mode).strip().lower())
            ),
            tenant=tenant.strip(),
            username=username.strip(),
            secret_name=secret_name.strip(),
            socket_timeout=socket_timeout,
            socket_connect_timeout=socket_connect_timeout,
            max_connections=max_connections,
            key_prefix=key_prefix,
        )
        self._namespace = cfg.namespace
        self._secret_resolver = secret_resolver
        self._secret_name = cfg.secret_name
        self._mode = cfg.mode
        self._tenant = cfg.tenant
        self._username = cfg.username
        self._host = cfg.host
        self._port = cfg.port
        self._socket_timeout = float(cfg.socket_timeout)
        self._socket_connect_timeout = float(cfg.socket_connect_timeout)
        self._max_connections = cfg.max_connections
        self._key_prefix = cfg.key_prefix

        self._client_lock = asyncio.Lock()
        self._scrub_values: tuple[str, ...] = ()
        self._redis: redis_asyncio.Redis | None = None

        logger.info(
            "TbaseMessageRateLimiter configured endpoint=%s:%d mode=%s tenant=%s "
            "namespace=%s secret_name=%s timeout=%.3fs",
            self._host,
            self._port,
            self._mode.value,
            self._tenant if self._mode is ProxyMode.SHARED else "-",
            self._namespace,
            self._secret_name,
            self._socket_timeout,
        )

    def _key(self, bot_id: str) -> str:
        namespace = quote(self._namespace, safe="")
        encoded_bot_id = quote(bot_id, safe="")
        return f"{self._key_prefix}:message:{namespace}:{encoded_bot_id}"

    @staticmethod
    def _window_ms(policy: MessageRateLimitPolicy) -> int:
        return max(1, int(math.ceil((policy.burst / policy.rate) * 1000.0)))

    def _scrub(self, message: str) -> str:
        scrubbed = message
        for secret in self._scrub_values:
            if secret and secret in scrubbed:
                scrubbed = scrubbed.replace(secret, "<redacted>")
        return scrubbed

    def _build_credentials(self, raw_password: str) -> tuple[str | None, str]:
        if self._mode is ProxyMode.EXCLUSIVE:
            return None, raw_password
        if self._username:
            return f"{self._tenant}:{self._username}", raw_password
        return None, f"{self._tenant}:{raw_password}"

    def _build_client(self) -> redis_asyncio.Redis:
        try:
            raw_secret = self._secret_resolver.get_secret(self._secret_name)
        except Exception as exc:  # noqa: BLE001 - provider boundary
            raise MessageRateLimiterUnavailableError(
                "message rate limit TBase secret resolution failed "
                f"({type(exc).__name__})"
            ) from exc

        password = str(raw_secret)
        if not password:
            raise MessageRateLimiterUnavailableError(
                f"message rate limit TBase secret {self._secret_name!r} is empty"
            )

        redis_username, redis_password = self._build_credentials(password)
        # Longest secret first so composite `<tenant>:<password>` is scrubbed
        # cleanly before the bare password.
        self._scrub_values = (
            (redis_password, password) if redis_password != password else (password,)
        )
        return redis_asyncio.Redis(
            host=self._host,
            port=self._port,
            username=redis_username,
            password=redis_password,
            socket_timeout=self._socket_timeout,
            socket_connect_timeout=self._socket_connect_timeout,
            max_connections=self._max_connections,
            retry=Retry(NoBackoff(), 0),
            decode_responses=False,
        )

    async def _get_client(self) -> redis_asyncio.Redis:
        client = self._redis
        if client is not None:
            return client
        async with self._client_lock:
            if self._redis is None:
                self._redis = await asyncio.to_thread(self._build_client)
            return self._redis

    async def _evict_client(self, failed_client: redis_asyncio.Redis) -> None:
        async with self._client_lock:
            if self._redis is failed_client:
                self._redis = None
        try:
            await failed_client.aclose()
        except Exception:  # noqa: BLE001
            logger.debug("error closing evicted TBaseProxy client", exc_info=True)

    async def _execute(
        self,
        client: redis_asyncio.Redis,
        key: str,
        policy: MessageRateLimitPolicy,
    ) -> Any:
        try:
            return await client.execute_command(  # type: ignore[no-untyped-call]
                "RATELIMITER", key, policy.burst, 1, "PX", self._window_ms(policy)
            )
        except RedisTimeoutError as exc:
            raise MessageRateLimiterUnavailableError(
                f"message rate limit TBaseProxy timed out: {self._scrub(str(exc))}",
                ambiguous=True,
            ) from exc
        except AuthenticationError as exc:
            await self._evict_client(client)
            raise MessageRateLimiterUnavailableError(
                "message rate limit TBaseProxy authentication failed: "
                f"{self._scrub(str(exc))}"
            ) from exc
        except RedisConnectionError as exc:
            raise MessageRateLimiterUnavailableError(
                f"message rate limit TBaseProxy unreachable: {self._scrub(str(exc))}"
            ) from exc
        except RedisError as exc:
            raise MessageRateLimiterUnavailableError(
                f"message rate limit TBaseProxy error: {self._scrub(str(exc))}"
            ) from exc

    @staticmethod
    def _to_decision(result: Any) -> MessageRateLimitDecision:
        raw: Any = result
        if not isinstance(raw, (list, tuple)) or len(cast(Any, raw)) != 3:
            raise MessageRateLimiterUnavailableError(
                "message rate limit TBaseProxy returned an unusable response shape"
            )
        values: Any = cast(Any, raw)
        try:
            limited = int(values[0])
            expire_time_ms = int(values[1])
            rest_token = int(values[2])
        except (TypeError, ValueError) as exc:
            raise MessageRateLimiterUnavailableError(
                "message rate limit TBaseProxy returned non-integer fields"
            ) from exc

        if limited not in (0, 1) or rest_token < 0 or expire_time_ms < 0:
            raise MessageRateLimiterUnavailableError(
                "message rate limit TBaseProxy returned out-of-range fields: "
                f"limited={limited} expire_time_ms={expire_time_ms}"
            )

        remaining_tokens = float(rest_token)
        if limited == 0:
            return MessageRateLimitDecision.allow(remaining_tokens=remaining_tokens)
        return MessageRateLimitDecision.reject(
            retry_after_seconds=max(1, expire_time_ms) / 1000.0,
            remaining_tokens=remaining_tokens,
        )

    async def try_acquire(
        self,
        *,
        bot_id: str,
        policy: MessageRateLimitPolicy,
    ) -> MessageRateLimitDecision:
        client = await self._get_client()
        result = await self._execute(client, self._key(bot_id), policy)
        return self._to_decision(result)

    async def close(self) -> None:
        async with self._client_lock:
            client = self._redis
            self._redis = None
        if client is None:
            return
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 - shutdown must not raise
            logger.warning("error closing message rate limit TBaseProxy client")
