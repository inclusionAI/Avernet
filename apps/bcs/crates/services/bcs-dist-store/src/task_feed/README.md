# Committed TaskFeed

`StoreTaskFeed` implements the publisher and reader ports from the
[TaskFeed contract](../../../../service-api/bcs-service-api/src/port/repo/distributed/README.md#snapshot-follow-and-retention).
It uses public DocumentCas and Stream plugins, immutable Result/Blob ports
and the same pure projection used by the Worker. It does not require native
StreamRecovery or infer deletion evidence from a basic Stream read.

## Distributed v1

The checkpoint CAS checks the output predecessor and assigns a single chain of
committed event IDs. Writers append each event once to the session stream. An exact ID-and-content read resolves a lost append reply.
The first Working snapshot and its replay receipt share a versioned task write.
The first `Status` event must carry the same status detail as its snapshot.
Later `Status` events replace the current message and waiting batch. Empty
updates clear prior text. `Observation` advances the cursor without changing the view.
A Worker with the exact locally confirmed Working effect can finish it after
handoff, including on retry. Either Worker can complete the same event. The
event ID prevents duplicate publication, and a stale task version fails the CAS.
Later snapshots carry the receipt forward so a losing writer can confirm completion.
A Worker that confirmed a snapshot write can reuse its version and contents for
the same owner and task. An update
still compares the stored version. A failed comparison or an ambiguous write
discards the cached version. For the first publication of a single text Delta,
the Worker identifies the consumed Delta by its Inbox position and task. The
provider checks the exact event against its own successful local checkpoint
CAS and consumes its first-attempt hint before appending. This permits that
committed fragment to finish if ownership or control changes after the CAS.
Text Delta retries, cache misses, Final output, archive saves and terminal
publications use durable verification.

For a batch containing a single terminal event, `task-terminal-append` stores
the append receipt. The final task CAS stores the publication receipt alongside
the snapshot. When a commit contains only a single output artifact append followed
by that task's SaveResult, the stream row carries the predecessor, content digest
and receipt digest alongside its effect ID. A cold retry verifies that exact
row. A single text output update (an inline string upsert or a
text append) uses the same stream receipt, including the first Delta in a
response. After a lost reply or restart, the exact row proves the append.
The terminal marker stores its own append evidence. Each body receipt
stays in its original stream row for the Session lifetime.
Multi-event appends keep one completion for the whole batch so a retry
can verify the exact batch.
When the batch includes a terminal event, this same document preserves the
original hops separately from the completion proof. A retry can repair a
missing terminal marker without trusting the caller's timestamps or trace.

For a point GetTask on an initial Submitted snapshot with empty event coverage,
the reader returns the stored view immediately. Working can be in the stream
before the task CAS, so GetTask can briefly return Submitted while follow can
deliver Working. Subscriptions, admission and waits still restore their cuts.

Restore reads the task snapshot. A published terminal snapshot is checked
against its archive without scanning the session stream. For a live task,
restore scans from snapshot coverage through a fixed session tail and folds
only that task's display events. Follow starts at the last rendered position
and delivers subsequent events, including trailing Thinking. Other tasks' rows
and Thinking inside that range consume the same scan budget.

The [Direct A2A runner](../../../bcs-direct-a2a-runner/CONTEXT.md) uses
`restore_at_start` for the first delivery, including when the producer has
already closed. Independent subscriptions use `restore_at_stream_tail` to skip
old observations. Fold status updates, full artifact changes and terminal
detail into the view. Resolve immutable status blobs before formatting.
A terminal lookup checks the status detail and display against the archive.

Before enabling schema 2, drain all tasks including waiting tasks. Switch
all roles and the archive to a clean namespace together. Keep the previous
namespace isolated for rollback. Track event bytes and rates, first event,
first answer and completion latencies, reply uncertainty and protocol errors.
Never log observation or interaction payloads. The stream retains observations
until session expiry, so the extra storage scales with their serialized bytes.

All turns of a session share one stream, so a task without coverage must not
start at the oldest retained entry. Admission reads the stream tail and stores
it as `output_baseline` in the initial task document. That document is created
before the Start input reaches the Inbox, so no Worker has published for the
task yet and every event of the task is newer than the baseline. Restore and
the cursor it returns start after the baseline while the snapshot has no
coverage. A stale Submitted document whose first Working is already in the
stream is therefore still read from before that event. The baseline is never
replaced by a later tail read. Later task writes carry it forward. It is
storage metadata beside the snapshot and is not part of the public
`TaskSnapshot` or its effect digest. Follow applies the same lower bound to a
cursor that has no position. A baseline beyond the current tail, possible only
after the stream was emptied, is ignored. Task documents written before the
field existed have no baseline and are read from the oldest retained entry
until their first covered event. The
[session history tests](../../tests/task_feed_session_history.rs) cover a new
turn after 324 events and the Working race. An empty page before the fixed
tail or an exhausted page budget returns a retryable error. The reader
never delivers a partial view on either failure.
When that tail exceeds the rendered position the opaque cursor carries it as
a replay boundary. A [mixed page](../../../../application/bcs-app-dist-gateway/tests/gateway/hops.rs)
can deliver both trailing history and new events. Only the new events retain
the page's read time through Worker formatting. The enqueue time and trace
come from the committed event even when publication is retried.
[Working replay](../../tests/stream_first_working.rs) and
[reader handoff](../../tests/stream_output_reader.rs) exercise these boundaries.

## Snapshot publication and retention

Snapshot publication checks the committed outbox, frozen Task limits, confirmed
append coverage, monotonic diagnostic usage and the original source commit. State, display
reference and coverage change in one EQ. A terminal event or snapshot requires
the matching immutable archive, including its digest and complete display.
Archive success alone does not expose a terminal Task. Ref values are resolved
and checked before projection or follow delivery.

The `ev` stream is append-only. All events, snapshots and completion evidence
share the [Session deadline](../inbox/README.md#direct-a2a-session-lifetime).
Zero keeps them permanently. Archive retention is independent of that deadline.
An earlier cursor can replay events even after a newer snapshot is published.
The store must preserve the complete history. Independent truncation or
eviction can silently omit events and invalidate replay evidence. Sparse
event IDs cannot establish whether a row was lost.

The default RPC profile allows 128 entries, 1 MiB native page bytes, 32 pages
and a 2-second total restore deadline.
Ordinary I/O is bounded by 2 seconds. Each EQ retry episode shares 500 ms,
at most eight attempts and 5–200 ms backoff. These are reader/provider bounds,
not measured deployment capacity or the maintenance profile from SPEC §8.2.

## Live Follow

Live subscriptions use blocking `StreamStorePlugin::read`. Without an explicit
`TaskFeedConfig.follow_timeout`, the positive `follow_block` defaults to one
second and cannot exceed half of `io_timeout`. For a longer server wait, set
`follow_timeout` above `follow_block` to include checkout and the full response
budget. Existing exhaustive struct literals need `follow_timeout: None`.
The provider must support blocking reads and have enough independent capacity.
Only [the live stream read](storage.rs) uses this deadline. Restore and resume
validation retain range reads and ordinary I/O bounds. Dropping a subscription
or reaching a shorter caller deadline can end the wait earlier.

`TaskFeedConfig.max_followers` defaults to 128 and accepts 1 through 8192.
To share one limit across readers, pass clones of the same `FollowBudget`
to `with_follow_budget`. The budget must fit each feed's configured limit.

Each subscription reads one session stream, starting after its own cursor.
A cursor without a position starts after the task's admission baseline, or at
the oldest retained entry when the task has none. The default native byte bound limits each
page to seven entries. After subscription setup each iteration issues one
blocking stream read. A full empty wait starts the next iteration immediately.
Consecutive early empty replies back off per subscription from 100 ms to
one second, doubling until a full wait or a nonempty page.
Nonempty pages can also require cold Session deadline and expiry checks,
Blob resolution or terminal archive verification. Read failures end the
subscription without advancing its cursor. `FollowBudget::take_stats` samples
active subscriptions and resets page, entry, error, cancellation, rejection
and Gap counts for the shared budget.

Each subscription retains at most 256 KiB of Task metadata. Native pages
remain at most 1 MiB. Resolved delivery batches target 1 MiB
plus 64 KiB for the event/cursor envelope; a single larger output is delivered
alone. The provider emits each matching event with its own safe resume cursor from
that buffered page, without another storage read per event. The last delivered
cursor retains progress past scanned sibling tasks. Output units, complete snapshots and cumulative output have no semantic
byte quota. Immutable Blob resolution verifies digests without an output size
cap. Pagination never skips an event that did not fit. A terminal event,
error or dropped stream releases the subscription. Task lookup
uses the caller scope and Task ID. The feed requires no ZSet index.

`with_append_observer` supplies the session and event ID immediately before
each append attempt. An observer must return promptly. The same ID can
appear on a retry. Only the normal receipt checks establish publication.

[Blocking tests](../../tests/task_feed/blocking.rs) cover independent readers,
backpressure, cursor handoff, per-page read counts, invalid batches and cancellation.
`tests/task_feed.rs` exercises actual store-provider logic with the public memory
adapter and SQLite archive: per-event visibility during partial appends, lost replies, late replay,
Ref digest and large-output delivery, archive/terminal ordering, concurrent appends
and stalled-read/CAS deadlines. These tests do not prove host throughput,
provider failover, or the complete Worker execution pipeline.
