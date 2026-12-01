# Reliable Inbox provider

`StoreInboxProducer` implements admission, replay, scheduling and takeover
enumeration over `DocumentCas`, `Stream` and `ZSet`. The admission authority is
one document for each `(scope, input_id)`; `schedule:<sid>`, `ckpt:<sid>` and
`inbox:<sid>` remain separate Session-local documents/streams.

## Admission state machine

1. Validate the authenticated scope, session/task identity, request digest and
   physical encoded-size limits.
2. Create the admission document with document CAS. The document stores the
   request, generation, phase, schedule registration, append attempts, Inbox
   position and final decision. There is no shard-wide admission root, sequence
   journal, intent document or canonical document.
3. Register the admission key in the Session schedule, then create the frozen
   session spec and task/index records with create-once semantics.
4. Increment `append_attempts` by CAS before each physical Inbox append, then
   record the returned position by CAS. A retry does not need a separate write
   to reserve capacity. Only the selected position can be delivered. The v1 JSON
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
   not shortened by the preceding admission read. Failure/conflict exits rather
   than refreshing these budgets. Slot-pressure helping retains its one-foreign-
   admission, twelve-visit/500ms transition bound, followed only for a durable
   decision by those two bounded completion operations.
   An unconfirmed publication returns `OutcomeUnknown`; the wake stream remains
   an optional accelerator whose failure does not revoke confirmed discovery.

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
  slot. It does not append or activate the input. Only the closure provider may
  release a closed-generation Start; capacity pressure is never proof of completion.

Neither path scans other Sessions or requires a shard journal.

Connector key reports use the same admission record and activation path. The Store
gets scope from the existing SessionSpec and checks the stable event identity
(dispatch, event kind and question round). The first accepted payload wins: a
new holder can observe different bytes for the same remote outcome. A different
terminal state for that identity conflicts. Gateway requests retain their normal
content digest.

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

Active members encode `(sid, activation)` as JSON, with the captured due time as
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
advance a read position.

### Streaming Delta and terminal returns

Each successful Delta appends its own Inbox row, invalidates the previous drain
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
than spawning more jobs or sending per-chunk wakes. `Final` and `Error` bypass
the timer; Connector admission attempts a wake after confirming durable coverage,
including a retry completing interrupted publication. Other intermediate kinds
retain their immediate wakes. Wake delivery is best effort, not a 50 ms SLA.

The Connector remembers the first confirmed Delta for its own holder, so another
call cannot evict its leading/trailing state. For callers without that context,
the provider remembers 128 dispatch/epoch identities; cold or evicted legacy
streams can issue an extra leading hint. It caches up to 128 confirmed immutable
specs. A spec miss reads from storage; absence, caller-proposed specs and mutable
task or schedule state are not cached. In an uncontended warm burst each Delta
still costs one Inbox append, two schedule reads, two schedule writes and one
active-index add. Only the wake append is shared; a cold stream also reads its
spec and sends its leading hint. Wake trimming keeps its existing cadence.

The [producer tests](../../tests/streaming_wake.rs) cover a stale settle, idle
retirement followed by new input, and ordered recovery from a committed cursor
with all later wakes lost. The [Connector return test](../../../bcs-dist-connector/tests/streaming_return.rs)
checks that durable terminal admission and its wake attempt precede dispatch finish.

## Closure and recovery

Closure checks Session-local schedule/checkpoint state, settles closed-generation
Start slots and scans the Inbox through a fixed tail beyond the consumed
checkpoint prefix. Accepted Starts and checkpoint tasks require verified terminal
evidence. The Store rechecks the checkpoint before persisting a certificate
bound to the Session, closed generation and isolation operation. Recovery
requires the exact stored certificate before reopening at the next generation.
### Streaming Delta and terminal returns

Each successful Delta appends its own Inbox row, invalidates the previous drain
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
than spawning more jobs or sending per-chunk wakes. `Final` and `Error` bypass
the timer; Connector admission attempts a wake after confirming durable coverage,
including a retry completing interrupted publication. Other intermediate kinds
retain their immediate wakes. Wake delivery is best effort, not a 50 ms SLA.

The Connector remembers the first confirmed Delta for its own holder, so another
call cannot evict its leading/trailing state. For callers without that context,
the provider remembers 128 dispatch/epoch identities; cold or evicted legacy
streams can issue an extra leading hint. It caches up to 128 confirmed immutable
specs. A spec miss reads from storage; absence, caller-proposed specs and mutable
task or schedule state are not cached. In an uncontended warm burst each Delta
still costs one Inbox append, two schedule reads, two schedule writes and one
active-index add. Only the wake append is shared; a cold stream also reads its
spec and sends its leading hint. Wake trimming keeps its existing cadence.

The [producer tests](../../tests/streaming_wake.rs) cover a stale settle, idle
retirement followed by new input, and ordered recovery from a committed cursor
with all later wakes lost. The [Connector return test](../../../bcs-dist-connector/tests/streaming_return.rs)
checks that durable terminal admission and its wake attempt precede dispatch finish.

There is no shard-wide admission journal, maintenance round or retained-history
observation.

Closure progress and certificate documents no longer carry journal state. The
active index now uses revision-qualified members instead of plain Session IDs.
Use a fresh distributed namespace and rebuild consumers and providers together;
rolling mixed versions and migration of old closure or active-index state are
not supported.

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

## Strict round discovery and stored identities

Strict preparation sets the session source bit before writing private task
scaffolding, but occupies no working slot until its exact checkpoint license
exists. The source bit fences generic admission and hides unlicensed pre-writes.
Thus interruptions at one unchanged checkpoint cannot exhaust the 56 Start slots.
After licensing, Start registration and delivery use the normal bounded slots;
release retains the source bit. Closed-generation slots still require closure proof.
Legacy unlicensed slots are not reclaimed speculatively: even when all slots are
full, a new contender can stage and commit its license without one. Only then may
bounded registration help reject a loser whose acceptance CAS is fenced by that
winning license. Delayed installers cannot commit against the old checkpoint head.
Before the license CAS, the writer inserts a recovery marker naming the expected
head and exact request/round. Ordinary scheduling never treats a marker as a
wake. A takeover page inspects at most one marker, checks the checkpoint, and
repairs the registry and Start only for the matching license. For that license,
Start admission confirms the revision-qualified schedule publication (or a
subsequent idle settlement) before removing the marker. A changed head fences
the old CAS, but does not by itself reject a Start.
When a competing license has won its generation, discovery rejects the exact
staged admission, releases its slot, and abandons the matching request row by
version before removing the marker. Full schedules can also help an older
unindexed staged slot. An unreadable record remains available for retry.
Marker repair has a 450 ms deadline measured from page entry, including time
already spent reading the page. A bounded per-process retry table is updated before repair I/O: a
canceled visit cannot lose its skip. On revisit, the scanner may return the
marker as its cursor without acknowledging it, so later markers can progress.
A retry after backoff rechecks the checkpoint; it cannot grant a license.
Strict admission adds two single-member operations around normal schedule
publication: insert and remove the marker. It never publishes a plain Sid,
and Direct admission does no marker IO. See the [crash and
slot regressions](../../tests/group_admission_cases/inbox_fences.rs).

New admission documents carry digest version 2 (server-generated creation and
update timestamps do not describe client intent). Untagged rows are verified
against the two historical encodings. Never rewrite the stored digest on
upgrade: old stream entries and receipts name that exact digest. Retry equality
uses the normalized request after verification. See the [base-record replay
test](../../tests/inbox_reader.rs).
