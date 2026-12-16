# BCS A2A delivery

`A2aTaskDriver` implements `BotDeliveryPort` and `InteractionProviderPort` for monolithic BCS. It accepts `chat.send` from a registered local Run, negotiates extensions from the selected AgentCard interface, and publishes remote Task or Message output through provider-event ingestion. Each active Run owns its stream or polling loop and its bounded input-resolution channel. Text projection tracks each Artifact independently through reconnects and tool events.

The application calls [A2aDeliveryCoreService](../../service-api/bcs-service-api/src/core/a2a_delivery.rs) to reserve a Run, bind the remote Task, and commit its terminal state before publishing a lane-releasing event. Scoped cancellation and recovery use the frozen route and the durable Task identity. Structured Input uses the interaction and budget services to publish requests, suspend execution charging and verify decisions. The Bot/Session queue serializes submissions, and live stream ownership lasts for the lifetime of one BCS process.

HTTP+JSON and JSON-RPC use the host's [HTTP peer contract](../../plugin-api/bcs-a2a-binding-api/src/delivery.rs). The host supplies its SDK implementation, request security and diagnostics. Without an installed peer, these bindings report unavailable. gRPC uses the injected mesh routes, and custom bindings consult the installed binding registry. Each client resolves the current credential for the frozen provider and credential kind.

The [delivery conformance tests](tests/conformance_a2a_delivery.rs) exercise submission, projection, recovery, cancellation and terminal publication through the application entry point. The [Structured Input tests](tests/structured_delivery.rs) cover confirmed receipts and exact cleanup on failure.

## Distributed Connector

[A2aDistAgentClient](src/dist_agent/mod.rs) implements `DistAgentClientPort`.
Each operation asks the [resolver](../../plugin-api/bcs-a2a-binding-api/src/dist.rs)
for a selected interface, credential and negotiated extensions. The host supplies
an HTTP peer and optional gRPC routes. Custom interfaces use the installed
binding registry. [DirectA2aStores](../../bootstrap/bcs/src/dist_direct_a2a.rs)
requires the host to supply the client port.

The Connector omits incoming message metadata by default.
Hosts can opt in with `with_message_tag_forwarding()` to forward only `message.metadata.tags`
on starts and replies. A nonempty array of nonblank strings keeps its order and duplicates.
Missing or invalid tags leave the message metadata absent. The [wire tests](tests/dist_agent.rs)
cover streaming and unary sends.

Start and input use the stable request ID as the message ID. Input also carries
the stored Task ID and context. A unary response or first stream event identifies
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

The [event mapper](src/dist_agent/events.rs) extracts negotiated tool
observations from status messages before forwarding the actual task state.
This applies to streamed updates, whole Tasks and `GetTask` recovery. Queries
return the observations separately in `QueryOutcome::Found` so the Connector
can report each `Tool` before admitting the terminal event. A marked tool
message never supplies answer text or a second output artifact. Ordinary
status messages and authoritative task artifacts retain their existing roles.

## Delivery guarantees

A complete protocol rejection of an initial submission fails the Run. A lost response leaves the outcome uncertain. Retrying requires a negotiated idempotent submission. Query and continuation failures retain the frozen Task identity.

Repeated exact cancellation of a durably Canceled Run reuses that confirmed
outcome after scope checks and performs no RPC. Completed/Failed work returns no
aborted Run. A typed TASK_NOT_CANCELABLE response triggers one exact GetTask,
within the same cancellation deadline, to distinguish a terminal race from an
unconfirmed cancellation. Completion is never relabeled Canceled and cancellation
does not synthesize Final without the driver's authoritative text calibration.

An unspecified Task state queries the exact Task before cancellation. A queried
known state resumes normal projection with the already-ingested prefix committed,
so calibration cannot replay text. At most three such state queries are allowed
per live projection/Run; repeated unspecified frames cannot trigger unbounded
network or credential-store reads. Normal text tokens add none. This is separate
from the bounded disconnect/subscription recovery budget and has no DB cursor.

Disconnect recovery allows three consecutive failed recovery rounds, within the
Run deadline. Only a validated, successfully ingested event from the resumed
stream resets the count; HTTP subscribe success or GetTask success alone does
not reset it. Repeated healthy disconnections therefore do not consume a single
lifetime quota. Confirmed cleanup terminals also mark the local transport Terminal
only after their error terminal is accepted by event ingestion.

Every lane-releasing Final/Error/Aborted is preceded by a successful terminal
correlation CAS, including standalone Message completion. Ingestion may release
the managed lane before its callback returns; the next Send must already see
the old correlation as terminal. A failed CAS publishes no terminal.

