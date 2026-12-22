# Generic Worker processor

The [phase-one SPEC](../../../../../specs/2026-11-18-worker-runtime-phase1/spec.md)
owns the protocol. `WorkerProcessor` keeps business policy in a pure injected
Runner and persistence in repository providers. OCB may select storage adapters,
credentials and test composition; it does not implement this state machine.

## Execution and recovery

Each Session owns one local slot. Input classification, independent task queue
updates, pure Runner evaluation and whole-Decision validation produce one frozen
candidate. State, consumed position and outbox commit together. The original ID,
content digest and candidate survive timeout and cancellation until the provider
confirms the outcome. Only a confirmed commit permits effect replay or Inbox ack.

Effects replay one operation per visit with stable committed identities.
After a fresh snapshot publication succeeds, the slot remembers its task and
source commit. The next visit can reuse that exact local snapshot for the same
owner and scope. Losing the slot, replaying the publication, or missing the
cached version sends metadata reads back to the store. A snapshot update always
uses a versioned write. See the [TaskFeed stream format](../../../bcs-dist-store/src/task_feed/README.md).
A confirmed `CreateDispatch` seeds the resident immutable DispatchSpec cache;
failed or uncertain creations do not. On handoff or a cache miss the Worker
reads the durable Dispatch. The immediate Connector notification uses
only the remaining effect request budget (not a fixed sub-RTT timeout). This
keeps creation plus its optional hint within one request deadline. A missing or
timed-out hint neither fails confirmed creation nor replays it locally;
independent Dispatch supervision still repairs notification loss. Native notify appends the persisted command; stream retention is sampled
rather than trimmed after every append. An unknown dispatch write still requires
receipt reconciliation, and a shared journal cleanup uses a fresh version. Large
payloads are externalized to immutable content-addressed Blob references before
commit. At most one missing Dispatch definition, referenced action or Blob write
is advanced per visit; resolved definitions and the frozen Decision remain local
until the corresponding head changes. Unknown Blob writes confirm the same key.

Task finalization first commits `AwaitingResult` and its immutable result record.
Only after the archive receipt matches the frozen result does the Worker commit
`Done` with terminal append and snapshot publication still owed. Replay finishes
both without new input. The completed `Done` and its outbox may remain in an
idle checkpoint; the next business commit retires them. Cleanup alone neither
schedules a wake nor advances the checkpoint sequence. Metadata/count exhaustion,
cancellation and task timeout use the same independent finalizer and do not require
the Runner to cooperate. The Worker counts Runner evaluations for diagnostics but
never caps them, regardless of mode. A streamed Delta can require its own evaluation
without advancing a workflow. Task deadlines, output bounds and queue limits still
apply.

Raw Thinking is temporary output: it advances raw sequence/consumed and
emits a Thinking event, but does not call Runner, charge durable-output usage or
modify display/snapshot progress. The default local rate is 32 events/second with
an equal token burst; excess temporary events are consumed without publication.

## Downstream context

For `DownstreamAssigned`, [ContextBound handling](context.rs) verifies the
reliable input identity, running or canceling dispatch, sequence, authorized
Agent and persisted Task or Message context. A fresh report takes one Dispatch
document read for acceptance and holder evidence. A takeover can leave the
original entry queued because admission deduplicates across holders. The
Worker accepts it only if the assignment still matches, the report epoch
does not exceed the recorded holder and its cursor advances the checkpoint.
Stale or contradictory reports cannot replace a binding.

The [checkpoint](../../../../service-api/bcs-service-api/src/port/repo/distributed/session.rs)
commits the first binding per Agent with the consumed Inbox position and an
empty outbox. This control input skips Runner evaluation and output. The
session retains up to 64 bindings, bounded by the authorized Agent set.
The [capacity proof](capacity.rs) includes encoded 256-byte keys and values.
For `CallerProvided`, only the frozen external context is used.
Recovery validates the mode, authorized Agent set and encoded identities before
replaying the checkpoint. An invalid binding defers the Session with
`checkpoint_context_invalid`.

On an unconfirmed cancel, the next task waits until a matching terminal event
or the end of `cancel_grace` (15 seconds by default). Only the pending
dispatch retains its sequence after the canceled task is archived. This
allows an in-flight first send to bind its context during grace. An eligible
binding already delivered when the timer fires is handled first if it was
enqueued by the deadline. The original timer remains in force. Confirmation
or expiry retires that sequence and closes the binding window. Expiry emits a warning
with SID and DID, releases the queue and keeps the assignment. The old remote
call may overlap with the new one. Dispatch supervision remains independent.
Processor observations count locally confirmed assignments (`contexts_bound`),
conflicting assignment attempts (`context_conflicts`) and confirmed grace
expirations (`cancel_grace_expirations`). These counters reset on restart.
See the [takeover and stale report tests](../../tests/direct_a2a_chain/context.rs).

## Isolation and control

Ordinary pure evaluation and receipt-verified replay have no standalone
successful attempt writes. A Start received while Running adds the task and
consumed position in one fenced commit; an eligible idle Start commits its
Running state and Dispatch effect together. Task deadlines are absolute from
the first admitted request, including time spent queued. The local candidate
survives unknown commit results; only durable proof permits effect replay.
A confirmed ordinary commit supplies the local control observation for the
next pure step. The next commit still checks owner, sequence and control
revision by CAS. TaskFeed, Dispatch and Archive verify current normal-mode
authority and the committed effect body from the same checkpoint read. Recovery
and providers without that capability use a separate live control read. A
rejected revision returns to live control reconciliation.

