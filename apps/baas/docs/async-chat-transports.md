# Async chat transport isolation

This is an internal capability contract (consumer → transport), not a new
external Service API or registered Plugin API. Engine wire protocols, system
config `a2a_mode`, pool request methods, reuse rules and interaction persistence
are unchanged. See [ADR-0016](adr/0016-chat-transport-state-ownership.md).

## Responsibilities and dependency direction

Source paths in the table are relative to
`src/secbaas/community/core/service/bot_run/`, except bootstrap.

| File | Owns | Must not own |
| --- | --- | --- |
| `_async_chat_client.py` | Sessions, same-session fail-fast guard, send/stream orchestration, retry/backoff policy | Wire clients, concrete selection, fallback tables or auth policy |
| `_async_chat_events.py` | Event handling, stream translation, trace restoration, interaction polling/persistence | Concrete transports, fallback release or protocol routing |
| `_async_chat_client_transport.py` | `ChatTransport`, callbacks, factory signature and mode validation | Implementations, selection or mutable session state |
| `_async_chat_transport_base.py` | Main connection lifecycle, callback registration, operation forwarding, credential snapshot (re-minted on main reconnect, ADR-0023) | Conversation state, retry/backoff or A2A policy |
| `_async_chat_client_ws.py` | WS construction and unchanged WS signatures | A2A imports, probing, fallback or HTTP token minting |
| `_async_chat_client_a2a.py` | A2A probing, grey fallback, secondary WS lifecycle, run ownership, HTTP interaction auth/routing | Facade references or access to its state/helpers |
| `bootstrap/_chat_transport.py`, `bootstrap/_core_services.py` | Concrete selection, lazy imports and pool factory injection | Conversation policy |
| `_bot_websocket_client.py` / `_bot_a2a_client.py` | Their respective wire protocols | Facade session/concurrency policy |
| `_chat_errors.py` | Shared rejection/disconnection exceptions | Either wire implementation |

```text
bootstrap ── injects factory ──> AsyncChatClientPool
    │                                  │ injects selected ChatTransport
    └── selects WS / A2A         AsyncChatClient + AsyncChatEvents
                                       │ operations
                                  ChatTransport
                                   /       \
                                  WS       A2A
                                   ^        │
                                   └────────┘ explicit compatibility fallback
```

There is no `owner` constructor argument, reverse bootstrap import or raw-client
`*_target()` API. The facade depends only on the contract. Implementations
receive narrow callbacks, never the facade, `SessionState` or its mutable tables.
A2A may use the stable WS constructor for compatibility; WS cannot depend on
A2A. `off` must work without importing either A2A module.

## Operation and callback contract

- `send`, `inject` and `abort` receive the existing chat arguments and return
  the raw engine response. The facade maps `ok=False` to `ChatRequestError` for
  send/inject. Transport run ownership is cleared on an explicit send rejection
  (`ok=False` or `ChatRequestError`), never on uncertain ACK timeout/cancellation.
- Each `AsyncChatClient` admits one in-flight `send`/stream per session key and
  raises `ConcurrentSessionError` immediately for a second one instead of
  queueing; `inject` remains allowed during an active send. The pool still
  accepts `max_concurrent_per_conn` and `session_key_timeout` for
  constructor/config compatibility, but both are deprecated no-ops.
- Engine `message` and `data` sub-objects are read through `event_dict`:
  missing or non-dict values behave like empty dicts, so lifecycle/tool frames
  are ignored and final completion applies with empty content instead of
  raising `'str' object has no attribute 'get'`.
- `resolve_interaction` receives the session key and resolution. The transport
  chooses the wire connection and supplies only that protocol's arguments; it
  returns the existing `EngineInteractionResolveExchange` for facade persistence.
  `can_resolve_interaction(session_key)` reports that session's uplink availability;
  a main reconnect must not suppress dispatch on a healthy fallback connection.
- `is_connected`, `transport_name`, `uri`, `has_active_sessions()` and
  `tracks_session()` expose diagnostics and pool-relevant occupancy, not clients.
- `refresh_outbound_auth(headers)` preserves the latest nonempty credential
  snapshot for the next handshake. Only an active A2A leg additionally refreshes
  per-request HTTP auth. The transport copies the caller's header dictionary.
