# Durable DispatchBoard provider

`StoreDispatch` owns Worker create, control, receipts, notification and supervision.
`bcs-dist-connector-store` owns command feeds, claims and holder writes. Both
use the same JSON object and storage revision at `disp(did)`.
The root contains `expires_at_ms`, `spec`, `control`, `execution`, optional `connector`,
`receipts` and `due`. The top-level fields share one revision. The owning contract is
[`distributed/dispatch.rs`](../../../../service-api/bcs-service-api/src/port/repo/distributed/dispatch.rs),
with [phase-one SPEC](../../../../../specs/2026-11-18-worker-runtime-phase1/spec.md)
§5.1, §7.1 and §8.2.

## Dispatch creation and recovery

The committed checkpoint outbox owns recovery until dispatch creation
and its schedule registration have both succeeded. A create-only write records
the dispatch and receipt. A second write adds its generation to the shard's
`sched`. The Worker then appends the Connector command using the confirmed
pool. A lost reply at either boundary replays the same effect. Replay repairs
the schedule registration while the dispatch still has a due obligation. Once
settlement has cleared `due`, replay returns the receipt and skips registration.
The Supervisor recovers lost commands. The dispatch CAS enforces receipt count,
byte budget and reserved cancel headroom. The immutable receipt also proves replays after outbox advance.

