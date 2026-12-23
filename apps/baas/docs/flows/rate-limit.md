# Run rate-limit boundary

## Scope and ownership

Upstream TEClaw rejects session admission or an LLM call when a Bot exceeds its
active-session or call limit. BaaS turns that rejection into a terminal run
outcome instead of a generic failure: the engine adapter owns the upstream
translation, the run-outcome helpers persist `RATE_LIMIT`, and the delivery
routers expose HTTP 429. BaaS does not retry a rate-limited run on its own; the
caller decides whether to deliver again.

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

- **HTTP 429 vs. mid-stream SSE HTTP 200.** HTTP 429 is returned only when
  `BotRateLimitError` (or `TooManyRequestsError`) is raised before the response
  starts—covering session admission and synchronous delivery rejections. On the
  Open API and Gateway SSE streaming routes, chunk consumption happens inside
  `StreamingResponse` after the HTTP 200 headers are sent, so a mid-stream
  LLM-call limit cannot return HTTP 429; it retains **HTTP 200** and reports the
  terminal rejection through an SSE `chat` event with `state="rate_limit"`.
  Streaming clients must check for `chat` events with `state="rate_limit"`
  rather than relying solely on HTTP 429, and use `error_code` and the transport
  stage to distinguish admission rejections from mid-stream LLM-call limits.
- A rate-limited run is terminal. Polling
  `GET /openapi/v1/messages/{message_id}` returns `status=RATE_LIMIT` and the
  stored code, falling back to `"DEFAULT"` when none was stored. `FAILED`
  behaves the same way; `TIME_OUT` and `ABORTED` still return `null`.
- `Retry-After` is advisory. BaaS does not schedule a retry from it.
- The stored code is the code the upstream peer reported. This page does not
  assert the provider's internal limit values or that a retry will succeed.

## Contracts and evidence

- [Error types](../../src/secbaas/community/api/bot_runtime/_exceptions.py)
  and the [shared 429 builder](../../src/secbaas/community/adapters/web/rate_limit.py)
- [TEClaw adapter translation](../../src/secbaas/community/plugins/bot/engine_adapter/teclaw/real/_real_teclaw.py)
- [Rate-limit detection](../../src/secbaas/community/core/service/bot_run/_chat_errors.py),
  [terminal outcome persistence](../../src/secbaas/community/core/service/bot_run/_run_outcome.py),
  and [run statuses](../../src/secbaas/community/core/repository/bot_run/_record.py)
- Routers: [Open API messages](../../src/secbaas/community/adapters/web/routers/open_api/message_router.py)
  and [Gateway messages](../../src/secbaas/community/adapters/web/routers/gateway/message_router.py)
- Tests: `tests/unit/core/service/bot_run/test_teclaw_rate_limit.py`; polling
  contract in `tests/unit/adapters/web/open_api/test_message_polling_contract.py`.

Verified against Avernet dev `260d8942`. Source and tests at the target
revision are authoritative; deployed upstream limits and runtime observations
must be checked separately.