- `bind_events(ChatTransportCallbacks(...))` is required before connecting and
  snapshots the event registry. Rebinding a live main connection fails clearly.
  `events` maps the existing event names to handlers; callbacks retain their
  existing payload/dispatch signature, including wildcard event logging.
- `on_disconnect(event, payload)` notifies a current main connection failure;
  the facade terminates unfinished waiters and signals its retry monitor.
- `on_sessions_failed(keys, message, source)` reports failure of exactly the
  supplied registered keys. The facade alone changes its unfinished states;
  completed/unknown sessions and unrelated waiters are untouched. A fallback
  failure does not trigger main reconnect.
- A send snapshots the wire connection state before writing. When the connection
  is already non-`OPEN`, `RequestNotSentError` means the frame was not written
  and the caller may replay once; a close during the write remains an unknown
  outcome and must not be replayed. The client pool also exposes `discard(client)`
  so a send-side-dead connection is removed before `recv_loop` marks it
  disconnected. Regressions: `tests/unit/core/service/bot_run/test_bot_websocket_client.py`
  and `test_async_chat_client_pool.py`.

## Lifecycle and routing invariants

- Event/disconnect handlers are registered **before** any main/fallback
  handshake. Failed or cancelled handshakes dispose of their candidates.
- `connect()` establishes the main connection and returns server information.
  `reconnect()` replaces only main, retaining callbacks and secondary runs.
  `close()` disposes of all connections and transport ownership. Intentional
  disposal does not emit a main-disconnect or scoped-failure callback.
