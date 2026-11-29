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
