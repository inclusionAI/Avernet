# bcs-message-flow Context

System admission shares Group runtime preparation and Bot/session lanes. A weak
composition-bound SystemMessageQueueService lets the dispatcher persist its whole
event before Driver dispatch. Public/Skip copies share a source; personalized
initialization remains private. Explicit required_context survives TTL/count
limits and must fit fully in the shared history byte budget. Joint Group/System
disable retains context for the next Send, using exact scoped drain admission;
it does not turn queued initialization into a native inject call.

Queued Provider routing snapshots are opt-in non-sensitive headers, bounded and
normalized by the shared config contract. Admission rejects only unsupported
Provider recipients, without retaining rejected values or bypassing the queue.
Send-start and scoped abort retain the original route; empty and named routes
cannot share an ambiguous scope abort. Inject does not overwrite its carrier's
route. Header metadata is excluded from protocol/model and public status views.

Queued group preparation captures versioned routing intent without copying
message text, attachments or credentials into deliveries. It rebuilds protocol
frames from canonical messages, reapplies current session membership and
outbound policy, pins WebSocket connection identity and retains the original
downstream session key. Per-attempt request aliases do not replace engine run
identities. Accepted engine identities are persisted before cache projections.
Queued Worker TaskDispatch Provider abort uses the Provider's Bot/Session scope only when the
original Provider route still resolves, the active-run index contains exactly
the target run, and the managed lane contains no other active Send. Otherwise
abort remains unconfirmed; the scheduler must not claim that the Worker stopped.


One-shot StateMachine chat results enter MessageFlowService with immutable
producer facts. Group queue admission owns the message/delivery transaction;
legacy delivery persists the same StateMachine/Public string, Run and original
time before sending. Conflict, rejection, empty admission and legacy failure
propagate before publication acknowledgement. Queue payload reconstruction reads
these strings both as Send sources and bound Inject context. Fully managed
replays reuse durable deliveries; mixed replays fail as ambiguous because legacy
recipients have no durable delivery ledger. After a definite admission rejection
the publisher checks the primary for a prior publication under the original
producer key. Only confirmed absence permits a failure notification. A lost
commit acknowledgement, a prior result or a failed check preserves uncertainty.

Failed and explicitly aborted Chat Runs use a separate server-only creator Send.
The collaboration checkpoint fixes the delivery path before handoff. Managed
replays verify the unique original message and Send, including body, audience,
target and delivery state. A previously selected queue path can drain after
policy disable, subject to current capacity, pause and scheduler health.
Direct calls respect pending work and never retry transport uncertainty.
They pin an available WebSocket identity across authorization and submission.
Proven non-enqueue releases the unsent context and returns Deferred for the
existing checkpoint to retry. A failed pin never falls back to a new socket.
Providers and legacy transports without connection identities keep `deliver`.
Both paths require an active Group, a running Chat and exact Bot membership in
the Group and Session. Each authorization reads the uncached Group snapshot
to reject a removed or muted Bot even when the display cache still lists it.
The queue repeats authorization at preparation and immediately before I/O.
The private Send carries only the canonical result text. Admission and
rebinding leave Inject history and images for the next ordinary Send. For
older queued results with existing bindings, preparation skips those bodies
and StartSend atomically releases the bindings or moves them to a queued
ordinary successor. A legacy private Send requeued as definitely unsent retains
its frozen limits but drops any selected history. Other retries must match
their frozen selection exactly.
The private source has no public message event, Inject,
display companion, delivery preview, IM hint or failure broadcast. Legacy
Provider transcript projection removes the State Machine envelope from history.
Roll out all readers and dispatchers before enabling the terminal producer.

## Provides

The shared human-mention notify helper owns the per-Group external-notify
policy decision. Callers (group_send, web_send, bot-event relay) invoke it only
after the message is persisted; the helper performs one uncached authoritative
`GroupCoreService::read_human_notify_policy` read per candidate notification —
it never caches the mode and never trusts request-time copies. The read is
fail-closed: an unavailable or failed policy read logs and skips the external
notification without failing the message flow, while mode/driver comparison is
synchronous and injects no extra await after admission.

