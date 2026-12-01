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
