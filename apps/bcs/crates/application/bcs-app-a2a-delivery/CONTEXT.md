# BCS A2A delivery

`A2aTaskDriver` accepts only `Send` for an ordinary Direct Chat Run with the
`CHAT_GATEWAY` credential. [Routing](../../services/bcs-message-flow/CONTEXT.md#chat-gateway-routing)
checks the requested Bot and configured HTTPS destination. The driver uses
the host's [HTTP peer](../../plugin-api/bcs-a2a-binding-api/src/delivery.rs)
for JSON-RPC and publishes output through Provider event ingestion.

The [delivery core](../../service-api/bcs-service-api/src/core/a2a_delivery.rs)
checks the ChatRun identity and reuses the Bot's saved session mapping when
available. When `[chat_a2a_gateway].context_mode = "caller_provided"` is active
for the session, initial and subsequent Stream/Poll sends supply the local
`session_id` as `message.contextId`. The driver omits `metadata.contextMode`
when it builds the request. The gateway must support caller-provided IDs
without a mode marker. Under the default
`downstream_assigned` mode, [concurrent initial sends](../../services/bcs-message-flow/CONTEXT.md#outbound-a2a-run-correlation)
can reach the gateway before a mapping exists. The first Task binds its ID
and context in one transaction. A standalone Message may omit `contextId`
or establish a context. Before publishing any text, the driver rejects a
supplied ID that is blank, contains control characters, exceeds 256 characters
or differs from the known context. The [conformance tests](tests/conformance_a2a_delivery.rs)
cover submission, projection, recovery, cancellation and terminal publication.

## Distributed Connector

[A2aDistAgentClient](src/dist_agent/mod.rs) implements `DistAgentClientPort`.
Each operation asks the [resolver](../../plugin-api/bcs-a2a-binding-api/src/dist.rs)
for a selected interface, credential and negotiated extensions. The host supplies
an HTTP peer and optional gRPC routes. Custom interfaces use the installed
binding registry. [DirectA2aStores](../../bootstrap/bcs/src/dist_direct_a2a.rs)
requires the host to supply the client port.

Distributed sends omit `acceptedOutputModes` so agents can return files,
structured values and mixed parts. The chat delivery driver retains its
existing text mode. The Connector omits incoming message metadata by default.
Hosts can opt in with `with_message_tag_forwarding()` to forward only `message.metadata.tags`
on starts and replies. A nonempty array of nonblank strings keeps its order and duplicates.
Missing or invalid tags leave the message metadata absent. The [wire tests](tests/dist_agent.rs)
cover streaming and unary sends.

Request-level metadata is separate from message metadata and needs no opt-in.
A gateway host stores the caller's `SendMessageRequest.metadata` in the inline
payload under the top-level key `requestMetadata`, next to `parts` and
`metadata`. The [standalone HTTP gateway](../../adapters/http/bcs-dist-gateway-http/README.md)
stores only the message and does not write this key. A nonempty object becomes the outgoing request's `metadata`
unchanged, nested values included, on starts, replies and resends, streaming
and unary. A missing or empty value leaves the request without `metadata`.
A value that is not an object rejects the send as `request_invalid` before any
call. The Connector does not check key names; rules about names belong to the
A2A client that sends the request. Every key, including `bcn` and `bcn_*`, is
therefore supplied by the caller: none carries verified identity or grants
permission. The Connector does not log the content or put it in error codes. See the [request metadata tests](tests/support/dist_request_metadata.rs).

The caller context travels the same way. A gateway host stores it in the
inline payload under the top-level key `caller`, a JSON object such as
`{"userId": "...", "agentId": "..."}`, next to `parts`, `metadata` and the
stored request-level metadata above. A nonempty object is written unchanged
to the outgoing request's `metadata.bcn_caller`, together with those
request-level fields, on starts, replies and resends, streaming and unary.
The top-level `caller` replaces a `bcn_caller` key among those fields. With
`caller` missing or empty, the request is as it is with those fields alone,
and a `bcn_caller` key among them passes through like any other key. A
`caller` that is not an object, `null` included, rejects the send as
`request_invalid` before any call. The caller context is supplied by the
client and passed on as received. BCS does not verify it, so `bcn_caller`
proves no identity and an agent must not use it for permission decisions. The
Connector does not log it or put it in error codes. Only this distributed
client reads `caller`. No code in this repository writes it: the standalone
HTTP gateway stores only the message, and the chat delivery driver does not
build its requests from this payload. See the [caller context tests](tests/support/dist_caller_context.rs).

Start and input use the stable request ID as the message ID. An unbound Start
omits `contextId`. Input carries the stored Task ID and any known context.
The client returns context separately on the Task reference or direct Message
result. The [Connector](../../services/bcs-dist-connector/README.md#downstream-contexts)
owns binding and validation. A later status with a newly observed context and
no other content still reaches the holder. The client keeps context IDs out
of mapped messages and snapshots, and logs only ID presence for downstream
Tasks and contexts. See [context tests](tests/support/dist_context.rs).
Both a successful `CancelTask` and a `GetTask` following a not-cancelable
response return the agent's actual Task reference to the holder. It uses
that reference to validate the cancellation and learn any missing context.

A unary response or first stream event identifies
the Task or completes the call with a direct Message. The first-event budget is
120 seconds. Only a proven pre-send failure yields `NotSent`. An explicit initial
refusal yields `Rejected`. A first-frame error, empty stream or timeout leaves
the outcome unknown. The Connector owns resubmission and takeover. The adapter
does no database I/O and makes one call per operation, with one follow-up query
for a typed non-cancelable Task.

`with_outbound_observer` lets a host collect individual transport intervals from
[participating bindings](../../auxiliary/bcs-a2a-client-support/CONTEXT.md#distributed-outbound-observation).
Each call gets its own scope, including a follow-up query after cancellation.
The adapter captures that scope at dispatch and keeps it through stream EOF,
failure or drop. The first-event deadline marks the scope before dropping the
pending operation. A first-result log is independent of transport completion.
Other bindings can ignore the scope without changing their delivery contract.

The [client contract](tests/conformance_dist_agent_client.rs) and
[loopback tests](tests/dist_agent.rs) cover classification, continuation,
stream recovery, cancellation and negotiated tool events.

An unspecified update does not establish progress. A task read without a
state is inconclusive, so the Connector keeps any existing wait or pending
reply for a later read. The [event mapper](src/dist_agent/events.rs) serializes one public A2A frame
per event. `Task`, `StatusUpdate`, `ArtifactUpdate` and standalone `Message`
retain their distinct protocol keys. Route IDs are detached from message bodies.
Task history stays outside the event. Polls and recovery return the same Task
frame as streaming, including negotiated tool records in `status.message`.

Distributed Direct A2A supports [Tools v2](../../../../../docs/specs/a2a/extensions/tools/v2.md)
only. Optional v1 declarations are ignored. A required v1 declaration fails
YAML validation or prevents dispatch through a dynamic resolver. An unsolicited
v1 tool record cannot supply progress or an answer. A terminal Task still
delivers its state and artifacts. See [negotiation tests](tests/support/dist_tools.rs).

The Connector applies the existing per-stream Thinking byte budget before
admission. A truncated segment gets an end only if a delta was forwarded.

The [Direct A2A runner](../../services/bcs-direct-a2a-runner/CONTEXT.md#protocol-projection)
receives the original parts, status metadata and artifact identity. A frozen
HITL request policy accompanies remote task references. Custom clients are
cached for up to 128 distinct route, credential and extension combinations.
Hosts confirm extensions on every RPC and validate structured replies.

## Delivery guarantees

Each first response has a 15-second budget within the Run deadline. Negotiated
deduplication permits one additional attempt with the same `messageId`.
An uncertain inline submission fails the ChatRun and reports the unconfirmed
remote result. Managed delivery records `unknown`. Neither switches transport.

Cancellation requires the original Run, current validated gateway for the Bot
and exact Task ID. The driver checks the Task ID and context on the response.
A confirmed cancellation is idempotent. A typed non-cancelable Task triggers
one query within the same deadline to distinguish a terminal race from an
unconfirmed cancellation.

The driver tracks each Artifact independently. It commits text projection
only after successful ingestion. At most three queries resolve unspecified
Task states. Stream recovery permits three consecutive failed rounds within
the Run deadline. A successfully ingested resumed event resets the count.
Terminal notification retries use the same payload up to three times, 250 ms
apart. Exhaustion reports lost tracking to the queue. ChatRun and managed
delivery own durable lifecycle state. Live streams belong to the process.

## Non-streaming tracking and authentication

A validated Card with streaming absent/false selects Poll; true selects Stream.
Poll uses SendMessage with returnImmediately=true, then GetTask at one-second
intervals. Each query is bounded by 15 seconds and the remaining run deadline;
three consecutive query failures stop tracking and invoke existing exact-task
cleanup. Successfully applied snapshots reset this counter. Poll never invokes
SubscribeToTask or SendStreamingMessage. Message replies finish directly; Task
snapshots share prefix-preserving text projection and real taskId cancellation.
Optional tool/Structured Input extensions are not negotiated in Poll mode;
required stream-only extensions fail Card validation. INPUT_REQUIRED and
AUTH_REQUIRED are unsupported waits and follow failure/cancellation handling.

For the chat gateway, the driver marks every HTTP operation from the frozen
credential kind and supplies only the gateway Bearer. Application identity
stays off this route, including during recovery and cancellation.
Initial Stream and Poll requests carry nonempty `chat.send` tags in
`message.metadata.tags`. The live driver keeps the request digest for replay
checks while the Run is active. The digest includes the same ordered tags,
including duplicates. Untagged submissions and other routes keep their existing
parts-only digest. The [gateway tests](tests/support/chat_gateway.rs) cover
the request, retries, recovery, cancellation and target validation.