IM queue hints are best-effort and appear only after ten seconds of continued
Queued state. The Channel `/cacel` command (with `/cancel` compatibility alias)
cancels the authenticated Human's newest still-unsent IM message in the current
Session; it never turns a queue cancellation into an abort of running work.
`/abort` continues through the canonical Bot/session chat-abort path.

The queue runtime treats a complete `BotDeliveryResult { delivered: false }`
as terminal Failed, releases the Bot/session lane and never retries it. Only an
explicit DeliveryNotSent result can consume the safe-retry budget. Transport
errors without a complete downstream result remain Unknown, and late callbacks
cannot reopen the terminal delivery.

Each scheduler/master epoch allows a bounded startup grace for WebSocket Bots
to reconnect. A private StateMachine `run_result` also gets 15 seconds from
durable Send admission for its creator to reconnect before the first attempt.
The two windows overlap. Queue expiry still applies. The original Send stays
queued with reason `bot_offline` and takes no active slot. Preparation runs
again against the current connection and authorization on reconnect.
An eligible head still offline after the applicable windows fails before send
and releases its bound context. For the first pinned private Send, a lost
connection before registration or proven local non-enqueue permits one
reattempt after durable backoff, even without a general safe-retry policy.
The scheduler supplies the cutoff on `DefinitelyNotSent` only for this
retryable `state_machine_send_not_enqueued` proof. Matching public Send frames
retain ordinary rejection even with generic retries enabled. The service checks the original attempt,
request and cutoff under the Bot lock. The queued row keeps its run deadline,
discards the old pin and expires at the earliest of admission plus 15 seconds,
the original queue TTL and the run deadline. Preparation checks the original
creator, session and fresh WebSocket identity again. No Provider fallback,
ordinary rejection, timeout or uncertain send authorizes this retry.

LiveDeliveryPolicy reconciles newer durable versions under the management snapshot
write lock. Bootstrap invokes this every five seconds on the master to observe
late old-master commits; failed reads retain the existing snapshot and return an
error. Equal/older versions do not replace current state.

- Inline v1 and reference v2 coordination consumption through an injected resolver port.

TaskDispatch output is admitted independently of the Manager's parent Run.
Both direct and queued Worker dispatch freeze each subscribed connection's view
and the Worker's producer facts before acceptance side effects. Queued dispatch
preassigns its canonical Run and registers the output stream before committing
admission; the scheduler never needs the submitting caller to bind it afterward.
Explicit rejection and duplicate attempts release only unused fresh identities;
unknown commit/transport outcomes retain permits (and direct callback ingress)
until an existing terminal/connection cleanup. Worker frames use local permits,
not per-frame authorization reads. Recipient resolution costs one batched call
per TaskDispatch with subscribers, independent of delta count; producer freezing
reuses the already loaded Session participants without an extra storage read.
Task ledger resource notifications still authorize independently per event.
This adds no durable replay guarantee, schema, configuration or queue-policy change.

Authenticated Bot acceptance aliases are installed in the local MessageTracker
before the WS adapter publishes the downstream alias. Event entry validates the
accepted Bot/Group/Session scope and normalizes to the canonical Run before
locks, producer facts, persistence and terminal cleanup. IM source correlation
for admitted Runs stays on that canonical identity. Alias frames add no remote
identity or authorization reads; aliases are removed with their source Run.

Managed delivery composition binds weak output-lifecycle cleanup. A committed
terminal Send that was never sent (cancellation, expiry, preparation failure)
releases its output stream without waiting for a nonexistent Bot callback.
Cleanup runs after the DB transaction inside the existing cancellation-retained
persistence task, independent of lossy status notifications (which also perform
idempotent cleanup). It adds no SQL, scanner or TTL. Running/uncertain Sends and
callback-driven terminals retain their permit until normal output draining.