Previously isolated Sessions retain their legacy control/replay protocol. A
new pure computation failure must not automatically close a Session or count
ordinary takeovers as failure evidence. Contradictory durable evidence retains
its input and pending obligations for diagnosis. Process-wide crash attribution
is outside this MVP.
`WorkerIsolationApplication` requires an injected authorizer. Recovery checks
scope, owner, head, revision, isolation and closure certificate, advances the gate
generation and confirms recovery. A new diagnostic does not write a control header or close admission. It reports
SID and cause, releases reconstructible local state and backs off rediscovery;
an unknown commit retains its identity for readback. Previously blocked or
quarantined Sessions retain their original recovery rules.

## Resource profile

Default processor concurrency is 4 with at most 128 resident Sessions. In the
wake-enabled path, a Session may yield after 8 confirmed commits without eviction.
After a targeted drain, a waiting Session parks locally until another wake or
its next deadline. Its execution permit is available to other ready Sessions.
The wake mailbox is bounded and deduplicated by SID; missed hints are repaired
by the fair durable active scan, including already-resident Sessions. The
[event loop](events.rs) submits cold hints to the Runtime's bounded
[FIFO](../recovery/cold.rs) without holding the processor lock across their
storage reads. The supervised loop and manual `WorkerProcessor::tick` share
16 cold-wake permits per Runtime, independent of hot-turn concurrency.
Manual ticks drive one bounded batch after the hot turn.
A cold name without work does not take a Slot. Under pressure the Processor
rechecks capacity and the candidate claim before selecting at most one
waiting Slot per turn. An actionable cold SID
may evict a clean waiting Slot only after its recoverable schedule/position is
confirmed. The wake read uses a single shard key; Inbox reads are targeted,
nonblocking and retain the original key distribution.

A transient failure while replaying a confirmed outbox can still release the
Slot; the checkpoint, effect IDs and schedule remain durable. Unknown commits
and frozen unconfirmed candidates retain their slots. Cleanup intent survives
cancellation until unwatch and local cache release complete. No-obligation
settlement releases local state; later admission remains discoverable by its
durable activation. No unconditional removal of a plain SID is introduced.
See [wake scheduling](../../tests/processor_wake.rs) and
[idle scheduling](../../tests/processor_idle_reacquire.rs) regressions.
Empty readers are released. Startup checks the
Inbox's document/readers/watches/receipts limits and requires sufficient readers
for `min(owned shards, resident capacity)`, plus at least 960 KiB document reads.

Takeover enumeration, acquisition and Dispatch supervision must share one
`ScanBudgetPort` profile/identity: default pool 32, scan IO at most 8 and at most
one quarter of the pool, 1,000 log items/second, 200 Session checks/second, burst
128. Each scan class retains a quarter; only the fourth quarter is shared.
All acquisitions consume the Discovery Session rate quota. Scans, retries and
diagnostics take scan IO permits; a targeted wake holds its own permit through
probe, acquisition and observation. These are limits, not measured production
capacity. Takeover discovers Sessions from the durable active index, not from
an admission journal.

The physical checkpoint/outbox/Ref frames and finalization reserves use the
phase-one profile. Frozen metadata/count budgets may be lower. Output units,
cumulative output and complete DisplaySnapshots have no semantic byte quota;
large content uses immutable Blob references before checkpoint submission. Metadata
identities and bindings are bounded by JSON encoded bytes including escaping.
Startup requires an explicit `SessionCheckpointCapacity` declaration and validates
maximum ordinary, queued-finalization and frozen-result candidates using actual
Rust serialization (`capacity.rs`). The proof includes retained deadline identities,
Running state preserved while another task finishes, and immutable inline final
content. The 64–128 KiB configured envelope reserve must cover the provider's
declaration; it includes the backend wrapper. Each Decision permits at most one
`SetStatus`, so repeated unexternalizable interaction/status metadata cannot bypass
the outbox bound. The serialized interaction list, including prompts, is capped
at 40 KiB because an ordinary commit carries it in both the status event and
the published snapshot. Exceeding this limit fails the task with an output
quota error. Retry delay must be between 5 ms and 5 seconds.

`observations()` exposes body-free local gauges: unknown commits/age, persisted
outbox age (None for older unstamped batches), archive wait, resident isolation,
reader restarts, cached resources and shared scan IO. Parked isolation remains
queryable through the authorized facade; a zero resident count does not mean no
durable isolated Sessions. Supervisor pending/reserved bytes complement these
host diagnostics. No metric exporter is imposed.

## Timing diagnostics

Enable the `bcs_dist_worker::processor::timing` debug target for Session step
traces and the legacy polling-path tick breakdown. Session-step
records contain SID, elapsed time, checkpoint heads before/after, entry-state
flags (pending commit, prepared candidate, recovery, effects, acknowledgement,
settlement) and a machine-safe outcome code. Flags describe the state before the
step; they do not identify every nested IO operation, nor does unchanged head
mean no useful effect progress. Tick input timing includes reader repair when
needed. Durations are monotonic wall time, including provider waits; concurrent
Session durations must not be summed as serial tick cost.

This adds no provider calls, tasks, retained history or payload logging. There
is one tick event and at most `concurrency` Session-step events per completed
tick. Cancellation before a visit completes may omit its timing event.
At info level, a newly confirmed terminal checkpoint logs `tid`, `sid`, `status`,
`reason` (fixed diagnostic codes only) and `steps`. This confirms that the result
was archived and terminal publication was committed, not that SSE delivered it.
The [diagnostic test](../../tests/processor_diagnostics.rs) checks input-failure
attribution, continued finalization and payload exclusion.

## Validation boundary

Tests exercise actual public providers with the conformance storage model and
SQLite archive, including lost responses, cancellation, takeover, reader faults,
control races, quotas and single-slot fairness. A separate enterprise test
composition verifies real storage without adding enterprise dependencies here.
Neither model success nor a local feature branch establishes production rollout.
