# A2A client support

[Card selection](src/card.rs) validates declarations in AgentCard order.
[YamlAgentResolver](src/yaml_registry.rs) loads the distributed registry,
validates all entries against installed bindings and configured routes, and
reads optional Bearer values from the host environment. It negotiates message
deduplication and streaming tool extensions before providing the selected
interface to the [delivery application](../../application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector).
Loading a registry requires no network client.

Wire adapters use `HttpCallHeaders` to validate static headers before Run reservation and to resolve application identity for the exact, approved request origin at send time. The caller supplies the selected provider, redacted Bearer and scoped test-user selection through the [binding contract](../../plugin-api/bcs-a2a-binding-api/src/delivery.rs). Adapters own DNS checks, redirects and network I/O.

The scoped diagnostics keep the `bcs_a2a_http::delivery` and `bcs_a2a_http::test_response` tracing targets so existing module filters still select them.

For this scoped submission, `a2a.test_response` records HTTP status, media
type, observed byte count and body state. Complete bodies up to 512 bytes,
including chunked bodies, can supply allowlisted JSON error fields. The log
redacts values echoing sensitive request headers and reports only metadata for unstructured or incomplete bodies.

## HTTP+JSON / JSON-RPC client digest log

`digest` emits one 22-column positional CSV record per outbound `HTTP+JSON` or `JSONRPC` call (`SendMessage`, `SendStreamingMessage`, `GetTask`, `CancelTask`, `SubscribeToTask`) to tracing target `bcs_a2a_http_client_digest`, routed to the dedicated raw `a2a-http-client-digest.log` output. Columns 2–3 carry `trace_id` and `span_id` from `bcs-tracing-api` `LogCorrelation` (matching the outbound traced HTTP call when a network tracer is installed, falling back to current log correlation or empty when absent). Streaming calls record one final line upon EOF, error, or drop (including `ttfb_ms`, total `duration_ms`, and `stream_events`); dropping after at least one valid event records success (`00`/`Y`), while dropping before any event records cancellation (`07`/`N`). URL credentials, queries, raw task IDs in REST paths, and untrusted remote diagnostic text are excluded from digest fields.
