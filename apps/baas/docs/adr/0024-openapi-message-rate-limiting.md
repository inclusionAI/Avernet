# ADR-0024: OpenAPI message admission by target bot
## Status
superseded by [ADR-0025](0025-enterprise-message-rate-limiter-zcache.md)
## Date
2026-12-19
## Applies to
community
## Context
`POST /openapi/v1/messages` (and its streaming twin) is the external entry for
delivering a message to a Bot. The existing `bot_qpm` mechanism limits how many
runs a Bot may have active **inside the run queue**; a request that reaches the
queue has already consumed the OpenAPI handler, API-key verification, policy
authorization and run-record work. Callers therefore asked for a *source-level*
rejection that is explicitly **not** equivalent to `bot_qpm`: per-target-Bot
admission at the OpenAPI edge, returning 429 before a run is created.

The platform already has a distributed rate-limit primitive: OCB's gateway
provider calls TBase's native `RATELIMITER` command over TBaseProxy
(`RATELIMITER <key> <burst> 1 PX <ceil(burst/rate*1000)>`). BaaS needs the same
storage semantics without importing the gateway, and must keep the community
build free of internal endpoints and credentials.

## Decision
Add a second, independent admission seam to BaaS scoped to the OpenAPI message
entry:

- **Contract** — `spi/message_rate_limiter/` defines `MessageRateLimitPolicy`,
  `MessageRateLimitDecision`, `MessageRateLimiterUnavailableError` and the
  `BotMessageRateLimiter` protocol (`try_acquire(bot_id, policy)`); one call is
  one HTTP request, even for SSE. `spi/message_rate_limit_policy/` defines the
  `BotMessageRateLimitPolicyProvider` protocol (`resolve(bot_id)`) that loads
  the per-bot budget and keeps policy lookup behind a plugin seam.
- **Core** — `core/service/message_rate_limit/` validates the
  `message_rate_limit` section, wires the selected policy provider, enforces
  authorization **before** consuming budget, and fails **open** on
  `MessageRateLimiterUnavailableError` (a storage outage is never reported as
  quota exhaustion). When `enabled` is false the service admits directly
  without resolving a policy; when true selecting the `noop` limiter is a
  `ConfigError`, and a provider may resolve `None` (no configured budget) to
  admit that bot unlimited.
- **Adapters** — `deliver_message` and `deliver_message_stream` declare
  `_: None = Depends(check_message_rate_limit)` directly on their handler
  signatures, matching the existing parameter-style injection of
  `validate_api_key` and `get_bot_chat_context`; route-level
  `dependencies=[...]` is intentionally not used. The dependency parses the
  body's `bot_id`, authorizes it through `validate_policy`, then asks the
  admission service. A confirmed rejection becomes the existing
  429 + `Retry-After` envelope before the handler (and therefore before
  `BotRunner`) runs.
- **Policy provider** — the community
  `plugins/message_rate_limit_policy/config_file/` provider is the default
  (`plugins.message_rate_limit_policy: "config_file"`); it reads
  `message_rate_limit.default`/`overrides` (exact-match per `bot_id`, override
  wins) and requires `default` when enabled. `bot_qpm_config` reads
  `baas_bot_qpm_config.ingress_qpm`; missing row or non-positive value resolves
  `None` (unlimited). Enterprise overlays can register a dynamic policy source
  through `register_plugin_option("message_rate_limit_policy_plugin", ...)` in
  OCB's `enterprise/bootstrap/_register.py` without touching core admission
  logic.
- **Provider** — the community `plugins/message_rate_limiter/` ships only
  `noop` (default, unlimited). The production `tbase` provider is an
  **enterprise implementation in OCB**
  (`apps/baas/src/secbaas/enterprise/plugins/message_rate_limiter/tbase/`),
  registered as an extra selector option by
  `register_plugin_option("message_rate_limiter_plugin", "tbase", ...)` in
  OCB's `enterprise/bootstrap/_register.py`. This is the same seam as
  `CachePlugin` (`cache_plugin`/`real` in OCB, SPI in Avernet); the community
  build never imports enterprise code. Endpoint and secret name are deployment
  config, and the secret is resolved through the existing `SecretStorePlugin`.
  Command retries are disabled; a timeout is `ambiguous=True` and fails open.
  The wire contract (`RATELIMITER <key> <burst> 1 PX <window>`, reply decode)
  is pinned in OCB's `tbase/_protocol.py` and mirrors the OCB gateway provider.
- **Config** — `message_rate_limit` is disabled by default and carries
  `namespace`, `default` and per-`bot_id` `overrides`; both YAML trees expose
  `plugins.message_rate_limit_policy: "config_file"`. The TBase connection
  section (`message_rate_limit_tbase`) is owned by the OCB enterprise overlay
  alongside its provider; community defines no TBase config schema. Enabling the
  feature with `noop`, or with `config_file` and no default budget, is a
  composition-time `ConfigError` — never a silent unlimited fallback.

`bot_qpm` is untouched and keeps its queue-concurrency semantics; the two
mechanisms intentionally share neither keys nor budgets.

## Consequences
**Positive:** source-level 429 with one TBase round trip per message request;
per-Bot budgets are isolated by `namespace + bot_id`; other OpenAPI routes and
the application-level limiter are unchanged; production enables it purely by
configuration. The parameter-style declaration keeps the admission seam visible
in the handler signature and in FastAPI's dependency tree.

**Negative:** TBase's `RATELIMITER` is a fixed-window counter, so `Retry-After`
is window-granular and a window boundary can admit up to ~`2 * burst`; it is not
a continuously refilling token bucket.

**Risks:** a deployment that enables the feature without reachable TBase will
fail open by design — monitoring must alert on the dedicated dependency-failure
log line rather than on 429s. Budgets are static configuration; a dynamic
control plane is future work and must preserve this contract.

## Evidence
- community: `src/secbaas/community/spi/message_rate_limiter/`
- community: `src/secbaas/community/spi/message_rate_limit_policy/`
- community: `src/secbaas/community/core/service/message_rate_limit/`
- community: `src/secbaas/community/plugins/message_rate_limiter/noop/`
- community: `src/secbaas/community/plugins/message_rate_limit_policy/config_file/`
- OCB: `apps/baas/src/secbaas/enterprise/plugins/message_rate_limiter/tbase/`
- OCB: `apps/baas/src/secbaas/enterprise/bootstrap/_register.py` (`register_plugin_option("message_rate_limiter_plugin", "tbase", ...)`)
- OCB: `apps/baas/src/secbaas/enterprise/plugins/cache/real/_real_cache.py`
  (the `CachePlugin` seam this provider mirrors)
- community: `src/secbaas/community/adapters/web/routers/open_api/dependencies.py`
- community: `src/secbaas/community/adapters/web/routers/open_api/message_router.py`
- community: `src/secbaas/community/bootstrap/_configs.py`
- OCB: `apps/gateway/src/gateway/enterprise/plugins/rate_limiter/tbase/_plugin.py`
  (the existing `RATELIMITER` mapping this provider mirrors)
- community tests: `tests/unit/core/service/message_rate_limit/`,
  `tests/unit/plugins/message_rate_limiter/test_noop.py`,
  `tests/unit/plugins/message_rate_limit_policy/test_config_file.py`, `tests/unit/plugins/message_rate_limit_policy/test_bot_qpm_config.py`,
  `tests/unit/adapters/web/open_api/test_message_rate_limit_wiring.py`
- OCB tests: `apps/baas/tests/unit/plugins/message_rate_limiter/`,
  `apps/baas/tests/unit/bootstrap/test_register.py`
