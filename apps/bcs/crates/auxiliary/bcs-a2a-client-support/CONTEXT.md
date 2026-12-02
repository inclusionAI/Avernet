# A2A client support

[Card selection](src/card.rs) validates declarations in AgentCard order.
[YamlAgentResolver](src/yaml_registry.rs) loads the distributed registry,
validates all entries against installed bindings and configured routes, and
reads optional Bearer values from the host environment. It negotiates message
deduplication and streaming tool extensions before providing the selected
interface to the [delivery application](../../application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector).
Loading a registry requires no network client.

Wire adapters use `HttpCallHeaders` to validate static headers before Run reservation and to resolve application identity for the exact, approved request origin at send time. The caller supplies the selected provider and redacted Bearer through the [binding contract](../../plugin-api/bcs-a2a-binding-api/src/delivery.rs). Adapters own DNS checks, redirects and network I/O.

## HTTP+JSON / JSON-RPC client digest log

By default, `digest` emits one 22-column positional CSV record per outbound `HTTP+JSON` or `JSONRPC` call (`SendMessage`, `SendStreamingMessage`, `GetTask`, `CancelTask`, `SubscribeToTask`) to tracing target `bcs_a2a_http_client_digest`, routed to the dedicated raw `a2a-http-client-digest.log` output. Columns 2–3 carry `trace_id` and `span_id` from `bcs-tracing-api` `LogCorrelation` (matching the outbound traced HTTP call when a network tracer is installed, falling back to current log correlation or empty when absent). Streaming calls record one final line upon EOF, error, or drop (including `ttfb_ms`, total `duration_ms`, and `stream_events`). Dropping after at least one valid event records success (`00`/`Y`), while dropping before any event records cancellation (`07`/`N`). URL credentials, queries, raw task IDs in REST paths, and untrusted remote diagnostic text are excluded from digest fields.

An adapter that owns structured reporting can call [DigestGuard::finish_structured](src/digest.rs)
once on every completion path, including cancellation. It receives the same HTTP
measurements and suppresses CSV emission. Missing headers leave status and header
latency absent. A second finish returns no measurement.

## Distributed outbound observation

The [distributed client](../../application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector)
scopes an [OutboundContext](src/outbound.rs) to each operation. An adapter can
retain it through stream completion to correlate the agent, optional outbound
request ID, validated upstream trace, update mode and the caller's dispatch
ID and cell when available. It reports the monotonic
start and end of an actual transport call and optional request and response
byte counts to the configured observer once. Resolution and validation alone
produce no interval. `ResponseProgress` inspects typed replies without retaining
content. Working status messages and tool progress do not count as reply content.

The [group client](src/group_client.rs) encodes six group HTTP+JSON operations with per-call caller negotiation. It has no network implementation: the caller binds a selected interface to a host-supplied `GroupHttpPeer`. The host owns URL policy, credentials, transport, response limits, SSE and typed error decoding. Ordinary Bot delivery is unchanged.
