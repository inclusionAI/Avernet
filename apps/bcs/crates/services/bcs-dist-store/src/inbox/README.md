# Reliable Inbox provider

`StoreInboxProducer` implements admission, replay, scheduling and takeover
enumeration over `DocumentCas`, `Stream` and `ZSet`. The admission authority is
one document for each `(scope, input_id)`; `schedule:<sid>`, `ckpt:<sid>` and
`inbox:<sid>` remain separate Session-local documents/streams.

The [hop metadata](../../../../contracts/bcs-dist-model/src/hop.rs) in the
original admission survives repair, including a retry with a different trace.
Intermediate callbacks freeze their own hop before the first append. Repeated
attempts send the same fields. The Inbox major is a generation and the minor
can advance on collision. Neither supplies the message creation time.

[Inbox codec](../codec/inbox.rs) requires `INBOX_SCHEMA_VERSION = 2`. The
reader checks the envelope version on both stream replay and admission repair.
Drain old tasks and pending questions before changing namespaces. Upgrade
producers and consumers together. Keep the previous namespace for rollback.

For bounded metric labels use `KeyLayout::key_family` on encoded keys.
It returns a static family or `other` and never returns user input. This
classification has no role in validating keys or choosing a storage route.

## Direct A2A session lifetime

The host can set `WorkerTaskAdmission::with_direct_a2a_session_ttl(seconds)`
when building Gateway. Only new Direct A2A sessions use this setting.
The required `SessionSpec.expires_at_ms` is `0` for permanent storage by
default. Positive seconds freeze `created_at + seconds * 1000` in Unix
milliseconds. The selected admission record carries this deadline even if
the creator stops before publishing the spec. Matching retries use the
original record. New tasks must have their entire frozen task timeout left.
Reading, continuing, cancelling, settling and taking over never extend the deadline.

The [key layout](../layout.rs) retains the `bcn:v1` prefix and defines 22 key
families, counting shard and partition owners separately. The table covers
the primary runtime paths, including helper writes during recovery.