After that commit, a failed terminal notification gets at most three ingestion
attempts, 250ms apart, with identical Run/scope/payload. This relies on managed
ingestion's durable terminal guard; it does not replay text, repeat the CAS,
resubmit a remote request or cancel a known terminal Task. Exhaustion preserves
the confirmed remote terminal, attempts the existing scoped tracking-lost
transition for the managed delivery, propagates failure and does not mark the
local transport Terminal. The phase-one queue remains conservative when local
publication cannot be confirmed. There is no restart outbox/replay claim.

The normal terminal path retains its existing one correlation CAS and one
ingestion call; no token-path database work is added. Failure adds at most two
calls to the existing terminal ingestion pipeline and one tracking-lost
transition/invalidation. Each pipeline call retains its own storage retry policy;
this does not bound those internal retries or claim one call equals one SQL.
No additional correlation writes, queue scans or remote RPCs occur on notification
retry. The queued public HTTP story and SQL-backed delivery conformance tests
cover the handoff ordering and persistence/ingestion failures.

Phase one requires a single BCS instance and an enabled, serialized Bot/Session
queue. The active-scope read plus Run insert is not a cross-instance atomic
admission primitive; direct parallel sends are outside that deployment contract.
Unknown outcomes keep the scope blocked without deadline-based auto-expiry.
Restart does not automatically recreate stream owners. Existing exact cancellation
can confirm a known Task's terminal outcome; unknown Task IDs or unconfirmed
outcomes have no dedicated manual-unlock endpoint in phase one.

Text projection tracks each Artifact independently across BCS tool boundaries.
Projection updates must be committed only after event ingestion succeeds.

Each live Run owns a bounded resolution channel (64 entries) and its frozen
target. The ingestion/interaction service references are weak to avoid cycles.
The driver publishes cards only after deadline/context/correlation persistence,
drops the transport stream on input wait, retains its projection and logical slot, and
does no polling or resubscription until resolution/cancel/expiry. Expiry and
unconfirmed acceptance fail closed and cancel the original Task. Every callback
and response is checked against canonical local scope and frozen Task/context.

Partial decisions keep the original wait budget; the final decision restores
execution charging before standard SendMessage(returnImmediately=true). A Task
receipt must confirm the exact request/tool/decision. On success the existing
interaction service closes that decision's card with receipt=accepted before
terminal calibration can invalidate it. This is receipt, not execution success.
After the final receipt, bounded query/subscription recovery resumes the same
projection; transient subscription failure does not resubmit the decision.

Budget/pending snapshots use the existing Run JSON/CAS, with backward-compatible
absent fields on older records and no migration rewrite. Budget transitions
add managed CAS and bounded cache updates at pause/resume, never per token.
One continuation can perform at most three receipt queries (four checks including
its response), followed by the existing three-attempt stream recovery. Pending
updates write correlation once per confirmed human patch, not per token.

A2A association contract: explicit-column run bindings can share one remote Task
within a trusted scope. Repository CAS returns the committed projection and
fences both run and shared Task revisions. Pending input is Task-owned; budgets
and local states remain run-owned. Run-scoped cancellation rejects a shared Task
with another active binding. See docs/specs/a2a/task-bindings-v1.md.


Standalone A2A Message responses preserve an optional nonempty `contextId`.
BCS validates it against the submitted context before publishing text, retains
an existing context when the response omits it, and atomically saves a newly
established context with the Completed run before publishing Final. Taskless
runs keep `remote_task_id` and `task_version` absent. The existing
`request_context_id` column stores this identity; no schema change is needed.
The terminal transaction adds at most one scoped context upsert, with no
per-token writes or additional recovery scan. A failed binding CAS rolls back
the context upsert as well. Contexts remain isolated by the full Bot/Session,
Provider/interface and route scope.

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

The run freezes Provider Bearer, chat gateway Bearer or explicit anonymous
mode. Anonymous HTTP/gRPC clients do not look up or transmit Provider credentials.
Authentication errors never switch a run to anonymous or change its binding.

For the chat gateway, the driver marks every HTTP operation from the frozen
credential kind and supplies only the gateway Bearer. Application identity
stays off this route, including during recovery and cancellation.
Initial Stream and Poll requests carry nonempty `chat.send` tags in
`message.metadata.tags`. The submission digest includes the same ordered tags,
including duplicates. Untagged submissions and other routes keep their existing
parts-only digest. The [gateway tests](tests/support/chat_gateway.rs) cover
the request, retries, recovery, cancellation and legacy compatibility.

Pre-release named chat can carry a request-scoped test `user_id`. The adapter
checks the caller, stable target, full configured HTTP or HTTPS endpoint, and
JSON-RPC streaming binding. The outbound URL policy and redirect blocking apply
to this request. The initial Send uses a sensitive user header and requires
application identity on a Card without a Bearer scheme. The user ID is kept in memory for the initial submission. Follow-up Task operations use the ordinary client.
