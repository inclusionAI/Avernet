# L1 interoperate and deliver

Owner: Backend `core/task/context_collab/l1_interoperate_deliver`.

## Context Boundary

```yaml
purpose: Domain-side interoperation and outbound delivery contracts for the collaboration layers.
provides:
  - A2aDeliveryPort
  - MockA2aDelivery
  - OpenApiBotDeliveryPort
  - L1OpenApiBotDelivery
  - BotSendResult
  - BotSessionRuntimeStatus
  - OpenApiBotError
consumes:
  - httpx
  - pydantic
internal_dependencies:
  - agentclaw.community.core.task.context_collab.errors
  - agentclaw.community.core.task.context_collab.runtime_logging
  - agentclaw.community.log
```

`A2aDeliveryPort` remains the generic A2A/ACCS envelope port.  Product Runtime
Bot execution uses the provider-specific `OpenApiBotDeliveryPort`: the direct
implementation calls BaaS Open API and does not import the task-runner client.
The composition root supplies only environment-resolved base URL and credentials;
this layer never reads deployment configuration.


`L1OpenApiBotDelivery.api_key` accepts either a literal bare token or a synchronous
credential supplier. Construction never calls the supplier; every outbound request
resolves it off the event loop before making HTTP I/O. Lookup failures are not
cached, allowing later requests to recover after credentials are repaired or rotated.
Empty, non-string, non-ASCII or whitespace/control-containing tokens fail before transport,
without echoing their value. Suppliers must raise credential-safe exceptions;
the Avernet DI supplier redacts backend errors. This changes no delivery-port
method signatures and gives this layer no knowledge of any secret backend.

## Request timeouts

`L1OpenApiBotDelivery` defaults to a **60-second** HTTPX timeout for each
connect/read/write/pool phase of an outbound request. An explicit constructor
`timeout` still overrides that default. The shared Product delivery composition
uses this default for Stage dispatch, planner sends, queries and cancellation;
this does not change unrelated HTTP clients, send retry counts or backoff.
It is not an end-to-end interaction deadline, a Bot execution deadline or the
human-feedback waiting window. The dedicated planner's separate
[300-second result-polling wait](../l5_methods/REPLANNING.md#one-planning-conversation-per-collet)
is unchanged.

## Transport failure classification

`L1OpenApiBotDelivery._request` maps every transport failure — direct
`httpx.HTTPError` results and deployment wrappers that re-raise a transport
failure as a non-`httpx` exception — to `OpenApiBotError("BaaS Open-API
transport failed")`, preserving the original `httpx` failure as the cause.
Some deployments patch the HTTP client so a send hook re-raises each transport
failure as its own plain wrapper type; the classification walks the explicit
cause chain, imports no enterprise type, and leaves wrapper exceptions without
an `httpx` cause (and non-transport failures) propagating unchanged. Under such
patches, send retries therefore keep applying to transport failures, and read
callers keep receiving the documented `OpenApiBotError` boundary instead of an
unclassified wrapper escape.

## Send retries and message identity

`L1OpenApiBotDelivery.send_message` makes one initial submission and at most
**three retries** (four attempts total), waiting one second between failed
attempts. An `OpenApiBotError` raised during credential lookup, HTTP submission
or response validation triggers a retry, including HTTP errors, nonzero business
codes and malformed responses. Local argument validation fails before the retry
loop. Cancellation and unexpected non-delivery exceptions propagate immediately.
The last delivery error is re-raised unchanged once attempts are exhausted.

A caller-supplied `message_id` is preserved. When omitted, L1 reserves a fresh
UUID once before the first HTTP request. Every attempt reuses that same key,
message and metadata, relying on BaaS submission idempotency to recover a lost
response without starting another run. Independent send calls still allocate
new keys; this includes Stage executions and bound planner follow-ups. An
unbound planner bootstrap keeps its existing durably reserved key. Session
routing and returned-handle validation are unchanged.

This policy applies to the shared task-dispatch, planner and other L1 message
send consumers. It does not wrap `get_run`, session queries, cancellation,
planner result parsing or polling. A polling error still propagates after one
failed query and never triggers another send. Once all send attempts fail,
Stage delivery remains `unknown`: a later worker invocation must not silently
open another retry cycle with a new key. There is no durable retry scheduler or
new exactly-once guarantee across independent calls or process restarts.

[Send-only boundary tests](../../../../../../../tests/community/core/task/context_collab/l1_interoperate_deliver/test_openapi_bot_send_retries.py)
and [SQL/DI dispatch and planner tests](../../../../../../../tests/community/repository/task/context_collab/product_relational/test_bot_send_retries.py)
cover retry limits, lost acknowledgements, stable message identity, cancellation,
error propagation and unchanged polling behavior without a live BaaS dependency.

## Delivery diagnostics

The [layer-neutral runtime logger](../runtime_logging.py) records every direct
Bot send, query and cancellation boundary. The `L1OpenApiBotDelivery.send_message`
return/failure marker includes `elapsed_ms`, covering credential lookup, HTTP I/O
and response validation. Safe Bot/session/message and Product Collet/rollout/
attempt identifiers are extracted from a bounded allowlist, not arbitrary metadata.
Successes are INFO; exceptions are ERROR with the exact prefix
`CONTEXT_COLLAB_ERROR, `. Cancellation is rethrown and logged separately as INFO.
Request bodies, credentials, provider response bodies and exception text are not
serialized. The legacy L5 logger import remains a compatibility alias; L1 never
imports L5 to obtain diagnostics.

Every failed send attempt, including failures followed by a successful retry,
also emits an ERROR prefixed `CONTEXT_COLLAB_ERROR, ` with its attempt number,
maximum attempts, retry disposition, per-attempt `elapsed_ms`, message/Bot ID
and redacted exception type/site. The public send boundary records total time
including backoff and emits its final error only when the call ultimately fails.
