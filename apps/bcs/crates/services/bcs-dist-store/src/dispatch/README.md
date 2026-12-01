# Durable DispatchBoard provider

`StoreDispatch` owns Worker create, control, receipts, notification and supervision.
`bcs-dist-connector-store` owns command feeds, claims and holder writes. Both
use the same persistent JSON object and storage revision at `disp(did)`.
The root contains `spec`, `control`, `execution`, optional `connector`,
`receipts` and `due`; no nested `view` or positional array is used. Use a fresh
namespace when switching from the earlier experimental encoding. The owning contract is
[`distributed/dispatch.rs`](../../../../service-api/bcs-service-api/src/port/repo/distributed/dispatch.rs),
with [phase-one SPEC](../../../../../specs/2026-11-18-worker-runtime-phase1/spec.md)
§5.1, §7.1 and §8.2.

## Journal-free POC

For a fresh namespace, configure all Workers and Supervisors with
`DispatchConfig::journal_free = true`. The default keeps the journal format.
The Connector uses the same dispatch document and command stream in either mode.
The modes have different schedule members and recovery cursors. Switching a
populated namespace requires draining or migrating it first.

In this mode the committed checkpoint outbox owns recovery until dispatch creation
and its schedule registration have both succeeded. A create-only write records
the dispatch and receipt; a second write adds its generation to the shard's
`sched`. The Worker then appends the Connector command using the confirmed
pool. A lost reply at either boundary replays the same effect. A lost command
is recovered by supervision. There is no shard-wide history or pending quota;
the individual dispatch CAS enforces receipt count, byte budget and reserved
cancel headroom. The immutable receipt also proves replays after outbox advance.

The Supervisor traverses the active schedule by a stable hashed score and
member. It reads the authoritative due time from each dispatch so a Connector
finish immediately makes even a backed-off dispatch eligible for the next scan.
Each member contains its receipt generation; terminal settlement only removes
the generation it observed. Old entries are removed after the latest due
generation is registered. The durable cursor resumes after process restart.
A page reads one cursor and one bounded index range, then at most eight dispatch
documents (also limited by the requested page size and shared scan budget).
A multi-page sweep saves its continuation once per page. Completed index pages
allow the Supervisor to rotate shards; an in-flight native operation resumes
first. One-page sweeps skip cursor writes. After reaching the end, a provider
waits one second before scanning the same shard again, including empty shards.
A dispatch that becomes due during that interval is seen on a later sweep.
The sweep still reads active dispatches with a future due time once per visit.

## Journal-backed persistence and recovery

A shard journal atomically reserves retained bytes/count and stores the complete
committed intent before any dispatch mutation. It retains a bounded immutable did
directory. The dispatch CAS applies intent and complete provenance/body/result
receipt together; only then can the pending journal slot be cleared. Receipts
survive input dequeue and outbox advancement. Replay compares full immutable
completion identity and effect body, never an opaque proof. A failed verifier is
followed by another receipt read to cover concurrent completion/outbox advance.
Only the successful reservation of a new directory entry skips the dispatch
probe. The write is create-only. A rejected create probes for the receipt;
unknown writes are reconciled on replay. For a new dispatch, cleanup reuses the reserved journal and the exact version
returned by its successful write. A conflicting replacement reloads the journal
and removes only the matching intent. The provider keeps one confirmed immutable
notification route and its clean journal in memory. A new did in the same shard
may reserve against that version. A mismatch reloads the durable directory.
Fresh creation registers a due dispatch in the directory and dispatch record;
the directory scanner can discover it even if the command notification is lost.
Repair and rescheduling still maintain the optional schedule index.

The document's version, due and execution/control state are authoritative. `sched`
and `held` are hints. `scan_due` independently traverses the retained directory
with a durable fixed cut and selected-work phases (apply, clear, read, hint).
Repeated invocations, including with `after: None`, resume the durable shard
cursor. The opaque page token is namespace/shard scoped; it is not an offset that
can reset an in-progress traversal. Failed or unknown items rotate; successful
repair prefixes remain durable. Every invocation polls for at most 100ms and at
most 128 phase steps. A slow phase, including its cursor CAS, remains in a bounded
local scheduler across slices. Each native IO keeps its configured timeout
(default 500ms); expiry rotates an unavailable item while its authoritative
obligation remains in the retained journal/directory.

The scheduler holds at most two shard phases, each with at most 128 staged dids.
A canceled caller retains both its current future and earlier staged results;
publication has no later await. Completion of a resumed phase releases its slot
before starting more work on that shard. Idle slots are reclaimable after five
seconds. There are no spawned tasks or scheduler/future ownership cycles, and
retained IO is counted by the injected shared scan budget. A new provider resumes
from the durable fixed-cut cursor; it may rediscover a due item, which is safe
because scans do not acknowledge or settle dispatch obligations. Unknown cursor
writes are read back on the next invocation.