The Supervisor traverses the active schedule by a stable hashed score and
member. It reads the authoritative due time from each dispatch so a Connector
finish immediately makes even a backed-off dispatch eligible for the next scan.
The `sched` member includes its receipt generation and the frozen
[session deadline](../inbox/README.md#direct-a2a-session-lifetime). Connector
copies the deadline into `held` before claiming. Terminal settlement only removes
the generation it observed. Old entries are removed after the latest due
generation is registered. The durable cursor resumes after process restart.
A page reads one cursor and one bounded index range, then at most eight dispatch
documents (also limited by the requested page size and shared scan budget).
A multi-page sweep saves its continuation once per page. Completed index pages
allow the Supervisor to rotate shards; an in-flight native operation resumes
first. One-page sweeps skip cursor writes. A caller can start a new sweep
immediately. The Supervisor spaces its own completed sweeps of a shard one
second apart, including empty shards.
The sweep still reads active dispatches with a future due time once per visit.

The scheduler retains at most two in-flight shard scans. Canceling a caller preserves
its scan future for the next poll, while dropping the provider releases its IO permit.
A completed page yields its slot so other shards can progress.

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
(including queued inputs and receipts) replace as units. Scan cursors use exact whole-document replacement.

The Connector lists the DID as held before the claim. With a current partition
proof, an unexpired inline request, no cancel or prior execution, and negotiated
durable start deduplication, the exact claim may also record `Sending`. Only a
definite CAS reply grants a one-use first-send permit; it never survives a
resume. Check the deadline again before the network call. An uncertain start
uses the original ID, context and payload under downstream deduplication, or
queries by request ID; without either it remains unresolved. Blob requests and
unproven capabilities keep the ordinary `Claimed` then `Sending` path.

Without a partition ownership proof, Connector takeover requires the prior
holder to be definitively dead. Retries by an already current owner do not
start another actor. A durable send intent and
contiguous acceptance watermark protect pending input; a cancel observation alone
never ends a call. See `bcs-dist-connector-store` for the authoritative rules.

An accepted dispatch has either a remote Task reference or a durable
`execution.direct_message`. A direct answer to pending input retains both
and advances the confirmation watermark in the same fenced write. Its
result uses a one-element array so JSON Merge Patch preserves nested nulls.
A new holder replays the direct result without contacting the agent.
An initial Task acceptance or an input confirmation stores a returned
context in its existing write. A context first observed on a later frame
or query requires one additional fenced dispatch read and merge in the
uncontended case. The same known context requires no update.
See [context handling](../../../bcs-dist-connector/README.md#downstream-contexts).

Worker and Connector must configure the same `CommandStreams` partition count.
Each physical hint has its own acknowledgement. Duplicate hints are harmless:
the dispatch record decides who can act. A lost or trimmed hint does not remove
the independent Worker recovery obligation. Notifications are trimmed to a target
of 4,096 on the first successful append and about every 128 appends per stream
per producer thereafter. Every notification still appends; trim failure does
not roll it back.

## Command read lifetime

The Connector's [command feed](../../../bcs-dist-connector-store/src/feed.rs)
keeps one pure-read single-key blocking `XREAD` (`StreamStorePlugin::read`)
per assigned partition across receive deadlines, using per-partition spawned
tasks with `AbortHandle`s. Opening the feed sends no store commands; it reads
only partitions assigned via `CommandFeedPort::assign` with their exact
`ShardClaim`. The host can set `DispatchBoardConfig.read_block` independently
of the engine's one-second receive timeout. Each read requests up to 64 hints
by default. A full empty wait can be followed immediately; early empty replies
back off per partition from 100 ms to one second, doubling until a full wait
or progress.

When a partition transitions unassigned -> assigned (or changes `ShardClaim`
epoch):

- **Planned handoff (`resume_cursor` present):** validates the canonical
  `<major>-<minor>` cursor (guarding against malformed or implausibly-ahead
  IDs) and starts `XREAD` directly after that stream ID.
- **Cold start / crash failover / invalid seed:** seeds via
  `XREVRANGE key + - COUNT K` where `K = DispatchBoardConfig.initial_tail_replay`
  (default `64`; `0` starts at pure tail with `COUNT 1` without replaying).
  `XREVRANGE` errors retry per partition without falling back to `0-0` and
  without blocking healthy partitions. For `K > 0`, returned tail entries are
  deduplicated in memory by `did`.
- **Same `ShardClaim`:** preserves existing in-memory `fetched_cursor`,
  `handled_cursor`, and in-flight blocking `XREAD` without rewinding.

Revoking a partition via `assign` or dropping the feed immediately aborts its
in-flight `XREAD` task via `AbortHandle` without waiting for another `receive`
call, and stale completions are filtered by `(partition, generation)`. The
engine tracks `handled_cursor` per `(partition, ShardClaim)` under
`claim_gate.read()` (skipping updates once draining) and freezes it under
`claim_gate.write()` before attaching it to `HandoffRequest.resume_cursor`.
Transient claim errors retry locally with a small bounded backoff; sustained
failures hold `handled_cursor` and remain recoverable through Worker
supervision. See [feed tests](../../../bcs-dist-connector-store/tests/feed.rs)
and [partition transfers](../../../bcs-dist-connector/tests/partitions.rs).

## Dispatch log correlation

In the Worker log, search `tid` (Task ID) for the `did` (Dispatch ID) in
`Worker dispatch creation confirmed`. Follow that `did` on both services at
INFO. A re-posted hint may have a different `entry` for the same `did`.

| Event | Evidence |
| --- | --- |
| `Worker dispatch creation confirmed` (INFO) | Dispatch creation and durable recheck registration succeeded, or an earlier success was confirmed. |
| `Worker dispatch command appended` (INFO) | The immediate append returned its `entry`, `scope`, `pool` and `partition`. Periodic re-posts omit this event. |
| `Worker dispatch notification did not complete` (WARN) | The immediate notification returned an error or ran out of time. The append may have landed, for example if trim failed afterward. |
| `command feed read failed` / `command feed seed range failed; retrying partition` (WARN) | The feed `XREAD` or `XREVRANGE` failed for this `scope`, `pool`, `partition` and `consumer`. Correlate by partition and time because the read can fail before returning a Dispatch ID. |
| `claim failed; handled cursor held` (WARN) | Connector received the `entry` for this `did`, but could not finish the claim after bounded local retries. `handled_cursor` does not advance past it. |
| `Connector dispatch started` (INFO) | Connector started the actor at this `holder_epoch`. For `via=hint`, `entry` and `consumer` identify the delivery that started it. |
| `Connector downstream acceptance recorded` (INFO) | Connector persisted the downstream acceptance, obtained from `via=send` or `via=query`. The downstream Task ID is recorded as a SHA-256 digest. |
| `Connector dispatch finished` (INFO) | The actor reached a terminal outcome with the listed evidence. |

When the Worker records an append and the Connector has a feed failure for
the same route, check partition ownership and the storage transport for that
time window.

## Explicit initial capacities

| Item | Default / maximum |
| --- | --- |
| Per-dispatch receipt reservations | 256 and 512 KiB |
| Ordinary-work receipt reserve | leaves 16 slots and 64 KiB for cancellation |
| One reservation charge | twice encoded intent bytes plus 16 KiB for bounded execution/evidence metadata |
| Maximum encoded physical document | 960 KiB |
| CAS episode | 8 attempts / 500ms including remaining IO timeout |
| Conflict backoff | 5ms exponential, capped at 200ms |
| Provider-local IO permits | 8, never more than configured pool size / 4 |

Each remote Task reference and terminal evidence string admits at most 4 KiB
of encoded JSON, including escape expansion. The holder can save a first
context together with the cancellation observation in one fenced write.
Each dispatch also has space for one direct Message of at most 65 KiB, outside
the 512 KiB receipt budget and within the physical document limit. This allows
up to 64 KiB for the result and 1 KiB for the context and encoding. The
separate Inbox input limit includes its envelope.

A direct Message costs one fenced read and merge for Start or shares the input
confirmation write. Results exceeding the configured inline threshold or
64 KiB use immutable Blob storage before this write. Each dispatch retains
its receipts after terminal settlement.

The injected ScanBudget is shared with Worker/Inbox repair and discovery, while
the local semaphore also bounds foreground provider IO. Assembly must measure
active-index full-round age,
oldest pending age, store pool occupancy, bytes and hotspot distribution before
enabling a deployment. No provider model test proves the 60-second discovery
objective, production throughput or a particular PROXY capability.

## Verification

`tests/dispatch.rs` and `tests/dispatch_faults.rs` exercise actual provider methods
on the public StoreModel, including lost replies, later definite failure, retained
proofs, outbox advance, holder fencing, input ordering, queue deduplication,
capacity reservation, delayed IO and restarted scans. Host acceptance must use
PROXY; model and SQLite fixture execution are not host acceptance.
