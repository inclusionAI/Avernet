# Standard evaluation environment routing

## Scope and ownership

A standard evaluation request may pin one lifecycle environment ID
(`eval_env_id`) in addition to its evaluation tag. The same selector must
choose the binding on message delivery, message abort and session reads, be
forwarded to the engine, and fence queued execution and cancellation so a run
never lands on another environment that shares the same session ID.

`EvalEnvContext` in
[`api/eval_env`](../../src/secbaas/community/api/eval_env/_eval_env_context.py)
is the shared value; Open API selectors live in
[`eval_selectors.py`](../../src/secbaas/community/adapters/web/routers/open_api/eval_selectors.py),
identity and fencing helpers in
[`_eval_env_headers.py`](../../src/secbaas/community/core/service/bot_run/_eval_env_headers.py),
and binding selection in
[`_binding_resolver.py`](../../src/secbaas/community/core/service/bot_run/_binding_resolver.py).
`X-Eval-Id` is the observation root only: it is logged and relayed, never
used to select a binding or authorize a target. RSI evaluation
(`biz_scene: rsi_eval`) and caller-instance selection do not use this
standard environment selector.

## Selector contract

| Input | Accepted form | Notes |
| --- | --- | --- |
| `X-Eval-Env-Id` | `^[A-Za-z0-9_-]{1,32}$` | Malformed value is HTTP 422. The ID alone implies the `eval` tag. |
| `X-Agentclaw-Default-Tag` | `default`, `eval`, `eval-<name>`, `eval_<name>` | Session reads return 422 for other values. Message delivery also accepts legacy stage tags (for example `verify`) when no environment ID is present. |
| Duplicate selector headers | All values must match | Different repeated values return HTTP 400 `Conflicting evaluation headers`. |
| `metadata.eval_env_id` | Must equal the header ID | The lifecycle ID must come from the header; metadata alone or a mismatch returns HTTP 400 `Conflicting evaluation environment`. A top-level body `eval_env_id` is ignored. |
| `metadata.default_tag` | Must equal the effective tag | Effective tag follows the header tag, or `eval` when only an ID is sent. `metadata.bot_options.lifecycle_stage` must be absent or `eval`. |

An environment ID combined with a named evaluation tag
(`eval-<name>`/`eval_<name>`) is rejected with HTTP 400. Selection is also
rejected when the request carries `biz_scene: rsi_eval`, or both a `user_id`
and a caller/credential token. Session reads apply the header pattern to the
tag and return HTTP 422 before any binding lookup for invalid values.

## Message delivery and binding resolution

1. **Metadata injection.** `evaluation_metadata` validates headers and body
   metadata before the session-log plugin writes to request metadata. With an
   environment ID it stamps `bot_options.lifecycle_stage="eval"`, the effective
   `default_tag` and `eval_env_id`. When the observation root or an effective
   tag is present, `extract_eval_headers` records `eval_id`/`default_tag` and
   derives the stage (`default`/`eval` map to `eval`, other tags keep their
   stage). Header-only legacy tags keep working; an explicit environment ID
   requires the standard `default`/`eval` tag contract.
2. **Binding lookup.** `resolve_binding` forwards `default_tag` only for stage
   `eval` and passes the environment ID to the real bot-service plugin, which
   adds it to the binding query. `eval_env_selector` independently rejects an
   ID with a non-eval stage, a tag other than `eval`/`default`, an empty,
   untrimmed or longer-than-32 value, `rsi_eval`, or caller credentials with
   `PaasError(CONFIG_INVALID, "Invalid evaluation environment selector")`.
   An explicit environment ID that resolves to no binding returns `None` and
   HTTP 404; it never falls back to another environment or the zone main
   binding. A named evaluation tag without an ID selects only that binding.
3. **Caller conflict.** An explicit environment ID combined with a caller
   instance is rejected with
   `BotServiceError("Cannot select both a caller instance and an evaluation environment")`.
   A TeClaw `user_id` alone is not a caller selector, so a standard evaluation
   request may still carry it.
4. **Engine headers.** The engine adapter forwards the present `X-Eval-Id`,
   `X-Agentclaw-Default-Tag` and `X-Eval-Env-Id` metadata values as routing
   headers; the observation root does not alter the selected target.
