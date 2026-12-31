# Service-bot binding lookup and request resilience

## Scope and ownership

Normal-mode run resolution and Open API reads resolve a published Bot binding
through `BotBindingResolver.resolve_binding`, which calls the configured
`BotServicePlugin.get_binding`. The community default plugin is `stub`; this
page describes the HTTP contract and retry behavior of the real plugin
`AiohttpBotServicePlugin` under
`src/secbaas/community/plugins/bot_service/real/`. Caller-mode runs (`user_id`
in metadata) use the separate [caller run binding flow](caller-run-binding.md)
and do not call this lookup path.

## Request flow

1. `resolve_binding` derives the lifecycle stage from the explicit
   `lifecycle_stage` or run metadata, forwards metadata `default_tag` only for
   the `eval` stage, and calls
   `get_binding(bot_id, owner_id, stage, default_tag=...)`.
   For `default` and `eval` tags, the resolver validates and passes the
   optional `metadata.eval_env_id` from `X-Eval-Env-Id` to `get_binding`; an
   ID outside the standard evaluation contract raises `CONFIG_INVALID`. The
   real plugin adds `eval_env_id` to the binding query when present. See
   [standard evaluation environment routing](eval-environment-routing.md).
2. `get_binding` rejects an empty `base_url` with `CONFIG_INVALID`. For
   `stage == "all"` it tries `online → verify → draft` in order and returns the
   first success; `NOT_FOUND` moves to the next stage, and any other
   `PaasError` aborts the fallback immediately. If every stage returns
   `NOT_FOUND`, the lookup surfaces `NOT_FOUND` instead of another fallback.
3. The real plugin sends `GET /api/service-bot/publish/{bot_id}/binding` with
   `owner_id`, `stage`, optional `default_tag` and injected HTTP headers. A
   successful envelope yields `BotBindingData`; `get_binding` normalizes
   `engine_type` (a supported `active_runtime_engine_type` wins, and
   `claude_code` templates other than `normalCC` route to `aicoding`) before
   returning it.
4. `resolve_binding` converts the result to `BotBindingInfo`. A `NOT_FOUND`
   becomes `None` and each caller keeps its existing missing-binding mapping;
   every other `PaasError` propagates.
5. The lookup is read-only and writes no binding state. The `all` stage order
   is the only fallback; an explicit stage or eval tag never falls back to
   `online`.

## Request resilience (real plugin)

[`_binding_http.py`](../../src/secbaas/community/plugins/bot_service/real/_binding_http.py)
owns the per-attempt request and retry helpers; `_plugin.py` owns stage
selection and envelope normalization.

- **Attempts and budget**: at most 3 attempts per stage lookup, separated by
  exponential backoff 0.5s then 1.0s, capped at 2.0s. A 20s monotonic deadline
  bounds the whole lookup; each attempt uses
  `max(min(configured_timeout, remaining_budget), 0.05)` seconds.
- **Retried failures**: transport-level `aiohttp.ClientError`, `TimeoutError`
  and `ValueError` (malformed JSON), and only while an attempt and budget
  remain.
- **No retry**: `PaasError` (HTTP status, envelope or validation failures),
  `asyncio.CancelledError` (propagates immediately), and any other unexpected
  exception (wrapped once as `PLATFORM_UNAVAILABLE`).
- **Exhausted retries**: raises `PaasError(PLATFORM_UNAVAILABLE)` from the last
  exception with `binding request failed: <ExceptionType>: <message>
  (bot_id=..., stage=..., attempts=N)`. Unexpected non-transport exceptions
  keep the same prefix and `(bot_id=..., stage=...)` attribution without an
  `attempts` field.
- **HTTP status mapping**: 401/403 → `AUTH_FAILED`; 429 → `RATE_LIMITED`;
  other 4xx → `CONFIG_INVALID`; 5xx → `PLATFORM_ERROR`.
- **Envelope mapping**: a 200 body failing `Result[BotBindingData]` validation
  becomes `PLATFORM_ERROR` naming only the error count and first field path,
  never field values. A business failure with `error_code=404`, or `500` whose
  message says no success/validating publish was found, becomes `NOT_FOUND`;
  other business failures or missing `data` become `PLATFORM_ERROR`.
- **Session ownership**: `_get_session` lazily creates one shared
  `aiohttp.ClientSession` under a double-checked `asyncio.Lock`.

## Failure boundaries

| Condition | Result |
| --- | --- |
| Empty `base_url` | `CONFIG_INVALID` before any request |
| Transient transport, timeout or malformed JSON | Retried within the 3-attempt / 20s budget; success hides earlier failures |
| Retries or budget exhausted | `PLATFORM_UNAVAILABLE` with exception type/message and `bot_id`, `stage`, `attempts` |
| HTTP 401/403, 429, other 4xx, 5xx | `AUTH_FAILED`, `RATE_LIMITED`, `CONFIG_INVALID`, `PLATFORM_ERROR`; no retry |
| Envelope business failure | `NOT_FOUND` or `PLATFORM_ERROR`; no retry |
| Missing binding (`NOT_FOUND`) | `resolve_binding` returns `None`; message delivery on all four Open API/Gateway message routes returns HTTP 404 with `{"code": 60001, "message": "Bot binding not found: ..."}`; Open API session reads return 404. An explicit evaluation environment ID never falls back to another environment. |
| Task cancellation | `asyncio.CancelledError` propagates without retry |

## Contracts and evidence

- [Binding resolver](../../src/secbaas/community/core/service/bot_run/_binding_resolver.py)
- [Real plugin: stage lookup and envelope checks](../../src/secbaas/community/plugins/bot_service/real/_plugin.py)
- [Binding HTTP helpers and retry budget](../../src/secbaas/community/plugins/bot_service/real/_binding_http.py)
- [Binding request resilience tests](../../tests/unit/plugins/bot_service/test_binding_request_resilience.py)
  cover transient retry and exponential backoff, cancellation propagation,
  exhausted-retry attribution and concurrent session creation.
- [Bot-service plugin tests](../../tests/unit/plugins/bot_service/test_bot_service_plugin.py)
  cover stage fallback, envelope mapping and engine normalization.
- Verified against Avernet dev `9c2d55e39`. Re-verify after the resolver, plugin
  or binding HTTP helpers move.