Queued messages and run-reply display companions share the existing persisted
visibility classifier. Read-only delivery queries reuse the configured Chat
history window for recorded join anchors (one bounded repository resolution per batch). ManagerWorker and
StateMachine reads use their existing owner/audience rules without a Chat window.
Missing legacy join anchors stay unrestricted by sequence; cancellation and manual
resolution retain the strict join boundary. No View Actor override is added.
For a private run_result, a Human currently managing the target Bot can
inspect the unique Unknown or CancelUnknown Send by exact message ID and
record a confirmed stop. Both operations enforce the strict join boundary
on the Human or the exact controlled Bot used to access the Session. A recorded
join sequence is the last message already written when that actor joined.
Only later notices qualify. Both operations omit the preview and clear the
downstream Run ID. The original result stays private and the audited version
check allows only one terminal transition.
Queue status reads and targeted frontend events also enforce Human participant scope/audience; queueing does not bypass visibility.

Storage-only retries preserve scheduler work/results across transient DB failures,
with 100 ms–5 s backoff, shutdown interruption and rate-limited warnings. Network
operations and whole event pipelines are never retried. Terminal lookup/history/
CAS retain input and stable reply IDs until persisted; CAS resolves ambiguous
commits without duplicate replies. Composition calls retain_terminal_events on
the shared Arc: 64 bounded terminal tasks survive caller cancellation. In-memory
retention is not a durable inbox; restart/notification guarantees are unchanged.

Group terminal normalization reconstructs completed chat segments through the
scoped repository port, combines the current scoped buffer and final using
versioned prefix heuristics, and separates visible final segments from internal
run_reply canonical bodies. It does not infer tool text or promise lossless
interpretation of rewritten snapshots. Managed task completion uses the same
canonical reconstruction; direct A2A-specific completion is unchanged.

ManagerWorker TaskDispatch, TaskResult and TaskMessage share the existing queue
runtime under flow Task. Admission persists canonical text/attachments before
accepting work. Immutable task intent in the delivery binds task_id to independent
Worker/result run identities; TaskStore is a versioned recoverable projection.
Worker terminal CAS and Manager result admission commit atomically, even if the
Manager queue is full or authorization later changes. Result delivery performs
current Session/role checks before I/O and never re-executes the Worker.
The full run_reply body and the response-mode task_result_text are distinct;
public history receives only the display companion, not the internal summary.
Queued work does not start the legacy TaskStore TTL. Scoped completion refreshes
durable task state; group-wide completion also checks its running Sessions.
Running Worker TaskDispatch has a deadline five minutes before the configured
Provider chat-run timeout (2h55 at the default three-hour setting), measured
from Send start rather than queue admission. The run correlation remains valid
until the Provider deadline so the earlier timeout can abort it. A confirmed
abort atomically admits one timed-out TaskResult for the Manager. If stopping
cannot be confirmed, the Worker remains in CancelUnknown and an atomic durable
System Send tells the Manager the task reference, Worker and uncertainty; the
Manager should verify the old run before reassigning. The legacy task ledger
TTL uses the same 2h55 default but does not itself issue an abort.
Task-only disable drains old work and results. Retained System context can promote
a legacy Task Send to a scoped queue carrier; it never falls back to native inject.
Task lifecycle event projections remain post-commit (no new outbox); their errors
propagate, but a process crash can leave these projections missing. Delivery and
canonical result persistence, not those projections, determine task completion.
See `src/bcs/specs/2026-09-16-task-message-queue/spec.md` and conformance_queued_task.

Task ledger notifications are explicitly human-only; they create no Bot
delivery. Their projection failures are logged locally and never invalidate
admission, dispatch, or terminal results, nor produce Manager notifications.
Task admission, lifecycle event, and canonical result persistence errors retain
their existing error contracts; only this auxiliary human notice is best-effort.
Confirmed Failed/Cancelled assignment transitions without a Worker
callback create the same stable TaskResult in the terminal CAS transaction.
Unknown/CancelUnknown and result-delivery failures never recursively create
TaskResults. Result preparation retains current Session/group authorization.
Task intent optionally persists assignment_intent_id and a UTF-8-safe summary;
historical intents without these fields fall back to the internal task reference.
Confirmed cancellation is a separate ledger category, not a failure. Existing
abnormal callbacks use a hidden run_reply with task_result_text; human error
history remains a separate, idempotent post-commit projection. No new outbox,
MCP tool, database table or automatic retry policy is introduced.

