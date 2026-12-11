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

REST clients retain default headers in `ClientWithDefaults`, outside the
underlying reqwest transport. They are merged before tracing, so stale trace
aliases and absent baggage cannot return at send time. Card fetch stays untraced;
DNS pinning, TLS, credentials and redirect policy are unchanged. The binding
exposes its five explicit BCS operations; its previous unused SDK `Deref` escape
hatch is removed so calls cannot silently bypass the controlled header path.
`bind_rest_client` accepts the wrapper (or a default-free reqwest client).

The Connector uses its own registered-agent resolver, supported binding registry,
and Task lifecycle. Hosts can install an [HTTP binding factory](src/dist_agent/http.rs)
for HTTP+JSON and JSONRPC. Each operation receives the selected interface, its
guarded transport with credential headers, tracing and the HTTP digest. The
default `A2aDistAgentClient` constructor selects the built-in HTTP bindings.
The [Singlebox host](../../bootstrap/bcs/tests/worker_runtime/direct.rs) explicitly
supplies this client to the [public Connector bootstrap](../../bootstrap/bcs/src/dist_direct_a2a.rs).
Both paths [record HTTP status and transport failures](src/http_client.rs)
and feed the same [Connector event mapper](src/dist_agent/events.rs). The
[Connector conformance tests](tests/conformance_dist_agent_client.rs) exercise the public client.

## HTTP+JSON / JSON-RPC client digest log

`digest` emits one 22-column positional CSV record per outbound `HTTP+JSON` or `JSONRPC` call (`SendMessage`, `SendStreamingMessage`, `GetTask`, `CancelTask`, `SubscribeToTask`) to tracing target `bcs_a2a_http_client_digest`, routed to the dedicated raw `a2a-http-client-digest.log` output. Columns 2–3 carry `trace_id` and `span_id` from `bcs-tracing-api` `LogCorrelation` (matching the outbound traced HTTP call when a network tracer is installed, falling back to current log correlation or empty when absent). Streaming calls record one final line upon EOF, error, or drop (including `ttfb_ms`, total `duration_ms`, and `stream_events`); dropping after at least one valid event records success (`00`/`Y`), while dropping before any event records cancellation (`07`/`N`). URL credentials, queries, raw task IDs in REST paths, and untrusted remote diagnostic text are excluded from digest fields.
