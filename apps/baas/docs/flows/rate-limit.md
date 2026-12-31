# Run and message-admission rate-limit boundaries

## Scope and ownership

BaaS has two independent rate-limit boundaries at the OpenAPI message entry:

- **Message admission (before delivery).** `POST /openapi/v1/messages` and
  `POST /openapi/v1/messages/stream` check a per-target-Bot request budget
  before the handler runs. A confirmed rejection returns HTTP 429 with
  `error_code="MESSAGE_RATE_LIMITED"` before any run is created; the request
  never reaches `BotRunner` and has no run record to poll. This admission is
  independent of `bot_qpm`, which limits how many runs a Bot may have active in
  the run queue.
- **Run rate limit (after delivery).** Upstream TEClaw rejects session
  admission or an LLM call when a Bot exceeds its active-session or call
  limit. BaaS turns that rejection into a terminal run outcome instead of a
  generic failure: the engine adapter owns the upstream translation, the
  run-outcome helpers persist `RATE_LIMIT`, and the delivery routers expose
  HTTP 429. BaaS does not retry a rate-limited run on its own; the caller
  decides whether to deliver again.

## Message admission boundary

1. **Configuration.** `user_config.message_rate_limit` holds `enabled`
   (default `false`), `namespace` (default `"default"`), a `default` budget and
   exact-match `overrides` keyed by normalized `bot_id`; a budget is `rate`
   (per second) plus `burst`. `plugins.message_rate_limit_policy` selects the
   policy provider (`config_file` by default, or `bot_qpm_config`), and
   `plugins.message_rate_limiter` selects the limiter provider (community ships
   only `noop`; the enterprise overlay registers `zcache`, which calls the
   ZCache/TBase native fixed-window `RATELIMITER` command, and selects it with
   `bot_qpm_config` on prepub and prod).
   Enabling admission with `noop`, or with `config_file` and no `default`, is
   a `ConfigError` at composition time. When disabled, the service admits
   directly without resolving a policy.
2. **Policy resolution.** `config_file` returns the override for an exact
   normalized `bot_id`, otherwise `default`. `bot_qpm_config` reads
   `baas_bot_qpm_config.ingress_qpm` and maps it to `rate = ingress_qpm / 60`,
   `burst = ingress_qpm`; a missing row, non-positive value or lookup failure
   resolves `None` (unlimited). Any provider may resolve `None` to leave that
   Bot unlimited.
3. **Request admission.** The dependency is attached only to the two message
   delivery handlers and runs after API-key validation. It parses the JSON
   body's `bot_id`, normalizes zero-padded entity IDs, authorizes the target
   through the existing Bot policy check, then calls `admit(bot_id=...)` with
   the canonical `bot_id` returned by that check (so aliases share one counter)
   once per HTTP request, including SSE. Authorization happens before budget
   consumption, so an unauthorized target never consumes budget. Malformed or
   botless bodies are left to the handler validation.
4. **Decision.** A confirmed rejection becomes the shared 429 envelope:
   `{"code": 42901, "error_code": "MESSAGE_RATE_LIMITED", "message": ...}`
   with `Retry-After` set to at least one second; the handler and `BotRunner`
   do not run. An allowed request continues unchanged. Because the dependency
   runs before the response starts, a rejected streaming request also receives
   HTTP 429 rather than HTTP 200.
5. **Fail-open.** A limiter backend failure
   (`MessageRateLimiterUnavailableError`, including an ambiguous timeout) logs
   `message rate limit dependency failure (ambiguous=...)` and admits the
   request instead of returning 429. A deployment that enables admission
   without a reachable backend therefore forwards traffic; that dependency
   failure log line, not 429 rates, is the alerting signal.

## Ordered path

1. **Session admission (pre-delivery).** The adapter calls upstream
   `POST /api/v1/sessions`. A 429, or a 503 whose body code is
   `ACTIVE_SESSION_LIMIT_EXCEEDED` or
   `ACTIVE_SESSION_RATE_LIMIT_UNAVAILABLE`, becomes `BotRateLimitError`. Any
   other 503 keeps its existing failure path. The error keeps the upstream
   code, `retryable`, the parsed `Retry-After` (integer seconds or HTTP date)
   or `retryAfterMs`, and the upstream status.
2. **Delivery HTTP surface.** `POST /openapi/v1/messages` and
   `POST /openapi/v1/messages/stream` (Open API), like the Gateway
   `/openapi/v1/chat` and `/openapi/v1/chat/stream` routes, map
   `BotRateLimitError` raised during the initial `deliver_message` /
   `deliver_message_stream` call (before an SSE `StreamingResponse` starts) to
   HTTP 429. The detail is
   `{"code": 42901, "error_code": <upstream code or RATE_LIMITED>,
   "message": ...}`; `Retry-After` is present only when whole seconds were
   derived. `TooManyRequestsError` is the local task-concurrency rejection and
   is a separate source of the same 429 surface.