- `off` uses WS; `grey` probes A2A and selects WS on `A2aUnavailableError`;
  `on` propagates it. This branch retains fail-fast behavior for `on` if no HTTP
  base can be derived (dev's legacy implementation fell back for non-WS input).
  Valid WS endpoints need no URL/config migration.
- A2A alone owns the attachment fallback connection, lock and per-session
  ownership. Existing fallback runs remain routable for abort/interaction even
  if grey main reconnect selects WS. Full close also attempts fallback cleanup
  if closing main fails.
- Real terminal frames from the **current fallback** release ownership before
  forwarding to the facade, including when no waiter exists. Inject terminals,
  primary events and retired fallback frames cannot release it. Exact keys take
  priority over the existing contains/optional case-insensitive matching.
- ACK return, waiter timeout/cancellation and early stream close do not imply
  engine termination; fallback ownership survives them. Fallback disconnect
  clears its ownership and reports only those keys as an unknown run outcome.
- Background A2A interaction dispatch re-mints using its injected token minter;
  mint failure logs and uses the last-known token. Request legs (send, inject,
  abort and interaction dispatch) on WS main/fallback never mint, refresh HTTP
  auth or receive A2A's extra `session_key` resolve argument. Main reconnection
  — WS or A2A — re-mints the credential snapshot through the same injected
  token minter (mint failure or timeout logs a warning and raises
  `ChatCredentialRefreshError` instead of replaying a stale snapshot; an
  empty mint keeps the last-known token; a pure refresh-failure terminus
  reports `Reconnect abandoned` at WARNING, ADR-0023); the WS fallback leg
  still never mints and inherits the refreshed snapshot.
- Dev's SSE keepalive, upstream error and request auth implementations stay in
  `_bot_a2a_client.py`, unchanged by this refactor, as is the WS wire client.

## Internal constructor migration

Constructors are explicit: the pool requires `transport_factory`; the facade
requires an already selected `transport`. No implicit fallback imports bootstrap
from core. Production bootstrap injects `build_chat_transport` as a callable
(`providers.Object`), not a prebuilt connection:

```python
# Assembly layer only; normal consumers continue using pool.get(...).
pool = AsyncChatClientPool(transport_factory=build_chat_transport)
transport = build_chat_transport(uri=uri, mode="off", headers=headers)
client = AsyncChatClient(transport=transport, max_retries=1)
```

The pool's existing per-call token minter is passed to new transports; reuse
refreshes credentials without replacing the original minter context. Direct
internal/enterprise constructor users must adopt injection; pool `get(...)`
callers and wire/API/config consumers need no migration.

## Validation and change impact

A2A auth/probing/ownership changes should touch only its implementation/tests;
WS wire changes should touch only WS implementation/tests. Contract or shared
callback changes require both regressions. This seam does not replace the
BaaS SPI/plugin architecture (ADRs 0001/0003/0015); legacy wire paths are retained
rather than mixing a package relocation into this refactor.

Tests prove both sides independently: `test_async_chat_facade_contract.py`
exercises the facade with a strict fake capability; transport isolation tests
bind callbacks with no facade. Lifecycle/ownership regressions cover handshake
ordering, cancellation, scoped failures, reconnect vs close and auth isolation.
AST boundaries prevent owner access, raw targets, concrete facade dependencies
and selection outside bootstrap. A fresh-interpreter check enforces WS without
A2A imports or HTTP minting.

From `apps/baas/`:

```bash
.venv/bin/pytest -q tests/unit/core/service/bot_run \
  tests/community/service/bot_run/test_bot_a2a*.py \
  tests/community/service/bot_run/test_async_chat_a2a_integration.py \
  tests/architecture
```

The community suite uses real loopback TCP for streaming, errors, cancellation
and HITL; it needs permission to bind local ports. Buffered ASGI transport is
not an equivalent streaming-timing test. Unit/architecture suites require no
external services. The full Singlebox product gate remains a separate check.

## Run cancellation boundary

Engine notification alone cannot settle a durable Run. After ownership validation,
`POST /openapi/v1/runs/{run_id}/abort` delegates exactly that ID to
`BotRunAbortService.abort_run`; it never expands cancellation to a session query.
To prevent a delayed session-scoped abort from cancelling the next request, the
worker first marks PENDING/RUNNING results ABORTED, then awaits best-effort engine
abort dispatch before publishing cancellation to execution owners. It records
`result_extra.abort_dispatched=true`, writes the queue abort signal, finishes queue
work and cancels its local task. The default dispatcher's local cancellation and
one-second durable-state poll both require this marker for ABORTED runs. A queue
owner receiving an unhandled abort signal dispatches before cancelling; an owner
seeing the marker must not dispatch again. The marker records a completed dispatch
attempt, including best-effort failure, and does not prove engine termination.
Persistence failures propagate to the API. The owner's `begin_abort` transition
atomically records `result_extra.abort_requires_engine` from the result's prior RUNNING
status, which is published after session serialization. Queue RUNNING means
claimed and does not establish execution ownership. A retry without
`abort_dispatched` repeats the engine notification only if this persisted
ownership flag is true; an interrupted notification must finish before cleanup.
A completed dispatch marker skips notification on subsequent retries.
Engine-reported cancellation uses `update_aborted` without this intent flag, so
retrying an already stopped run cannot notify a newer session execution.
Session-level and exact-run aborts use the same per-run async fence and the
existing auto-renewing distributed lock across workers. Local overlapping calls
wait for the active notification before retrying cleanup. Both guards are
released even when persistence fails, allowing a later retry.
Repeated cancellation is safe, and late status/result writes cannot replace a
terminal result. Pending work does not notify the engine because another run may
currently own the same session.

`BotRunner.abort` remains a best-effort engine notifier. A received chat
`state=aborted` settles the facade waiter and emits an `aborted` terminal chunk;
both ordinary and streaming dispatch preserve ABORTED instead of completing it.
Queue workers serialize each Bot's count-and-claim operation with the existing
distributed lock, so different pending candidates cannot race past its concurrency
limit. The temporary Golden policy Bot explicitly selects
`bot_run.dispatcher_route.<bot_id>=QueueTaskMessageDispatcher` and deletes that
configuration during registry cleanup; global routing defaults remain unchanged.

Direct SSE streams use the same per-run distributed lock for disconnects.
Closing the iterator or cancelling the heartbeat producer waits for
`BotService.abort` while the active chat client still owns the session. The
dispatcher then records ABORTED and marks the dispatch attempt. A request
still waiting for session admission can only cancel its own local run.
A delivered terminal frame keeps its original outcome even on immediate close.
Only the engine can confirm cancellation and close the transcript.
Per-engine override is controlled via `system_config` keys
`bot_run.stream_disconnect_abort_enabled.{engine_type}` -> `.default` (default
`"true"`); when `"false"`, disconnecting a direct SSE stream skips engine
abort and records `FAILED` (`"stream interrupted"`) if the run is not yet
terminal.

Regression evidence: `tests/unit/core/service/bot_run/test_stream_disconnect.py`,
`test_exact_run_abort.py`,
`test_abort_session_fence.py`, `test_async_chat_events.py`, and
`tests/e2e/contracts/test_runtime_policy_golden.py`.
