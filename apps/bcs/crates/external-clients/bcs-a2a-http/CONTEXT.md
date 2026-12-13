# A2A wire adapters

The distributed Connector selects the built-in HTTP+JSON or JSON-RPC client. AgentCard fetch and gRPC mesh routes are also provided here. The monolithic [task driver](../../application/bcs-app-a2a-delivery/CONTEXT.md) accepts a host-supplied HTTP peer. Only the `e2e-http` test host installs these HTTP clients into that driver.

The [Connector client](src/dist_agent/mod.rs) omits incoming message metadata by default.
Hosts can opt in with `with_message_tag_forwarding()` to forward only `message.metadata.tags`
on starts and replies. A nonempty array of nonblank strings keeps its order and duplicates.
Missing or invalid tags leave the message metadata absent. The [wire tests](tests/dist_agent.rs)
cover streaming and unary sends.

## gRPC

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

## HTTP and AgentCard

REST clients retain default headers in `ClientWithDefaults`, outside the
underlying reqwest transport. They are merged before tracing, so stale trace
aliases and absent baggage cannot return at send time. Card fetch stays untraced;
DNS pinning, TLS, credentials and redirect policy are unchanged. The binding
exposes its five explicit BCS operations; its previous unused SDK `Deref` escape
hatch is removed so calls cannot silently bypass the controlled header path.

`HttpA2aCardFetcher` validates the public Card and pins its destination under the configured DNS/IP policy. Card requests exclude redirects, proxies and credentials.

The pinned Rust SDK subscription binding is overridden with canonical POST and
opaque Task-ID path encoding; SDK request/event types remain the wire authority.

Task query, cancel and subscribe error decoding accepts nested ProtoJSON
error.details and the pinned SDK's flat details shape. Typed ErrorInfo reasons
preserve protocol distinctions; arbitrary text or HTTP status alone does not
invent a Task error. Error bodies are bounded and excluded from error strings.

## JSON-RPC 1.0 binding

`jsonrpc` implements SendMessage, SendStreamingMessage, GetTask, CancelTask and
SubscribeToTask on the selected endpoint. Requests use the pinned SDK models,
PascalCase method names, A2A-Version and negotiated extension headers. Responses
must match JSON-RPC 2.0 and request ID; errors retain numeric codes and typed data,
not remote diagnostics. The shared bounded SSE decoder unwraps each RPC response
before passing events to the caller.

The [shared request helpers](../../auxiliary/bcs-a2a-client-support/CONTEXT.md) provide the HTTP digest and scoped test-response diagnostics.