The scheduler wraps an empty Bot page once in the same tick without resetting
its budgets. Control work uses fair due-action batches rather than a global ID
cursor; abort slots and transition fencing remain unchanged.

Bounded Inject preparation reads newest metadata and canonical bodies only up
to the configured history budget. It fixes reference/UTF-8-offset selections at
send-start; terminal orchestration distinguishes consumed from discarded_context
without deleting canonical messages or replaying omitted history. Safe retries
retain the selection, and pre-send carrier cancellation releases all bindings.

The single-instance runtime uses purpose-scoped repository reads: cursor-paged
queued Bots and scalar lane heads, complete active counts, identity callbacks,
and bounded expiry/control/recovery batches. Post-commit instrumentation uses
the transport-neutral DeliveryInstrumentation hook, implemented only in bootstrap.
No SQL/cache/Prometheus implementation dependency is introduced into this service.

LiveDeliveryPolicy serializes durable policy CAS and publication; Group admission and runtime read defaults plus partial Bot overrides, preserving drain and send-start version fencing.
Policy management validates trusted Human callers again at the application boundary, grants environment-wide access, and audits actor, versions, field names, timestamps and outcomes without recording credentials or full payloads.
Dynamic enforce requires durable storage and healthy scheduler supervision, not a host file lock. Bootstrap supplies a single elected-master runtime epoch per DB. Policy refresh on takeover uses the same snapshot write lock as management updates; configuration requests route to the master, without periodic policy broadcasts. Demotion cancels local scheduler futures, preserving uncertain send-start records for takeover recovery. Scheduler supervision failure still closes admission and policy activation.

- `MessageFlowService` implementation for Workbench/Web group send, bot event relay, chat abort, and master-slave task flow.
- `A2aChatService` implementation for direct bot chat and async chat run APIs.
- `MessageDeliveryCoreService` and `MessageDeliverySchedulingCoreService`
  implementations for pure managed-delivery lifecycle and per-Bot scheduling
  decisions. These do not authorize I/O before a repository transaction commits.
- `ManagedMessageDeliveryService` implements atomic lifecycle orchestration and
  causal context reassignment. `DeliveryRuntime` owns a single bounded task loop;
  `ManagedDeliveryPreparationService` supplies application-level reconstruction
  and authorization before the existing typed Bot delivery/abort ports are used.

## Consumes

- `bcs-service-api` service traits and delivery ports.
- `bcs-protocol` wire frames and payload DTOs.

## Allowed dependencies

- `auxiliary/bcs-observability` for log-only operation observations and correlation.

- `service-api/*`
- Pure utility crates such as `serde_json`, `uuid`, and `tracing`

## Forbidden dependencies

- Composition-root runtime crate
- `adapters/*`
- Concrete `services/bcs-routing`
- `external-clients/*` crates not listed in `Allowed dependencies` above
- websocket runtime sender handles and adapter framework types
- DingTalk runtime crates

## Configuration

- Policy knobs and dependency ports are provided by constructors and bootstrap wiring.
- This crate must not inspect env or choose concrete adapters/plugins directly.

## Runtime ownership

The service owns request-time message lifecycle decisions. It does not own
transport connection state and does not directly send websocket frames.

## Tests

Opt-in DEBUG target `bcs_reply_profile` emits body-free elapsed microseconds for
reply reconstruction, terminal transitions, repository commits and mutation-lock
wait/hold. Mutation guards are keyed by Bot (all sessions share a Bot guard);
Normal admission/state logs are DEBUG; Send terminal summaries remain INFO and
Unknown/CancelUnknown entries WARN. Independent queue monitoring is unchanged.
multi-target terminal admission acquires source and target Bots in lexical order.
Bot guards survive caller cancellation once persistence begins. Repository writes
use session locks plus Bot capacity locks for Send operations. Timing is diagnostic only,
does not alter queue policy, and adds no public
API/config fields. The isolated bootstrap reply load test correlates these events
with final-run spans and reports nested stage timings separately.

- `cargo test --package bcs-message-flow --manifest-path src/bcs/Cargo.toml`
- Structure check: scan this crate for adapter/runtime transport symbols before merging.