5. **Idempotent retry.** Re-delivering the same `message_id` compares the
   stored and current environment context and environment ID. A changed tag or
   ID is rejected with
   `BotServiceError("Message belongs to another evaluation environment")`
   instead of reusing the stored run.

## Session reads

The five Open API session GET endpoints accept `X-Agentclaw-Default-Tag` and
`X-Eval-Env-Id`; see [session reads](session-reads.md). A valid tag without an
ID selects that tag's binding (named evaluation bindings included), and an ID
alone selects the `eval` zone's environment. A Bot-type API key cannot use
either header to widen its `bot_id` scope (HTTP 403). Invalid headers return
422, conflicting duplicate values return 400, and a missing selected binding
returns 404 without falling back to `online`.

## Queue execution and cancellation

- **Queue snapshot.** When a standard evaluation run is enqueued, the
  dispatcher records `eval_target = [env_id or None, binding_id, device_id]`
  in the queue work-item meta. Ordinary runs have no snapshot.
- **Execution fence.** Before dispatch the worker resolves the binding again.
  If the resolved target changed, or no binding resolves, it marks the run
  failed with `binding not found: <bot_id>` and never calls the engine. Target
  comparison requires the same binding and device; an environment ID may be
  absent on only one side for a legacy main request, otherwise both must match.
- **Session locks.** Standard evaluation runs use a lock name derived from a
  hash of `[env, bot_id, binding_id, device_id, session]` rather than only the
  session ID, so different evaluation targets sharing one session do not block
  each other. A main run with and without an environment ID shares a lock when
  it resolves to the same binding and device.
- **Abort confirmation.** On message abort, optional header values must equal
  the stored target; omitted headers use the stored target, a conflicting header
  returns HTTP 400, and a malformed ID returns HTTP 422 after message ownership
  is checked. Legacy messages that stored only a stage accept a matching tag.
  Worker abort notification checks the queue snapshot with the same target
  comparison; direct dispatch without a queue snapshot requires a nonempty
  pinned environment ID.

## Failure boundaries

| Condition | Result |
| --- | --- |
| Invalid header ID/tag or conflicting duplicate header values | 422 or 400 before delivery, read or cancellation work |
| Header and body metadata disagree, or ID/tag combination invalid | 400 `Conflicting evaluation environment`; no lookup or run |
| Explicit ID has no binding | 404 fail-closed; no fallback to another environment |
| Same `message_id` retried with another environment | `Message belongs to another evaluation environment`; stored run is not reused |
| Target changed or disappeared between enqueue and execution | Run marked failed with `binding not found: <bot_id>`; no engine call |
| Abort headers do not match the stored target | 400; the stored run is not retargeted |
| `X-Eval-Id` sent alone or with another target | Observation only; never selects or widens a target |

## Contracts and evidence

- [Environment context](../../src/secbaas/community/api/eval_env/_eval_env_context.py)
- [Open API selector validation and metadata checks](../../src/secbaas/community/adapters/web/routers/open_api/eval_selectors.py)
- [Identity, target fencing and retry/lock helpers](../../src/secbaas/community/core/service/bot_run/_eval_env_headers.py)
- [Binding resolver](../../src/secbaas/community/core/service/bot_run/_binding_resolver.py)
- [Queue dispatcher target snapshot](../../src/secbaas/community/core/service/bot_run/_queue_task_message_dispatcher.py)
  and [worker execution fence](../../src/secbaas/community/core/service/bot_run/_executor.py)
- [Abort notification check](../../src/secbaas/community/core/service/bot_run/_runner.py)
- [TeClaw CREATE identity selection](../../src/secbaas/community/core/service/device_manage/_eval_env_target.py)
  and [device config assembly](../../src/secbaas/community/core/service/device_manage/_device_service.py)
- [Session router](../../src/secbaas/community/adapters/web/routers/open_api/session_router.py)
  and [message router](../../src/secbaas/community/adapters/web/routers/open_api/message_router.py)
- Tests: `tests/unit/core/service/bot_run/test_eval_env_routing.py`,
  `tests/unit/adapters/web/open_api/test_session_read_routing.py`,
  `tests/unit/adapters/web/open_api/test_eval_env_context.py`,
  `tests/unit/core/service/bot_run/test_abort_service.py`
- Verified against Avernet dev `9c2d55e39`. Re-verify after the selectors,
  resolver, queue snapshot or abort checks move.
