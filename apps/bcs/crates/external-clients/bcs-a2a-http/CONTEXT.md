# A2A Card discovery and distributed Connector client

This crate fetches and validates registered AgentCards and provides transport
bindings for the distributed Connector. For group and CLI chat delivery, BotCore
selects the target and the host-installed SDK adapter sends the request. The
SDK receives the recipient's routing tags in request-level `metadata.to_bot_tags`.
See the [BotCore routing contract](../../services/bcs-bot/CONTEXT.md#a2a-card-core)
and the [scene rollout configuration](../../adapters/http/bcs-http/CONTEXT.md#chat-a2a-gray-policy).

The standard gRPC binding (`grpc_client`) uses the same pinned SDK models and
protobuf conversion library. Composition supplies a policy-checked channel and
trusted MOSN routing metadata; this low-level binding does not discover a target,
select endpoints, retry submissions, or cancel Tasks when a stream is dropped.
Its five operations declare gRPC invocation shape to `bcs-tracing-api`, preserving
original status codes. Unary calls complete at response readiness; server streams
retain their observation owner through terminal status or cancellation/drop.
The [loopback tracing tests](tests/grpc_tracing.rs) exercise all five operations
against a real gRPC peer: propagation replacement, routing/auth metadata, tenant,
response models, raw failure status and exactly-once stream-terminal completion,
including errors after headers and a stream dropped outside the original scope.
Its five operations preserve task/event models and bounded typed ErrorInfo while
excluding peer diagnostics. Bootstrap optionally injects validated `GrpcMeshConfig` into Card selection and
delivery. Only explicitly configured Card interfaces can select gRPC; the channel
dials a literal loopback MOSN endpoint and never falls back to direct dialing or
REST. Frozen route fingerprints partition contexts and reject retargeting old
Tasks. HTTP scopes omit that field to preserve existing context-key hashes.

HTTP+JSON and JSON-RPC protocol codecs are not shipped in this open-source crate;
hosts supply an [HTTP binding factory](src/dist_agent/http.rs) (for example backed
by an internal A2A SDK). Each operation receives the selected interface, its
SSRF-guarded `ClientWithDefaults` transport with credential headers, tracing and
the HTTP digest guard. Card fetch stays untraced; DNS pinning, TLS, credentials
and redirect policy are unchanged.

The Connector uses its own registered-agent resolver, supported binding registry,
and Task lifecycle. If an HTTP+JSON or JSONRPC target is resolved without a
host-supplied HTTP binding factory, `A2aDistAgentClient` rejects the send as
`NotSent` (`http_binding_not_configured`) instead of falling back to a built-in
HTTP client. The [Singlebox host](../../bootstrap/bcs/tests/worker_runtime/direct.rs)
and [Connector conformance tests](tests/conformance_dist_agent_client.rs) inject a
test-only HTTP binding factory into `A2aDistAgentClient`, feeding the same
[HTTP call digest/transport boundary](src/dist_agent/http.rs) and
[Connector event mapper](src/dist_agent/events.rs).

## HTTP+JSON / JSON-RPC client digest log

`digest` emits one 22-column positional CSV record per outbound `HTTP+JSON` or `JSONRPC` call (`SendMessage`, `SendStreamingMessage`, `GetTask`, `CancelTask`, `SubscribeToTask`) to tracing target `bcs_a2a_http_client_digest`, routed to the dedicated raw `a2a-http-client-digest.log` output. Columns 2–3 carry `trace_id` and `span_id` from `bcs-tracing-api` `LogCorrelation` (matching the outbound traced HTTP call when a network tracer is installed, falling back to current log correlation or empty when absent). Streaming calls record one final line upon EOF, error, or drop (including `ttfb_ms`, total `duration_ms`, and `stream_events`); dropping after at least one valid event records success (`00`/`Y`), while dropping before any event records cancellation (`07`/`N`). URL credentials, queries, raw task IDs in REST paths, and untrusted remote diagnostic text are excluded from digest fields.