## Direct A2A queue

Async Direct A2A uses Session registry claims, canonical private messages and the
shared managed-delivery runtime. The internal A2aChat preparation/projection branch
uses the same external and downstream session ID. Managed events never enter Group
reply routing. ChatRun final content is checkpointed before delivery settlement;
queries and bounded recovery reconcile state. Disablement drains existing lane work.
See `apps/bcs/specs/2026-09-20-direct-a2a-message-queue/spec.md` for storage costs,
policy readiness, cancellation uncertainty and the v3 HTTP/CLI contract.

## Provider collaboration scope

Direct A2A and group caller authorization enforce Provider collaboration scope before legacy public/friend/organization exemptions; the authenticated caller and all group participants are checked.

Nonqueued persistent sends carry the resolved eventing Session through outbound
frames, Run registration and frozen producer facts, matching output admission.
True Group-only sends retain their original scope. Producer snapshots require
one Session read per send, not per target or output frame.

Output lineage distinguishes an admitted operation, an explicitly registered
live independent Run, and missing/retired identity. With protected admission
configured, missing Run lineage never falls back to per-event authorization;
independent resource notifications keep their separate publisher. Internal/relay
sends register independent Runs before transport; terminal/rejection cleanup
removes the marker and aliases. This uses the existing local Run map with no
terminal tombstone cache, TTL, eviction loophole or frame-time database read.
Task terminal publication precedes output binding cleanup, including errors.

## Shared Run producer registration

Composition wraps the selected Memory/Redis `BotRunContextPort` in
`TrackedBotRunContext` and attaches it through `with_tracked_run_context` before
publishing the MessageFlow or its pending-message reader. The SAME decorated
port goes to A2A, SystemMessage, queue preparation, WS and Provider consumers.
Successful return from producer `put_context` installs local independent output
lineage before delivery; it never replaces an already admitted operation or
turns an accepted alias projection into a new independent producer. No wire,
DB schema, credential or storage-plugin contract changes are introduced. The
business Run-context port distinguishes alias projection with `put_alias_context`;
a delayed ACK cannot re-register output after canonical terminal cleanup.

Missing/retired nonmanaged lineage is checked at the whole Bot-event boundary,
under the existing canonical Run lock, before history, channel output, task or
relay effects. Terminal processing removes lineage only after its final effects;
concurrent canonical/alias frames recheck it after acquiring the lock. Managed
callbacks retain their durable identity/status, recovery and retry contract.
Unknown ingress never recreates producer lineage from wire IDs or stale context.

Producers without a Group active-run index (including direct A2A) can bind
acceptance aliases using their live registered context. Scope/producer
identity checks and the original Internal response sink remain intact.

Access cost: producer registration and frame checks add local map operations,
zero SQL/cache reads. ACK validation reuses active-context reads with a registered producer-context
fallback only at acceptance, never per output frame. The existing
context-cleanup tick scans the local lineage map, O(number of tracked Runs),
and removes independent markers/aliases only after context deadline plus its
existing retention grace (e.g. a timed-out direct Run with no final). The grace
keeps timeout/error publication possible; adapters still reject expired uplink
frames using the existing context deadline. It does NOT expire or evict admitted/queued operation permits.
No new timer, remote scan, retry loop or permission TTL is introduced.

## Service Session policy retirement

Service Sessions retain creation, authorization, completion, completion events,
activation fencing and reactivation. The Group `service_spec` policy, Service
Session timeout scanner, external completion callbacks and callback recovery are
retired. Reactivation requires a Completed Service Session; it has no callback
status prerequisite. State Machine Node deadlines, progression/IM recovery,
Provider callbacks and Event subscriptions retain their existing contracts.
Legacy Group creation accepts and discards `service_spec` for Backend compatibility, and the legacy settings
endpoint returns 410. Service invocation needs no Group policy marker. Existing
Group policy and Session callback columns, indexes and values remain unchanged;
runtime stores no longer read or write those fields. This retirement adds no
schema migration. Stop old binaries to prevent legacy scanners and callbacks
from continuing to run. See `apps/bcs/specs/2026-10-27-retire-service-session-policies/spec.md`.