3. **WS first frame.** `chat/state="rate_limit"` is terminal alongside
   `error`. BaaS records the frame's `errorCode` (default
   `LLM_CALL_RATE_LIMIT_EXCEEDED`) and ignores a later `final` frame. Streaming
   emits an SSE `chat` chunk with `state="rate_limit"`, not a top-level
   `error`.
4. **Persistence.** A rate-limit exception writes
   `baas_bot_run.status = RATE_LIMIT` with the stored `error_code`; an abort
   code still writes `ABORTED`. `RATE_LIMIT` is part of the terminal status
   set.
5. **Queue and stream fallback.** A worker that observes a `RATE_LIMIT` run
   maps it to `StreamChunk(type="rate_limit")`; it does not complete the run
   as success.

## Failure boundaries

- **HTTP 429 vs. mid-stream SSE HTTP 200.** HTTP 429 is returned only before
  the response starts: message admission (`MESSAGE_RATE_LIMITED`), session
  admission (`BotRateLimitError`), and the local task-concurrency rejection
  (`TooManyRequestsError`). On the Open API and Gateway SSE streaming routes,
  chunk consumption happens inside `StreamingResponse` after the HTTP 200
  headers are sent, so a mid-stream LLM-call limit cannot return HTTP 429; it
  retains **HTTP 200** and reports the terminal rejection through an SSE `chat`
  event with `state="rate_limit"`. Streaming clients must check for `chat`
  events with `state="rate_limit"` rather than relying solely on HTTP 429, and
  use `error_code` and the transport stage to distinguish message admission,
  session admission and mid-stream LLM-call limits.
- Message admission is per request, not per run: it rejects before a run record
  exists and does not write `RATE_LIMIT` run status. Its `Retry-After` comes
  from the limiter provider. The enterprise `zcache` provider runs the native
  fixed-window command with window
  `max(1, ceil(burst / rate * 1000))` milliseconds, admits up to `burst`
  requests per window, and on rejection derives
  `retry_after_seconds = max(1, expire_time_ms) / 1000` from the window's
  remaining expiry (rounded up to whole seconds, at least 1). See
  [ADR-0026](../adr/0026-zcache-tbase-ratelimiter-message-admission.md).
- A rate-limited run is terminal. Polling
  `GET /openapi/v1/messages/{message_id}` returns `status=RATE_LIMIT` and the
  stored code, falling back to `"DEFAULT"` when none was stored. `FAILED`
  behaves the same way; `TIME_OUT` and `ABORTED` still return `null`.
- `Retry-After` is advisory. BaaS does not schedule a retry from it.
- The stored code is the code the upstream peer reported. This page does not
  assert the provider's internal limit values or that a retry will succeed.

## Contracts and evidence

- Message admission: [ADR-0024](../adr/0024-openapi-message-rate-limiting.md),
  [ADR-0026](../adr/0026-zcache-tbase-ratelimiter-message-admission.md),
  [OpenAPI dependency](../../src/secbaas/community/adapters/web/routers/open_api/dependencies.py),
  [service](../../src/secbaas/community/core/service/message_rate_limit/_service.py),
  [composition](../../src/secbaas/community/core/service/message_rate_limit/_builder.py),
  [policy providers](../../src/secbaas/community/plugins/message_rate_limit_policy/)
  and the [message router](../../src/secbaas/community/adapters/web/routers/open_api/message_router.py)
- [Error types](../../src/secbaas/community/api/bot_runtime/_exceptions.py)
  and the [shared 429 builder](../../src/secbaas/community/adapters/web/rate_limit.py)
- [TEClaw adapter translation](../../src/secbaas/community/plugins/bot/engine_adapter/teclaw/real/_real_teclaw.py)
- [Rate-limit detection](../../src/secbaas/community/core/service/bot_run/_chat_errors.py),
  [terminal outcome persistence](../../src/secbaas/community/core/service/bot_run/_run_outcome.py),
  and [run statuses](../../src/secbaas/community/core/repository/bot_run/_record.py)
- Routers: [Open API messages](../../src/secbaas/community/adapters/web/routers/open_api/message_router.py)
  and [Gateway messages](../../src/secbaas/community/adapters/web/routers/gateway/message_router.py)
- Tests: `tests/unit/core/service/bot_run/test_teclaw_rate_limit.py`; polling
  contract in `tests/unit/adapters/web/open_api/test_message_polling_contract.py`;
  admission in `tests/unit/adapters/web/open_api/test_message_rate_limit_wiring.py`,
  `tests/unit/core/service/message_rate_limit/`,
  `tests/unit/plugins/message_rate_limit_policy/test_config_file.py` and
  `tests/unit/plugins/message_rate_limit_policy/test_bot_qpm_config.py`.

Verified against Avernet dev `9c2d55e39`. Source and tests at the target
revision are authoritative; deployed upstream limits and runtime observations
must be checked separately.
