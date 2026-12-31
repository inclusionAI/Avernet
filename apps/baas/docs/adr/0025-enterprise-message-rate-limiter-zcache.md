# ADR-0025: ZCache token-bucket provider for message admission

## Status
superseded by [ADR-0026](0026-zcache-tbase-ratelimiter-message-admission.md)

## Date
2026-12-29

## Applies to
community

## Context
ADR-0024 established the OpenAPI message-admission seam, policy providers and
fail-open rules, and named a TBase `RATELIMITER` fixed-window backend as the
production enterprise provider. The merged enterprise overlay instead registers
a ZCache Lua token-bucket provider. A fixed-window counter admits up to about
`2 * burst` across a window boundary and reports no remaining-token signal,
while the ZCache script refills continuously against server-side time and
returns the deficit's refill time on rejection. This ADR records that provider
decision without changing the public seam, admission ordering, 429 envelope,
policy providers or fail-open contract of ADR-0024.

## Decision
Supersede the provider and storage-primitive decisions of ADR-0024; all other
decisions of ADR-0024 remain in force.

- **Provider and registration.** OCB's enterprise overlay registers the extra
  `message_rate_limiter_plugin` selector `zcache` through
  `register_plugin_option("message_rate_limiter_plugin", "zcache", ...)` in
  `enterprise/bootstrap/_register.py`. The factory reads the admission
  `namespace` from `message_rate_limit` and the overlay-owned settings from
  the `message_rate_limit_zcache` section (`cache_name`, default
  `bcnTBaseCache`; `key_prefix`, default `ratelimit`). Community still ships
  only `noop`; `zcache` and `tbase` remain accepted selector values in the
  community config schema, but only the enterprise overlay provides `zcache`.
- **Atomic token bucket.** `ZcacheTokenBucketRateLimiter` runs one Lua script
  through ZCache `eval` for every request. The script reads ZCache `TIME` as
  the clock, stores `tokens` and `ts` in a hash, starts an absent bucket full
  at `burst`, refills `elapsed_seconds * rate` capped at `burst`, consumes one
  token when available and persists the result with `PEXPIRE` set to
  `max(1000, ceil(burst / rate * 1000) + 1000)` milliseconds. The key is
  `<key_prefix>:message:<url-quoted namespace>:<url-quoted bot_id>` so buckets
  are shared by all replicas and isolated per namespace and canonical bot id.
- **Rejection timing.** A rejection returns the deficit's refill time
  `ceil((1 - tokens) / rate * 1000)` milliseconds as `retry_after_ms`; the
  public service maps it to `Retry-After` seconds with
  `max(1, ceil(retry_after_seconds))`. Allowed decisions are unchanged.
- **Configuration.** Base `application.yaml` and singlebox keep
  `plugins.message_rate_limiter: "noop"`,
  `plugins.message_rate_limit_policy: "config_file"` and
  `message_rate_limit.enabled: false`. Prepub and prod select `zcache` with
  `bot_qpm_config`, set `enabled: true`, and use namespaces `pre` and `prod`
  respectively; `baas_bot_qpm_config.ingress_qpm` supplies the budget through
  the existing policy provider.
- **Failure handling.** An exception from ZCache `eval` (whose outcome may be
  ambiguous because the token could already be consumed) raises
  `MessageRateLimiterUnavailableError(ambiguous=True)`; an unusable reply
  shape, non-integer field or out-of-range value also raises
  `MessageRateLimiterUnavailableError` rather than being read as a rejection.
  Core admission catches the error, logs
  `message rate limit dependency failure (ambiguous=...)` and fails open.
  ZCache connection creation is lazy and shared per provider instance.

## Consequences
**Positive:** admission is a single atomic Lua evaluation with continuous
refill and server-side time; `Retry-After` reflects the token deficit instead
of a window boundary; per-bot budgets are isolated by namespace and bot id;
prepub and prod enable the provider by configuration without changing core
admission logic.

**Negative:** every admitted request costs one ZCache `eval` round trip; the
HTTP `Retry-After` conversion rounds up to whole seconds; bucket keys live in
the shared `bcnTBaseCache` ZCache instance and inherit its availability and
eviction behavior.

**Risks:** a ZCache failure during `eval` or reply parsing fails open by
design, so alert on the `message rate limit dependency failure` log line
rather than on 429 rates. The `tbase` selector is accepted by the public
schema without an enterprise provider; selecting it is a composition error
until a provider is registered. Budgets remain static configuration.

## Evidence
- community: `src/secbaas/community/spi/message_rate_limiter/`
- community: `src/secbaas/community/spi/message_rate_limit_policy/`
- community: `src/secbaas/community/core/service/message_rate_limit/`
- community: `src/secbaas/community/adapters/web/routers/open_api/dependencies.py`
- community: `src/secbaas/community/adapters/web/routers/open_api/message_router.py`
- community: `src/secbaas/community/adapters/web/rate_limit.py`
- community: `src/secbaas/community/bootstrap/_configs.py`
- enterprise: `src/secbaas/enterprise/plugins/message_rate_limiter/zcache/_plugin.py`
- enterprise: `src/secbaas/enterprise/bootstrap/_register.py`
- enterprise: `src/secbaas/enterprise/bootstrap/_configs.py`
- enterprise: `configs/application.yaml`, `configs/application-prepub.yaml`,
  `configs/application-prod.yaml`, `singlebox-configs/application.yaml`
- community tests: `tests/unit/core/service/message_rate_limit/`,
  `tests/unit/plugins/message_rate_limit_policy/test_config_file.py`,
  `tests/unit/plugins/message_rate_limit_policy/test_bot_qpm_config.py`,
  `tests/unit/adapters/web/open_api/test_message_rate_limit_wiring.py`
- enterprise tests: `tests/unit/plugins/message_rate_limiter/test_zcache.py`,
  `tests/unit/bootstrap/test_message_rate_limiter_assembly.py`,
  `tests/unit/bootstrap/test_register.py`,
  `tests/architecture/test_enterprise_registration.py`
