# Worker coordination persistence

This module implements MembershipPort, ShardLeasePort and SessionStorePort using
public DocumentCas, RetainedLease and ZSet contracts. It contains no backend client,
HTTP transport, environment access or vendor commands. Construction rejects any
missing capability before registering or claiming work.

Owner records and checkpoints each use independent private versions. Claims,
handoffs, sealing, business commits and takeover metadata writes use exact EQ.
The cached confirmed document permits a normal commit with one write and no
read. Conflicts reload/revalidate; idempotent success reloads the authoritative
owner before returning a receipt. Storage versions never prove a business commit.

A checkpoint contains the public envelope and a private bounded attempt ledger
for its current business head (at most 64 distinct recovery attempts, at most
8 KiB encoded list bytes, and at most 256 encoded bytes per ID). Existing-ID
retries remain idempotent when the new-attempt budget is full.
Only meaningful business progress resets the streak and ledger. A seal or
consumed-only commit preserves both. Known missing checkpoints fail.
Fresh absence follows SPEC scheme A. Ordinary acquisition rejects an
unsupported checkpoint before sealing. A checkpoint containing the retired
control header or legacy quarantine metadata fails decoding. The store never
clears those fields to admit work.

Discovery registers the role index before the lease; orphan index records are
ignored and retained while registration may be in flight. Retire removes its
member from the three role indexes after stable termination; a failed cleanup
is retried by discovery. Each discovery page batches removal of Terminated
members only, never Absent or Unknown. The index has stable member-key
continuation and bounded pages. The retained membership lease implementation supplies stable termination; a missing or failed
read is Unknown, never evidence for fault takeover. Claim and handoff mutation
checks propagate Unknown as an uncertain result; it cannot become Fenced or
Rejected and release an earlier unknown operation's responsibility. If no eligible
Worker takes over before the old owner's [membership retention](../../../../plugin-api/bcs-store-api/src/lease.rs)
expires (30 days by default, at least 29 after an opted-in short renewal),
the shard can still name that owner; recovery then requires operator confirmation
(operational follow-up: #4318).

Handoff timers start at receiver method entry before storage I/O, use local
monotonic time and retain at most one request per shard
with a configurable shard ceiling (`max_handoff_timers`, default 4096).
Retries do not restart them. Confirmed source completion or handoff clearing
reclaims the exact request's timer; elapsed time alone does not forget an
uncertain write and permit a retry to restart protection. A lost timer means
expired protection, not permission to skip a session seal. The confirmed
checkpoint cache has a configurable session ceiling (`max_cached_sessions`,
default 10000); reserve precedes creation. `local_session_capacity()` advertises
this bound for runtime wiring validation. Session and shard limits are separate. Definite
Fenced/Deferred observations release their slots. The local holder is separate
from an observed document owner so successful transfer can release the source
without a late release deleting the new holder. Unknown writes and known
checkpoint-loss evidence survive errors. The embedding
runtime can release a quiescent session's cache with `SessionStorePort::release_local`;
active or uncertain work must retain its entry. Capacity exhaustion rejects new
work rather than growing memory without a bound.

## Encoded checkpoint capacity

`checkpoint_capacity()` declares total document and non-checkpoint envelope
budgets, including the host-declared `storage_envelope_bytes`. Defaults are 1 MiB,
64 KiB and 96 bytes respectively. The host must prove its adapter wrapper bound
and backend capacity. Construction serializes the maximum actual envelope,
including the bounded takeover history, and rejects incompatible
budgets. Every write checks the full encoded row and its envelope before CAS.
The Worker separately validates maximum legal business/finalization candidates;
missing capacity declarations fail startup. This is an enforced bound, not an
extra storage read or an assumption about an unnamed backend's native limit.

## Integration

Admission creates spec/task through the same DocumentCas layout that Worker
reads. Legacy GT helpers remain only for other independently validated paths.
Do not mix legacy JSON or GT writers with these records. All distributed roles
use the same v1 protocol. This change does not enable the Worker in existing
bootstrap.

The distributed roles retain the `bcn:v1` key prefix and checkpoint format 1.
The checkpoint records the active task's runner state, downstream conversation
generation and pending cancellation. Use a [clean namespace](../inbox/README.md#direct-a2a-session-lifetime)
when changing layouts. Reads validate the numeric header before decoding the body.

The provider's lease implementation must pass the retained membership contract before this
store can start. A document-CAS-only backend is insufficient. The test-only model
is a fault-injection fixture, never a production fallback.

A successful source session handoff reads the current shard once before the EQ
write and once afterward, plus a lease check at each point and checkpoint reads
before/after the write. The pre-write shard read supplies both claim and handoff
validation; checks are not shared across sessions or skipped after a write.

## Recovery evidence

The checkpoint and takeover metadata share the [session deadline](../inbox/README.md#direct-a2a-session-lifetime).
The provider preserves frozen results across retries and ownership changes.
[Coordination tests](../../tests/coordination.rs) cover same-owner retries,
lost responses, stale claims and rejection of retired control headers.
