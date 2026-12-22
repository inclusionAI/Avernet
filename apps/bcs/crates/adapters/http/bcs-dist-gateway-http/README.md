# Distributed Gateway HTTP observations

The [HTTP adapter](src/lib.rs) owns JSON-RPC handling and SSE framing.
The caller supplies authentication, a `DistGatewayService` or the shared
[Cell dispatcher](../../../services/bcs-cell-runtime/README.md), and optionally
a request-scoped [GatewayObserver](src/observation.rs) in the request extensions.
Existing routers and `CellForwarder::forward_a2a` require no changes.
Without an observer the adapter invokes no callback. A host can use
`forward_a2a_observed` for an additional inbound protocol.

The distributed Gateway recognizes `ListTasks` for protocol errors and
observations. A valid authenticated request returns JSON-RPC error `-32004`
(`UnsupportedOperation`) before Cell routing, forwarding or a service call.
Use the admitted Task ID for `GetTask` or `SubscribeToTask`. The former
`default_page_size` and `max_page` configuration fields have been removed.

The standalone HTTP routers have no external session directory before Cell
routing. They reject `params.metadata.contextMode` with `-32602` on sends,
task reads, subscriptions and cancellations. Message metadata remains part of
the message. Tasks created through a configured ingress can still be reached
by Task ID. For each response or SSE stream, the adapter calls
[`DistGatewayService::public_context_id`](../../../service-api/bcs-service-api/src/application/dist_gateway.rs)
once to obtain the context from the frozen session. In the store-backed Gateway
this adds one spec read, observed as `GatewayOperation::Get`. Every frame uses
the resolved context, including interaction prompts and artifact updates.
Task IDs and resume cursors retain the internal SID. See the [HTTP tests](tests/a2a/external_session.rs).

The callback runs synchronously. Keep it short and avoid blocking or recording
untrusted IDs and error details verbatim. A callback unwind is isolated from
the protocol result. No hook controls authentication, routing or retries.

The [output adapter](../../output/bcs-dist-a2a-output/README.md) supplies
`artifact`, `append` and `last_chunk` for each update. The two flags are required
booleans. SSE exposes `append` and `lastChunk` unchanged. An invalid update ends
the subscription with a JSON-RPC error and no cursor for the rejected batch.

* Method and identity events use the existing parsed request and admission
  receipt. `Other` groups unrecognized method names.
* `Routing` precedes dispatcher resolution. `Local`, `Remote` or `Unavailable`
  reports the decision. A lost lease also reports `Unavailable`.
* Service events surround the application call. The subscription call returns
  before its stream is consumed. RPC errors can accompany HTTP 200.
* `StreamOpened` precedes [SSE delivery](src/stream.rs). Each emitted business
  frame reports whether it carries reply content. Errors and keep-alive
  comments produce no `Frame`. `LiveOutput` uses the supplied live read time
  and excludes events without it.
* `ForwardStarted` precedes [sending](src/cell_proxy.rs) to the owning zone.
  `ForwardHeaders` reports the remote status. `ForwardError` covers transport
  failures, including those while polling the body. The host owns final
  completion, cancellation and byte accounting for its response. Transparent
  forwarding preserves the body without decoding it for observations.

See [callback tests](tests/a2a/observation.rs) and
[Cell forwarding tests](tests/cell_failover/gateway.rs).
