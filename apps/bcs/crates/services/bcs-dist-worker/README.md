# Distributed Worker runtime

## Admission boundary

`WorkerTaskAdmission` implements the public `TaskAdmissionCoreService`. Gateway
supplies authenticated scope and stable caller input, plus a frozen session
proposal when creating a session. Worker admission owns creation time, initial
Submitted task, diagnostic usage and versioned empty neutral display. It first
reads Inbox's scoped canonical request and compares caller intent. A matching
retry confirms or repairs that original request through Inbox `admit`; lookup
alone is never a successful admission. First-request races use Inbox's atomic
selection and recover its winner after a content conflict. Changed caller body
or target remains a conflict; later directory revisions do not replace the frozen
spec. Both Accepted and Duplicate carry the same successful Gateway receipt.

The [Direct A2A lifetime](../bcs-dist-store/src/inbox/README.md#direct-a2a-session-lifetime)
starts at admission. The processor reuses the immutable spec loaded for acquisition,
including during replay. A waiting session wakes by its fixed deadline, and the
Worker releases expired local ownership even before the first processor visit.
The [takeover tests](tests/processor_execution.rs) and [failure tests](tests/processor_control.rs)
cover replay, diagnostic deferral and recovery.

The [admission conformance suite](tests/conformance_admission.rs) runs the
shared contract against `WorkerTaskAdmission` and covers concurrent missing
lookups and lost durable-write responses. [Gateway chain tests](tests/gateway_chain.rs)
also exercise real HTTP adapters through Inbox, Worker, TaskFeed and SQLite.

### Direct A2A conversation continuity

The [processor](src/processor/README.md#downstream-context) checkpoints the first
Agent-assigned context and supplies it to the [Runner](../bcs-direct-a2a-runner/CONTEXT.md)
on subsequent tasks. Caller-provided contexts stay in the frozen session.
The [chain tests](tests/direct_a2a_chain.rs) cover both confirmed cancellation
and grace expiry, which preserve the conversation.

### Direct A2A terminal output

The [Runner](../bcs-direct-a2a-runner/CONTEXT.md) specifies `completion` on
every `Show`. For the first append to a unit the Worker publishes a matching
text or parts replacement. Later appends retain the delta, including when the
baseline came from a restored snapshot or an earlier action in this decision.
Direct A2A `Observe` forwards Thinking and tool messages outside the display.
Connector bounds encoded Thinking content per downstream stream before
Inbox admission. The protocol host supplies the soft byte limit, defaulting
to 4 MiB. Overflow emits at most one truncated end for an open segment.
The server separately enforces its exact per-subscriber wire budget.
The shared legacy rate limit only applies to other runners.

`CompleteArtifact` closes a known open unit using its existing content. The
Worker marks the last pending update complete in the same decision or publishes
the stored value as a complete replacement. No extra remote query is needed.
Direct A2A can confirm an already committed unit after [reattachment](tests/direct_a2a_chain/output.rs)
or confirm a unit at successful Final. Only the latter may confirm an update
in the same decision. The projection checks identity, format, content and
completed state and charges the confirmation without publishing it again.
The first transition to `Completed` is observable
even with unchanged content. Success requires every persistent unit to be
complete. Failure and cancellation preserve the last confirmed display.

## Output read boundary

`WorkerOutputReader` implements
[`DistTaskOutputReaderPort`](../../service-api/bcs-service-api/src/port/dist_output.rs)
over the neutral `TaskReaderPort`, immutable Blob reads and one injected pure
`DistOutputAdapterPort`. Restore resolves and formats the full view; follow
resolves and formats every artifact update while retaining event identities,
lifecycle events and replay cursors. List formats inline snapshots and leaves
references opaque without additional Blob reads. Formatting failures are read
errors, never silently omitted artifacts. This facade makes no storage writes
and does not change the reader's authorization, consistent cut or replay rules.

The host wires a formatter at composition time. The
[A2A implementation](../../adapters/output/bcs-dist-a2a-output/README.md) formats
full artifacts and Upsert/AppendText changes using the same stable identity.
Gateway core forwards the formatted results; protocol DTOs stay in adapters.
Neutral `DisplaySnapshot` units and `ArtifactChange` records carry completion through replay.
Snapshot history/status messages have no ordinary Worker source and are omitted;
the adapter preserves explicit sources if supplied. Structured input and
interaction conversion (A02) remains separate.

## Coordination runtime

This crate implements the provider-independent coordination policy from the
[Worker SPEC](../../../specs/2026-11-17-worker-coordination/spec.md). It consumes
repository ports and the peer-transport port; it does not issue storage commands,
import HTTP clients, or select an enterprise provider.

`WorkerRuntime::start` generates a fresh incarnation and registers its control
address. Confirmed local validity is measured from the request start; readiness
waits one full lease TTL after the successful registration response. The default
heartbeat/TTL/check intervals are 1 s / 3 s / 500 ms. HRW uses the specified
SHA-256 encoding and defaults to stable node names. Healthy shards do not move
when membership changes.

The host supervises `run(stop)` and calls `drain(grace)` from its shutdown hook.
Inbox polls and routine shard scans use the confirmed local lease until its
conservative expiry; they do not read self-membership on each poll. A lost or
uncertain renewal disables new work until a renewal succeeds. An explicit
readiness probe cannot restore this permission. Session commits and effects
still require their existing owner fences.

`run` owns independent heartbeat, scan, timer and cold-wake futures, so a slow
scan does not serialize renewal or targeted acquisition. It creates no detached
tasks. Manual `tick` is also available for tests
and embedding, but its caller must independently drive `heartbeat` during long
scans. The request timeout bounds coordination I/O. The disposable wake
listener can use a [separate deadline](#shard-wake-reads).
The scan mutex serializes coordination rounds with each other and with exit.
Both exit paths close admission before waiting for the scan and independently
registered [SID visits](src/recovery/flight.rs). Drain can then reconcile
outstanding writes under their original identity before handoff. An expired
visit cannot install a Session after the runtime has retired.

A host retiring an entire runtime can call `quiesce_and_retire(grace)`. It
closes new rounds and ownership scans, gives current checkpoint work a bounded
window, clears local session and feed state, and retires the registration
without offering shards to peers. Durable checkpoints and pending effects remain
available for the next owner. The host owns shutdown of its processor and
auxiliary tasks.

### Shard wake reads

Set `WorkerConfig.wake_block` and `wake_timeout` together for a provider with
dedicated blocking capacity. The first is the server wait. The second must
exceed it and cover checkout and the full response budget. Omitting both
retains the half-request wait and ordinary request deadline. Callers using
exhaustive Rust literals must supply both fields or use struct update syntax.

[Each listener](src/wake.rs) reads up to 64 hints from one owned shard.
Losing the claim or readiness aborts its read on reconciliation. A page that
advances the cursor or completes its wait can be followed immediately. An
early empty page delays only that listener by 100, 200, 400, 800 and then
1000 ms until progress or a full wait. Durable discovery and lease renewal
run independently. [Virtual-time tests](src/recovery/tests.rs) exercise idle
read counts, heartbeats, claim loss and listener restart.

## Optional observations

A [cold dispatch cache miss](tests/processor_snapshots.rs) can yield the
prepare stage for another visit without an error. The runner retry flag
matches one input identity and uncommitted head per session in the same
processor, including local reacquisition. Confirming a checkpoint clears the
marker. The cache is bounded by the session limit, so eviction and process
replacement can lose retry history. See the [panic recovery test](tests/processor_first_receipt.rs).

[Execution and task signals](src/activity.rs) are opt-in per runtime, independent
of the existing committed-step observer. Begin/end pairs include failed and
cancelled visits. The phases nest, so their durations cannot be added. Supply
a synchronous nonblocking listener and aggregate outside the processor.
`local_load()` uses the local lease view without a membership read.

The [resident task snapshot](src/processor/observations.rs) covers loaded slots
only. An active-index entry, a retained stream row and a queued task have
different lifetimes. Age comes from the frozen task deadline and session
timeout when available. Local progress is unknown after takeover until a
confirmed change. Terminal commit can precede publication. Do not treat
missing samples as zero or use observations to authorize writes.


Before running a generation, a host can call `WorkerRuntime::install_observer`
once with a synchronous callback for [WorkerEvent](src/observer.rs). The first
installation wins. Hosts should keep callbacks nonblocking. The runtime
isolates callback unwinds and needs no observer for normal operation.
`capacity()` reads owned shards and resident sessions from local state without
probing membership. Renewal signals distinguish an uncertain response from a
confirmed loss. Ownership signals describe claim attempts, takeovers of
existing epochs and incoming handoff decisions. Scan permit signals expose
deferrals and subsequent progress in discovery and session acquisition.

The [processor timing hooks](src/processor/timing.rs) retain the first
effective Inbox read through commit resolution. A step requires a confirmed
checkpoint that advanced the consumed position for that input. Resolving a
lost reply without repeating the write adds no CAS retry. Timer work,
acknowledgements and replay alone produce no input step.
With an observer installed, the processor scopes checkpoint writes and
resolution to the consumed envelope's trace. Replay uses the current effect
or its matching committed task, so an unrelated queued input cannot supply
the trace for an archive write.

A fresh terminal snapshot publication produces a task observation. A replay
receipt for an already published snapshot cannot duplicate that observation.
The queue wait ends at the first observed Working publication. Queue wait and
archive write durations can be absent after local eviction or takeover.
Dispatch counts use the task's committed dispatch sequences. Redeliveries count
additional holder generations visible in those sequences. A process exit or
lost publication response can leave a gap in these best-effort diagnostics.

See the [commit tests](tests/processor_execution.rs), [lifecycle tests](tests/processor_lifecycle.rs),
[handoff tests](tests/handoff_confirmation.rs) and [Connector observations](../bcs-dist-connector/README.md).

## Processor integration

`WorkerProcessor` implements the generic phase-one execution loop and persisted
effect replay. The host injects a pure Runner, public repository providers,
projection service, directory and time; no workflow-specific algorithm belongs
to this crate. See the [processor contract](src/processor/README.md),
[Dispatch supervision](src/supervisor/README.md) and
[phase-one SPEC](../../../specs/2026-11-18-worker-runtime-phase1/spec.md).

`WorkerRuntime` remains the coordination/lifecycle component. The host injects
initial checkpoint construction and uses `WorkerProcessor::run(stop)` for the
complete execution loop. Worker recovery scans and separately scheduled Dispatch
supervision share the same scan budget instance.

1. One supervised single-key blocking wake read per owned shard provides SID
   signals. Providers advertising the wake/targeted-read capability use this
   path; legacy adapters retain the previous polling interface. Bounded recovery
   pages prefilter checkpoint obligations and unread Inbox entries before
   acquiring a Session, including missed notifications for resident Sessions.
   An actionable cold Session acquires the checkpoint and installs the scheduling
   fence before appearing through `acquired_sessions`.
2. The processor reconciles/replays the saved outbox. Only then does it call
   `recovery_completed`, which watches from the saved consumed position.
3. A signal queues only its SID. The processor reads that SID from the committed
   position, coalescing duplicate scheduling hints but not Inbox entries.
   `begin_round` admits a single Session round. A waiting Slot with future
   deadlines remains resident without an execution permit or per-SID BLOCK.
4. The processor checks `may_continue_round` before issuing further writes or
   effects. A confirmed checkpoint and its matching receipt are passed together
   to `checkpoint_confirmed`. Uncertain results remain `round_unknown` until the
   existing commit-resolution protocol establishes the outcome.
5. `effects_completed` and `scheduling_completed` acknowledge actual completion,
   never an attempted send. A new scheduling change first obtains the
   `scheduling_started` gate. Quiescent sessions can use `release_session` to
   unwatch and free local state without deleting persistent pending work.

A shard can be handed off while its source sessions finish their current rounds.
FO claims and session acquisitions are registered before I/O and retained when
results are unknown. Drain cannot report success while they remain unresolved.
At an exhausted deadline with unfinished work, the runtime stops renewals and
returns `DeadlineReached`; it does not claim retirement while an embedding
processor may still be executing. The successor relies on CAS-confirmed termination, session
fencing, and effect idempotency. A fully quiescent drain confirms retirement
before returning `Drained`.

## Control boundary

Worker replay uses the original dispatch identity, pool and payload.
The Dispatch store can verify a committed CreateDispatch against the locally
confirmed checkpoint of the same coordination store. A cache miss uses
the durable checkpoint. Initial Working publication can also reuse the exact
locally confirmed outbox. See [failure handling](src/processor/README.md#failure-handling)
for owner checks, task-local failures and diagnostic deferral.

The application facade compares the caller's bound source and target incarnations.
The runtime checks `source_done` against the exact persisted handoff source.
`DistWorkerPeerPort` (the role-neutral `DistPeerPort` handoff plus the Worker's
`source_done`) supplies the replaceable outgoing transport; `HttpWorkerPeer` in
`bcs-dist-peer-client` is the HTTP one. Credentials and endpoint policy belong to
its adapter/composition, not this crate. Control routes
must bind the exact instance via authentication or a channel restricted to
mutually trusted Workers.

## Bounds and verification

An ownership scan reads each selected owner first. Only an unowned shard or a
confirmed Dead owner triggers Worker member discovery. Local, live, Unknown
and unreadable owners need no candidate list. Concurrent contenders share one
bounded listing per tick, including empty results and failures. A failed listing
allows no new claims, leaves recovery of owned shards running and surfaces
through the tick error. The next tick that needs candidates lists again.
Only the page cursor persists across listings, so discovery can advance past
orphan registrations within the page size and page count limits.

[Retirement](../bcs-dist-store/src/coordination/membership.rs) still attempts
index removal immediately. After a crash or failed removal, pruning Terminated
entries waits for discovery to reach their page, for example during takeover
or drain. Healthy ownership can delay that cleanup indefinitely. If terminal
evidence expires first, the Absent entry stays in the index and cannot establish
death or eligibility.

Foreign-owner liveness is memoized once per distinct instance per tick.
The [ownership scan](src/ownership_scan.rs) visits selected shards as inline
futures, at most `WorkerConfig.ownership_concurrency` (default 16, 1 through 64)
at once. Each visit reads the owner and handles handoff cleanup or liveness
before any HRW ranking, `candidate_backoff` and fenced claim with the expected
epoch. Results apply in completion order. Pending claims from earlier ticks
are confirmed with the same bound. Concurrent visits to shards with the same
foreign owner wait for the first liveness lookup.
Each selected owner lookup still makes one DocumentStore read, and the
priority/persistent-cursor alternation is unchanged. A tick selects
`max_shards_per_tick` shards. Once a shard of the tick needed a claim, selection
continues past that count, at most once over the configured shards and only
until one `check_interval` has passed since the scan began, excluding the
single shared listing time. A delayed claim can still extend the scan after
healthy visits finish. Cancellation drops inline visits. Drain or a lost lease
stops new selections and claims, including after discovery returns.
A claim registered before its write stays registered. Session acquisition
still respects `max_acquires_per_tick`. The tick reports cleanup and liveness
failures without discarding sibling results. A failed foreign liveness lookup
is memoized as Unknown and cannot authorize takeover. Coordination calls
share the provider connection pool with heartbeat and recovery and use separate
limits from the injected log/session scan permits. Pool and recovery quotas
stay unchanged. Lower `ownership_concurrency` for a small pool. The
[ownership scan tests](tests/ownership_scan.rs) cover discovery counts, retry,
shared liveness, cancellation and bounded cold acquisition with delayed calls.
Debug events from `bcs_dist_worker::runtime` and `bcs_dist_worker::recovery`
report ownership-scan duration and one summary per recovery pass: elapsed time,
start/end shard cursor, selected shards (including a deferred selection),
shared-budget deferral, acquisition budget used, resident and pending counts,
active visits, cold queue length and readiness. Cold-wake debug events distinguish
`wake_to_probe_ms`, `acquire_ms`, merged hints, pressure requests, scan IO/rate
denials and actual retry waits. They add no storage reads and contain no Session payloads.
A selected shard is not proof that its page was read or a task completed.
Local session and incoming-handoff capacities reject further admission rather
than growing without bound. A scan page is retained until its entries have been
visited; it is not replaced by a mutable offset. The Store may return smaller
pages using the remaining scan quota. If it defers the page before reading, the
Worker keeps the cursor and retries on a later tick. Startup validates the configured
session limit against the store's advertised local capacity (if supplied).

The [recovery prefilter](src/recovery/prefilter.rs) checks at most one physical
Inbox entry after `consumed`, including from the beginning on a missing checkpoint.
Quiet historical names neither acquire a Slot nor write a Session. The
[cold-wake loop](src/recovery/cold.rs) admits up to 16 targeted visits per
Runtime, refilling when any visit finishes. These visits share the Discovery
rate budget with recovery but use separate concurrency permits. Neither a busy
scan mutex nor occupied scan permits schedule a wake retry. Rate exhaustion
and actual store failures still back off. This limit does not enlarge the
connection pool or the Inbox provider's per-operation IO limits.
Pages advance even at capacity. Future cold
deadlines share one [timer loop](src/recovery/timers.rs); it only signals the SID
for rechecking. Timer/retry overflow falls back to the existing paginated index.
A legacy outbox without a matching settlement witness may need one conservative
replay before the Session can be classified as quiet.

Wake, scan, retry and diagnosis share one local visit per SID. Duplicate wakes
during a quiet probe request another check. Before [acquisition](src/recovery/acquisition.rs)
the Worker rechecks the claim and reserves capacity atomically. Only resident
Sessions and pending acquisitions count toward the configured Session limit.
Each async completion checks the visit identity before changing local state;
cancellation gives up the visit without forgetting an uncertain operation.
Recovery prepares a frozen initial checkpoint before issuing an acquisition.
Definite preparation/first-attempt failures enter bounded backoff without becoming
in-flight writes. Unknown attempts retain their original claim and input, even
if a later retry fails definitely. Confirmed acquisitions retry scheduling
observation or local release directly. A round reserves new-discovery capacity
alongside retry capacity, rotates retries, and isolates individual session errors.
Deferred `check_after` is a hint capped by the periodic check interval; local
handoff acceptance and `source_done` prioritize discovery, with the persistent
pending scan as fallback. Neither hint grants processing rights.

Drain uses a monotonic overall deadline and a separate timeout for each I/O.
Session transfers run with bounded concurrency (default 8), within the global
per-round operation budget, and retain exact per-session authorization checks.
Heartbeat continues while a batch runs. Confirmed ownership/transfer/cleanup
progress continues to the next round after yielding, without the periodic scan
sleep. Bounded scans also continue when unvisited ready shards remain; cursor
movement and unknown outcomes do not count as progress. Otherwise the loop waits
`check_interval`. Claims, incoming confirmations, outgoing requests and session
transfer/cleanup each retain a retry deadline, including cancellation, so healthy
work cannot accelerate unrelated failed requests. Cooling shards are filtered
before the scan budget, and accepted shards without due local work need no owner
read. The per-round budget and concurrency limits remain unchanged.

One candidate view serves each round that needs discovery. A definitely rejected
target cools down for `candidate_backoff`, keyed by shard and full instance.
Untried candidates precede previously rejected ones; retries prefer the oldest
eligible rejection, retaining HRW ordering for ties. Eligibility is checked again
on retry. No candidate bypasses its cooldown merely because it is the only one.
An unknown request keeps
its original ID, payload and target. A subsequent read-only rejection is not
proof that the earlier request was cancelled. The receiver likewise retains an
uncertain incoming handoff through a later rejection, until durable owner
advancement or same-request acceptance confirms the outcome. Concurrent retries
of the same incoming request share a gate; queued calls recheck entry identity
and cannot write after their entry has been removed or replaced. Transfers reserve
the local session before I/O, so concurrent local release cannot erase an
uncertain write. The per-shard transfer cursor rotates past slow/failed sessions.
Transferred and fenced sessions
share the quiescent unwatch/cache-release path; cleanup failures retain local
responsibility. Feeds close once no local Session or acquisition needs them; shard ownership alone does not retain a reader.

`heartbeat_interval + request_timeout` must be strictly less than `lease_ttl`,
with additional deployment margin for synchronized client clock skew/steps;
using checked arithmetic. `exit_margin` reserves final confirmation/retirement
time; no new handoff starts without a remaining request budget. `drain(0)` is
valid and returns `DeadlineReached` when a graceful drain cannot be confirmed.
With no eligible recipient, drain keeps checking until the work budget approaches
exhaustion (normally `grace - exit_margin`) and returns `DeadlineReached`; the
shutdown hook must allow for this wait and use the lease/fencing fallback.
`drain_shard_concurrency` bounds concurrent shard handoffs in one runtime and
defaults to one. `handoff_concurrency` bounds concurrent session transfers per
shard and defaults to eight. Hosts can share `shared_drain_shard_slots` across
Cell runtimes to bound concurrent shard handoffs across the process. Drain
shares one candidate lookup per scan and reserves a separate per-shard session
batch. Normal acquisition keeps its existing `max_acquires_per_tick` limit.

Tests exercise stable HRW, warmup, subscriptions after recovery, graceful transfer,
unknown RPC outcomes, pending scheduling fences, delayed claim/shutdown races,
retirement, stale incarnation checks, and session lifecycle completion proofs.
They use the public in-memory conformance model and do not prove real-provider
lease timing, persistence, or failover. Production composition still requires a
retained membership provider, explicit Runner and the complete public provider composition.
The default page and resident Session bounds are both 128. Coordination-only
large-capacity tests configure their separate limits explicitly; they do not
establish phase-one production capacity.

The [lifecycle](tests/processor_lifecycle.rs),
[finalization](tests/processor_finalization.rs),
[snapshot policy](tests/processor_snapshots.rs),
[publication race](tests/processor_snapshots/publication_race.rs), and
[quota lifecycle](tests/processor_lifecycle/quota.rs) integration tests compose the
public Worker and storage providers with the conformance model and SQLite. They
verify consumed control inputs, frozen archive retries, committed cancellation,
remote Unknown supervision after local termination, replay across delayed snapshot
publication, and preserved output followed by a healthy task after action-count failure. The
publication race counts actual full snapshot Blob arguments separately as unique
content, fault retry bytes, and other idempotent writes; these are logical port
bytes, not database physical writes or a production capacity measurement.

Runtime snapshots expose active work and pending effects. Structured tracing
records membership, claim, handoff, deferred acquisition and unfinished-drain
transitions with instance/shard/request identities and machine-safe error codes.
No exporter-specific metric registry is introduced here.

The [discovery latency tests](tests/discovery_scan_latency.rs) cover owner-read
concurrency, timeout isolation, cancellation and bounded cursor rotation. Its
ignored diagnostic uses 1024 shards with 342 owned locally and independently
injected owner/pending-page latency; it measures scheduling, not native-provider
capacity. The [processor latency diagnostic](tests/processor_latency.rs) delays
coordination DocumentStore operations after acquisition warmup to isolate
finalization/retry cost. Run either diagnostic explicitly with
`cargo test -p bcs-dist-worker --test discovery_scan_latency --test processor_latency -- --ignored --nocapture`
from the BCS workspace. Neither replaces deployed full-chain acceptance.

The Dispatch Supervisor accepts up to 8192 execution shards per Worker. This
configuration bound does not change scan, claim, active-session or IO budgets,
and does not imply a proven throughput or lease-stability bound at that size.