Creation success includes durable discovery registration; replay also repairs
pending cleanup and the schedule hint. Notification failure does not undo it.
A terminal dispatch retains its evidence and remains due until the Supervisor
has submitted stable critical return evidence and calls `reschedule` with that
exact revision. This clears due and returns `Ended`. An old revision returns
`NeedsRecheck`; it cannot hide a new cancel/input obligation. A local Task ending
does not by itself end a Dispatch or discard unresolved cancellation. Later
authorized cancellations share the first intent and retain their own effect
receipts; they do not replace the remote request or reset its observation.
Changing the content of an already accepted cancellation ID is a conflict.
A new request against a proven terminal dispatch records that outcome and
evidence rather than creating another cancellation obligation.

Worker writes use the exact observed revision (EQ); receipts and control changes
commit together. For a pristine inline `Created` record, **all** competing first claimers
compare the exact revision. Other claims and takeovers use `epoch × 10^9`;
holder updates use the last read plus one. A claim changes only holder,
initial phase and the optional Connector object; it cannot overwrite a racing
Worker cancel or queued input. A former holder's late write cannot cross the new
version band. A terminal write sets `due=0` in the same mutation as its evidence.
Object updates recursively merge; `null` removes an obsolete field, while arrays
(including queued inputs and receipts) replace as units. Worker journals and
scan cursors still use exact whole-document replacement.

The Connector lists the DID as held before the claim. With a current partition
proof, an unexpired inline request, no cancel or prior execution, and negotiated
durable start deduplication, the exact claim may also record `Sending`. Only a
definite CAS reply grants a one-use first-send permit; it never survives a
resume. Check the deadline again before the network call. An uncertain start
uses the original ID, context and payload under downstream deduplication, or
queries by request ID; without either it remains unresolved. Blob requests and
unproven capabilities keep the ordinary `Claimed` then `Sending` path.

**Rollout:** drain old first claimers (including in-flight GT writes) before
running these claimers in the same namespace; an old epoch jump could otherwise
overwrite an exact first claim. Keep the Agent's authenticated endpoint and
negotiated deduplication contract stable during recovery.

Without a partition ownership proof, Connector takeover requires the prior
holder to be definitively dead. Retries by an already current owner do not
start another actor. A durable send intent and
contiguous acceptance watermark protect pending input; a cancel observation alone
never ends a call. See `bcs-dist-connector-store` for the authoritative rules.

Worker and Connector must configure the same `CommandStreams` partition count.
Each physical hint has its own acknowledgement. Duplicate hints are harmless:
the dispatch record decides who can act. A lost or trimmed hint does not remove
the independent Worker recovery obligation. Notifications are trimmed to a target
of 4,096 on the first successful append and about every 128 appends per stream
per producer thereafter. Every notification still appends; trim failure does
not roll it back.

## Explicit initial capacities

| Item | Default / maximum |
| --- | --- |
| Retained dispatches per shard | 1,024 |
| Journal pending intents | 64 and 512 KiB |
| Ordinary-work pending reserve | leaves 8 slots and 64 KiB for cancellation |
| Retained directory encoding | 256 KiB |
| Per-dispatch receipt reservations | 256 and 512 KiB |
| Ordinary-work receipt reserve | leaves 16 slots and 64 KiB for cancellation |
| One reservation charge | twice encoded intent bytes plus 16 KiB for bounded execution/evidence metadata |
| Maximum encoded physical document | 960 KiB |
| CAS episode | 8 attempts / 500ms including remaining IO timeout |
| Conflict backoff | 5ms exponential, capped at 200ms |
| Provider-local IO permits | 8, never more than configured pool size / 4 |

Reservations account for receipts, queued copies and future bounded send evidence
in the same journal CAS; concurrent admission cannot overdraw a read-then-write
balance. All receipt and directory evidence is retained, with no TTL or GC.
Remote references and terminal evidence each admit at most 4 KiB of encoded
JSON. These limits account
for escape expansion, rather than treating raw string length as stored size.
Capacity therefore includes historical ended dispatches and controls. At the
maximum profile dispatch documents alone may retain roughly 512 MiB per shard,
plus journal/cursor/index/command metadata and storage encoding overhead. These
are configured caps, not a measured supported deployment capacity.

The injected ScanBudget is shared with Worker/Inbox repair and discovery, while
the local semaphore also bounds foreground provider IO. Assembly must measure
retained-history full-round age,
oldest pending age, store pool occupancy, bytes and hotspot distribution before
enabling a deployment. No provider model test proves the 60-second discovery
objective, production throughput or a particular PROXY capability.

## Verification

`tests/dispatch.rs` and `tests/dispatch_faults.rs` exercise actual provider methods
on the public StoreModel, including lost replies, later definite failure, retained
proofs, outbox advance, holder fencing, input ordering, queue deduplication,
capacity reservation, delayed IO and restarted scans. Host acceptance must use
PROXY; model and SQLite fixture execution are not host acceptance.