| Key family | Roles and operations | Lifetime |
| --- | --- | --- |
| [`external-session`](#external-session-directory) | Gateway reserves a caller-provided context before Cell routing. | Session |
| `spec`, `schedule` | Gateway creates the spec and activates input. Worker reads the spec and updates scheduling. Connector reads the spec and activates callbacks. | Session |
| `admission`, `inbox` | Gateway submits caller input. Connector reports agent input. Worker consumes, repairs and can submit supervision results. | Session |
| `ckpt` | Worker seals the owner, commits state and outbox by CAS, and loads takeover evidence. | Session |
| `task`, `ev`, `task-terminal-append`, `effect-completion` | Gateway creates initial tasks and reads output. Admission reads the `ev` tail once per new task and stores it as the task's [output baseline](../task_feed/README.md). Worker publishes and replays. Connector validates callback tasks. | Session |
| `disp` | Worker creates and supervises dispatches. Connector claims and updates execution. | Session |
| `cell-gen`, shard and partition `owner`, `dispatch-scan` | Cell writers, Worker and Connector coordinate ownership and scan progress. | Persistent |
| `member` per instance, `members` per role | Worker and Connector maintain membership. | 30 days by default, at least 29 days after an opted-in short renewal, persistent index with member cleanup |
| `active`, `sched`, `held` | Inbox writers publish discovery. Worker scans discovery and supervision. Connector maintains held calls. | Persistent indexes, expire individual members during scans |
| `wake`, `cmd` | Inbox writers notify Workers. Worker notifies Connectors. | Existing length limits |

`active` stores JSON `(sid, activation, expires_at_ms)`, `sched` uses
`generation/expires_at_ms/did`, and `held` uses `expires_at_ms/did`.
An existing bounded scan removes expired members by exact value. Cleanup
can lag until the next visit. A future scan horizon never advances the
expiry clock. Connector removes at most 128 expired members per write during
partition recovery. A failed cleanup leaves the live results available.
Immutable SQL Result and Blob storage keeps its own lifecycle. The
[archive tests](../../tests/archive.rs) compare SQL counts with permanent
and expiring checkpoints.

Session keys use [fixed expiry](../../../../plugin-api/bcs-store-api/README.md#fixed-expiry).
The complete `ev` history and replay receipts share this deadline. Only
`cmd` and `wake` use length limits. Independent deletion or early eviction
of output can break reconnect and Worker recovery.
The Worker shares the acquired spec with the processor. Composed stores
share a bounded deadline cache and can reload the spec on a cold access.
Use `CoordinationStore::require_session_spec()` in a session-backed host.
Connector uses the frozen dispatch deadline for `held` membership.
No SQL lookup or background expiry scan is required.

At expiry, execution, recovery, replay and deduplication may all become
unavailable. Use a fresh `messageId` for a new session. Reusing the first
message can yield the same identifiers and has no success guarantee.
Upgrade Gateway, Worker, Connector and providers together in a clean namespace.
Drain outstanding work before switching. The store rejects old schedules and
admission records with gate generations, and checkpoints with isolation metadata.
Rollback requires matching binaries and a compatible namespace. There is no
in-place migration or automatic deletion of historical records, even with expiry disabled.
The [Direct chain tests](../../../bcs-dist-worker/tests/direct_a2a_chain.rs)
exercise admission, streaming, continuation, cancellation, expiry and index cleanup.

### External session directory

Gateways supporting caller-provided contexts share one authoritative
[`ExternalSessionDirectoryPort`](../../../../service-api/bcs-service-api/src/port/external_session.rs)
across all Cells in a deployment. Configure the [provider](../external_session.rs)
with the deployment namespace and a common `DocumentCas` store. Independent
replicas accepting writes without a common create-if-absent decision can fork
the binding. The [router](../../../../application/bcs-app-dist-gateway/src/external.rs)
authorizes the target before lookup or claim.

The key is `bcn:v1:directory:<namespace>:external-session:<digest>`. The digest
uses length-prefixed target kind, target ID and the exact external context ID.
The value binds these fields to the tenant, principal, internal SID, creation
time and fixed expiry. A different caller cannot read or replace it. The
first creation fixes the SID and lifetime even if admission is interrupted.
Configure the router with the same Direct A2A TTL as admission. A positive
deadline uses `FixedExpiryStorePlugin::create_until`. Zero keeps the reservation permanently.

A lookup reads one document. A claim attempts one conditional create, followed
by one read if the key exists or the write outcome is uncertain. Each operation
has a 500 ms timeout. An inconclusive read fails the request. A retry uses
the same target and external context. No scan or SQL query is involved.
`StoreExternalSessionDirectory::stats()` counts successful lookups and rejected
conditional creates across clones. The [provider tests](../../tests/external_session.rs)
cover these counts, races, timeout recovery, scope isolation and expiry.

## Admission state machine

1. Validate the authenticated scope, session/task identity, request digest and
   physical encoded-size limits.
2. Create the admission document with document CAS. The document stores the
   request, phase, schedule registration, append attempts, Inbox
   position and final decision. There is no shard-wide admission root, sequence
   journal, intent document or canonical document.
3. Register the admission key in the Session schedule, then create the frozen
   session spec and task document with create-once semantics. `SpecReady`
   proceeds directly to task creation. Older `ScopeIndexed` and `SessionIndexed`
   records resume at the same step without accessing either task index.
4. Record an append attempt by CAS, append with an explicit StreamID, then
   record the confirmed position by CAS. Only the selected position can be
   delivered. The v1 JSON
   field `append_credits` is still written as zero for older readers but ignored
   on read.
5. CAS the decision and schedule activation. A retry with the same scoped
   InputId and digest resumes any incomplete phase and returns `Duplicate` after
   a previously accepted record is observed. A different digest returns
   `ContentConflict`.
6. Confirm durable discovery coverage before releasing an accepted slot or
   returning `Accepted`/`Duplicate`. Replaying a committed admission ensures any
   pending schedule publication, so cancellation or a lost index-write reply can
   be repaired by a fresh provider without another Inbox append or activation.
   Confirmed idle settlement already covers that input; Duplicate never revives
   completed work. Reading a durable decision ends its transition episode:
   publication and slot release then each have an independent 500ms EQ episode,
   not shortened by the preceding admission read. Slot-pressure helping retains
   its one-foreign-admission, twelve-visit/500ms transition bound, followed only
   for a durable decision by those two bounded completion operations.

   Publication reads the schedule, adds the `(sid, activation, expires_at_ms)`
   member to `active`, then replaces the schedule with `retire_before =
   activation`. Another writer can replace the schedule in between: a second
   admission on the Session, an intermediate agent event, or the Worker's
   observation or settlement. That lost replace is an ordinary conflict. The
   publisher backs off and reads the schedule again inside the same episode.
   If `retire_before == activation`, the newer writer already confirmed
   coverage and publication succeeds. Otherwise it publishes the revision it
   now reads and replaces again. The episode keeps its limit of eight attempts
   and 500ms and is never refreshed, so one publication costs at most eight
   schedule reads, eight index writes and eight schedule replaces. A retry
   neither appends to the Inbox nor activates the schedule, and success is
   returned only after the revision read last is covered. An index member
   written for an overtaken revision stays below `retire_before`, and a
   discovery scan retires it by exact value. Intermediate appends and
   future-check settlement publish through the same step.

   An accepted admission is still answered `OutcomeUnknown` when the episode's
   attempts or time are used up, or when a schedule read, the index write or
   the schedule replace fails or times out. Those failures end the episode at
   once. Retrying the same input resumes at this step and returns `Duplicate`.
   The wake stream remains an optional accelerator whose failure does not
   revoke confirmed discovery.

An unconfirmed request can still execute. Retrying the same scoped InputId
resumes its original admission; creating the document alone does not guarantee
background completion. No later accepted input may depend on that retry:

- When a reader finds an undecided Inbox row, it checks the stored request and
  can select the observed append position by EQ if the producer lost its reply.
  It helps finish activation and rereads the decision before advancing coverage.
  Only the accepted position is delivered; physical duplicates are skipped.
- If registration would exceed the Session slot or byte limit, the producer
  helps one existing eligible slot within its current time budget and rechecks
  capacity. Further attempts rotate through eligible slots. A confirmed conflict
  with an existing SessionSpec or Task identity records `ContentConflict` in the
  slot before copying the decision to the admission document and releasing the
  slot. It does not append or activate the input.

Neither path scans other Sessions or requires a shard journal.

The current layout uses `admission(scope, input_id)` for retries. The old
`admit`, journal root, intent and scan helpers and the `canonical_admission`
alias have been removed. Membership uses the [instance lease](../coordination/README.md)
instead of the old heartbeat copies. No historical keys are deleted on startup.

### Explicit Inbox IDs

Gateway and Connector write `<major>-<Unix microseconds>` to `inbox:<sid>`.
The default major is 1. A Cell runtime acquires a generation for one ownership
grant using the persistent, per-Cell `cell-gen` document. Concurrent startups
and retries of the same grant reuse one generation. A later grant increments
it with CAS and can specify a minimum generation when replication lags. The
persisted grant includes its normalized minimum generation. Each runtime binds
the acquired major to its local write grant for the lifetime of the writer.
Durable Inbox mutations verify the local grant after obtaining their I/O
permit. Before reporting the runtime stopped, the owner closes the writer and
waits for already admitted writes to leave the provider boundary. Closure
also revokes clones and delayed hints.

The first append attempt sends one explicit ID. On rejection or an uncertain
reply, an exact-ID range compares the complete stored fields. Matching fields
confirm the original append. A foreign row or a definitive ID rejection with no
matching row permits a tail read. A higher-major tail fences the old writer. A
same-major collision advances only the minor to the larger of the current Unix
microsecond and the tail's minor plus one. Retry immediately after choosing the
new ID. The append allows up to eight attempts in 500 ms, including reads and
writes. An uncertain write with no visible row retries the same ID while that
budget remains. Budget expiry returns `OutcomeUnknown`.

The unconfirmed ID lives only for that append call. If the original append
landed and admission has yet to select a position, a retry in a new call can
append a second physical row. The Worker delivers the input once at the position
selected by admission. That position can follow another input appended after
the original attempt. For example, a physical sequence of A, B, A can be
delivered as B, A when admission selects the second A. Intermediate events
retain their dispatch, holder epoch and sequence identity for Worker deduplication.

Only one site may write a Cell at a time. Storage isolation is required for
replicas that can continue accepting writes without seeing the new grant or
the higher stream tail. Ordered replay copies each complete ID and all fields
in source order. A Worker can resume after the synchronized checkpoint with the
same SID, backend and log-generation identity. The Inbox major orders entries
within that log identity. Admission records referenced by replayed rows must
also be present on the destination.

Connector key reports use the same admission record and activation path. The Store
gets scope from the existing SessionSpec and checks the stable event identity
(dispatch, event kind and question round). The first accepted payload wins: a
new holder can observe different bytes for the same remote outcome. A different
terminal state for that identity conflicts. A `ContextBound` event is a
Connector-only key input with no round, no remote event ID and a null payload.
Its ID depends on the dispatch and kind. The digest additionally includes
the validated context, so a different assignment conflicts. An initial binding
costs one key admission. A new holder repeats it from the
[durable dispatch](../dispatch/README.md) before forwarding results.
Gateway requests retain their normal content digest.

## Scheduling and consumption

The schedule document owns the sealed Session owner, activation version,
next-check, listening flag and admission slots. The durable `active` index is
required for discovery; `wake` is an optional notification. Neither authorizes
execution without the Session authority checks. Worker takeover
enumerates the durable active index and then validates schedule/checkpoint state.
Each page uses one bounded range read and reserves up to the requested rows
from the Discovery log budget. Visits to Session state have their own quota.
If the log quota or shared IO slots run out, no page is read and the Worker
retries from the same cursor. The continuation is based on the granted page
size, including if the requested upper bound was larger. A range read has the
same finite 500ms provider-IO bound as Session-document reads, not the 100ms
cooperative polling slice. It does not retry/fan out within the page or increase
pool, scan-IO or row quotas. Hung/canceled reads release their reservations.
A new admission invalidates an old schedule observation, and `settle` checks the
owner and token atomically. Every successful settlement also increments the
activation revision, consuming its observation even when the due time is unchanged.
The token binds the observed outbox identity as well as the activation. The
same settlement CAS records the exact `(source_commit, commit_id, content_digest)`
seen at observe and settle. A cold Worker may use that witness to distinguish
an already settled retained batch from unfinished replay/ack; it does not
replace replay verification on actual acquisition. Older schedules without the
optional witness take the conservative recovery path. No new index or write
is required for the witness.

Active members encode `(sid, activation, expires_at_ms)` as JSON, with the captured due time as
score and insert-only publication. Late writes never update a newer revision's
score. The schedule's monotonic `retire_before` watermark advances only after a
replacement is confirmed, or atomically with a valid idle settlement. Deletion
names exact older members; it never deletes a shared plain SID. Interrupted
replacement publication keeps the previous discovery anchor until retry or a
fresh Worker decision establishes coverage.

The provider stages at most 128 cleanup candidates from existing range pages and
known predecessors. Existing schedule reads certify candidates below the durable
watermark. A quiet Worker visit can also certify them through its read-only
schedule lookup; page enumeration itself does not fan out to authority reads. Cleanup uses one exact-member batch
bounded by the shared Repair quota/IO capacity, shrinking to the available row
grant. Settlement attempts eager cleanup; failure is logged and deferred, never
revoking an already committed settlement. Takeover discovery retries retained
certified hints after its range read and logs storage failures without revoking
the confirmed page, within the page time budget. Lost, evicted or restarted local hints lose only cleanup work:
late stale members reappear in fair scans and are re-certified. Providers doing
scanning and scheduling share the same injected `Inner`; distinct processes do
not share hints. Finite delayed writes are eventually reclaimed under fair
scan/visit/settlement, not a fixed physical-row guarantee during infinite writes
or persistent storage failure. Pages deduplicate SIDs, but cursors and full-page
checks use raw index rows so stale revisions cannot truncate pagination.

Cost: a pending publication uses one schedule read, one ZADD and one coverage CAS;
confirmed replay needs only the schedule read before ordinary slot-release checks.
Each pending/discovery page still performs one bounded range read before cleanup. Cleanup adds
at most one bounded ZREM batch per visit with available certified candidates;
there is no Session-document N+1 scan or per-shard connection increase.

The feed keeps each Session watch installed across IO. It reports failed watches
separately, preserves a confirmed contiguous read position, and classifies
physical duplicates through the admission document. `DeliveryReceipt` remains
an ephemeral acknowledgement handle; only a committed checkpoint proof can
advance a read position. For the same reader generation, `resume_committed`
can verify the exact delivery cursor using the colocated coordination store's
confirmed commit. Recovery and cache misses verify the commit from storage.
This provider retains the physical Inbox log.

### Streaming Delta and terminal returns

Each successful `ArtifactDelta` appends its own Inbox row, invalidates the previous drain
observation, and confirms revision-qualified `active` publication. The producer
never takes a pending timer or cached spec as evidence that a Session is still
registered. This matters when a Worker settles idle between chunks: a lost or
trimmed wake must not make the next input depend on another chunk or client retry.

The first observed Delta for a dispatch and holder epoch attempts an immediate
wake. Later Deltas for the same SID share a 50 ms window, even across dispatches
on producer clones. Its deadline starts at the first deferred Delta and does not
slide; silence still flushes the last batch. The batch closes **before** issuing
wake IO so an append racing that write starts its own window. Up to 128 detached
jobs can wait or write; at capacity the caller drives its SID's timer rather
than spawning more jobs or sending per-chunk wakes. All `Terminal` outcomes bypass
the timer; Connector admission attempts a wake after confirming durable coverage,
including a retry completing interrupted publication. Other intermediate kinds
retain their immediate wakes. Wake delivery is best effort, not a 50 ms SLA.

The Connector remembers the first confirmed Delta for its own holder, so another
call cannot evict its leading/trailing state. For callers without that context,
the provider remembers 128 dispatch/epoch identities; cold or evicted legacy
streams can issue an extra leading hint. It caches up to 128 confirmed immutable
specs. A spec miss reads from storage; absence, caller-proposed specs and mutable
task or schedule state are not cached. An uncontended warm Delta uses one Inbox
append, two schedule reads, two schedule writes and one active-index add.
A collision can add an exact-ID read and a tail read, each limited to one row
within a bounded append episode. Only the wake append is shared; a cold stream
also reads its spec and sends its leading hint. Wake trimming keeps its cadence.

The [producer tests](../../tests/streaming_wake.rs) cover a stale settle, idle
retirement followed by new input, and ordered recovery from a committed cursor
with all later wakes lost. The [Connector return test](../../../bcs-dist-connector/tests/streaming_return.rs)
checks that durable terminal admission and its wake attempt precede dispatch finish.

## Retained limits

The MVP does not reject a new Start based on a Session's cumulative Inbox history
entry count or bytes, the age of a discovery round, or a provider's report of
sustained pool congestion. Inbox startup requires DocumentCas, Stream and ZSet,
not KV or a pool observation. It still checks that the shared scan budget matches
the configured pool size and stays within its I/O limit.

The provider still enforces per-request encoded input size, per-document size,
per-schedule slot and byte limits, reader/watch/receipt limits, local storage
I/O permits and timeouts, and shared scan I/O and rate budgets. It maintains no
shard-wide history or distinct-Session capacity ledger. Output usage limits
belong to task finalization and remain independent of admission.
