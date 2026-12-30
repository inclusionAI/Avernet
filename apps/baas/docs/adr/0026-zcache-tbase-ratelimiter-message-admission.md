# ADR-0026: ZCache TBase RATELIMITER provider for message admission

## Status
accepted

## Date
2026-12-31

## Applies to
community

## Context
ADR-0024 established the OpenAPI message-admission seam, policy providers,
admission ordering, 429 envelope and fail-open rules. ADR-0025 recorded an
enterprise ZCache Lua token-bucket provider. The merged enterprise overlay now
uses ZCache/TBase's native fixed-window `RATELIMITER` command over the shared
ZCache/CacheMesh connection instead of executing a client-supplied Lua script
for each request. This ADR supersedes the provider, storage-primitive and
rejection-timing decisions of ADR-0025; the public seam and all other
decisions of ADR-0024 remain in force.

## Decision
- **Provider and registration.** OCB's enterprise overlay registers the extra
  `message_rate_limiter_plugin` selector `zcache` in
  `enterprise/bootstrap/_register.py`. The factory builds
  `ZcacheRateLimiter` from the admission `namespace` and the overlay-owned
  `message_rate_limit_zcache` settings (`cache_name`, default
  `bcnTBaseCache`; `key_prefix`, default `ratelimit`). Community still ships
  only `noop`; `zcache` and `tbase` remain accepted selector values in the
  community config schema, but only the enterprise overlay provides `zcache`.
- **Fixed-window command.** Each admission executes
  `RATELIMITER <key> <burst> 1 PX <window_ms>` through the cached ZCache/TBase
  handle, where `window_ms = max(1, ceil(burst / rate * 1000))`. The command
  admits at most `burst` requests per window and yields a sustained rate of
  `rate` per second. The key is
  `<key_prefix>:message:v2:<url-quoted namespace>:<url-quoted bot_id>`; the
  `v2` segment keeps the native command disjoint from legacy Lua token-bucket
  keys during a rolling deployment, and keys are shared by all replicas.
- **Reply decoding.** The reply is `[limited, expire_time_ms, rest_token]`.
  `limited == 0` allows the request with `remaining_tokens = rest_token`.
  `limited == 1` rejects it with
  `retry_after_seconds = max(1, expire_time_ms) / 1000` and
  `remaining_tokens = 0` (`rest_token` is ignored on rejection). A malformed
  shape, non-integer field or out-of-range value raises
  `MessageRateLimiterUnavailableError` with `ambiguous=False` rather than being
  read as an allow or reject. The public service maps a rejection to
  `Retry-After: max(1, ceil(retry_after_seconds))`.
- **Failure handling.** An exception while obtaining the ZCache handle or
  executing the command raises
  `MessageRateLimiterUnavailableError(..., ambiguous=True)` because the
  command may already have consumed budget. The error detail is the exception
  type name, or for a Redis `ResponseError` only,
  `ResponseError: <normalized message[:200]>`; connection and authentication
  details are not exposed. Core admission logs
  `message rate limit dependency failure (ambiguous=...)` and fails open.
- **Configuration boundary.** Public base configuration keeps the limiter at
  `noop`, policy at `config_file` and admission disabled; the enterprise
  overlay selects `zcache` with `bot_qpm_config` and enables admittance with
  namespaces `pre` and `prod` on prepub and prod. The overlay owns those
  configuration files; this repo owns only the schema and admission
  behavior.

## Consequences
**Positive:** admission uses the platform-supported native rate-limiter
primitive without shipping or evaluating a Lua script per request; the
command, window formula and reply decoding live in one pure mapping; `v2` keys
avoid collisions with surviving legacy keys during rollout; fail-open behavior
and the 429 surface stay unchanged; only the exception type, or bounded
`ResponseError` text, is exposed in failure logs.

**Negative:** a fixed window can admit up to about `2 * burst` requests across
a window boundary, and `Retry-After` is window-granular rather than a token
deficit; every admission costs one remote command round trip; windows live in
the shared configured ZCache/TBase instance and inherit its availability and
eviction behavior.

**Risks:** command or cache-handle failures fail open by design, so alert on
the `message rate limit dependency failure` log line rather than on 429
rates. Providers rely on TBase `RATELIMITER` semantics and the `PX` window
option at the deployed ZCache version; a missing or changed reply shape is
treated as a dependency failure, not a rejection. Budgets remain static
configuration.

## Evidence
- community: `src/secbaas/community/spi/message_rate_limiter/`
- community: `src/secbaas/community/core/service/message_rate_limit/_service.py`
- community: `src/secbaas/community/adapters/web/routers/open_api/dependencies.py`
- community: `src/secbaas/community/adapters/web/rate_limit.py`
- community: `src/secbaas/community/bootstrap/_configs.py`
- enterprise: `src/secbaas/enterprise/plugins/message_rate_limiter/zcache/_plugin.py`
- enterprise: `src/secbaas/enterprise/plugins/message_rate_limiter/zcache/_protocol.py`
- enterprise: `src/secbaas/enterprise/bootstrap/_register.py`
- enterprise: `src/secbaas/enterprise/bootstrap/_configs.py`
- enterprise: `configs/application.yaml`, `configs/application-prepub.yaml`,
  `configs/application-prod.yaml`, `singlebox-configs/application.yaml`
- community tests: `tests/unit/core/service/message_rate_limit/`,
  `tests/unit/plugins/message_rate_limit_policy/`,
  `tests/unit/adapters/web/open_api/test_message_rate_limit_wiring.py`
- enterprise tests: `tests/unit/plugins/message_rate_limiter/test_zcache.py`,
  `tests/unit/plugins/message_rate_limiter/test_protocol.py`,
  `tests/unit/bootstrap/test_message_rate_limiter_assembly.py`,
  `tests/unit/bootstrap/test_register.py`,
  `tests/architecture/test_enterprise_registration.py`
