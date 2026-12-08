# TC friend authorization synchronization

## Scope

Only the existing edge-permission Human → TC Bot friend lifecycle is mirrored:

- auto-approved connect → grant;
- manual connect approval → grant;
- self or owner unfriend → revoke.

Bot ↔ Bot friendship is not mirrored. Legacy friend flows, historical backfill
and background reconciliation are outside this change. Only an actual
Human → Bot friend-edge transition creates revoke delivery eligibility; an
approved Connect request, arbitrary grant or historical revoked edge does not.
This also covers migrated live default-profile edges with no Connect history.

## Identity and transport contract

BCS keeps the complete actor ID in its friend edges. The TC HTTP adapter accepts
an actor address consisting of exactly two non-empty, whitespace-free components:
`bot_id:workNo`. This is the TC address convention supplied by the caller contract;
it is not an independent provider-identity verification mechanism.
Non-matching native Bot IDs and malformed addresses are skipped without HTTP IO.

For `human_88123` befriending `abc123:85020`, TC receives:

```json
{
  "bot_id": "abc123",
  "owner_work_no": "85020",
  "human_work_no": "88123",
  "action": "grant"
}
```

The owner is the address suffix, not the legacy `created_by` metadata. Revoke uses
the same conversion. Grant keeps the existing optional request ID; revoke can
omit it. No database keys or edge identities are rewritten.

The configured `friend_work_order_base_url` selects the existing TC HTTP adapter;
without it the existing no-op wiring remains. The adapter calls
`POST /api/internal/bot-friend-auth/sync`, forwards only the existing gateway
principal and trace headers, and applies a 10-second request timeout.

Only a successful HTTP response with `synced: true` is acknowledged as synced.
HTTP errors, invalid responses and negative acknowledgements return port errors.
External delivery remains best effort: a port error does not fail or undo the
committed local removal. TC must report a failed authorization deletion as a
sync error, not `deleted`.

## Transition-bound revoke retry

Self and Owner removal share `connect/revoke.rs`; notification policy stays in
`revoke_friend_as_owner`. The pure `supports_revoke` capability check excludes the
no-op port and resources the TC adapter would skip, before extra storage IO.
Ordinary `EdgeGrantRepoPort::revoke_friend_relation` still needs only edges and
profiles; it neither accesses request storage nor creates a retry token.

The opt-in `revoke_friend_relation_with_auth_sync` selects one exact active
Human → Bot default-profile friend edge, revokes it and inserts a private
`permission_requests` row **in the same transaction**. This row has
`request_kind=revoke`, `status=pending`, system creator
`system:friend-auth-revoke:v1`, a fresh request token and the actual `edge_id`.
It is internal delivery state, not a Connect request or an approval history.
A newer real transition deletes the pair's old private token before inserting
its replacement. A no-op DELETE creates no token. No schema migration, legacy
friendship table or Connect-history read is involved.

A delivery attempt claims only that exact Human/Bot/environment's pending token,
joined to its revoked edge, and only while no current live friendship exists.
The existing `decided_by` stores a fresh attempt ID and `decided_at` the claim
time. A 30-second lease prevents concurrent instances from consuming the same
unexpired attempt. Failed delivery releases the lease; a later DELETE can retry
immediately. If a process exits mid-attempt, a later DELETE after lease expiry
can reclaim it using the shared database, without a process-local retry flag.

A successful sync deletes only the exact pending request token, edge ID,
attempt ID, actors and environment. An older response cannot acknowledge or
release a replacement attempt or a new transition's token. Once acknowledged,
further DELETEs do not call TC again, including after unrelated authorization
is subsequently created downstream. These private rows are not a permanent
audit log: only failed/unconfirmed revokes remain. The in-memory dev/test store
implements the same token/lease semantics but is intentionally process-local.

Storage failures are distinct from best-effort external failures. A token write
failure rolls back the edge transaction. A postcommit claim/ack failure is
returned as a storage error without undoing the removal. Owner still attempts
one `RemovedByOwner` notice for that call's non-empty transition set, even when
postcommit storage fails; retries with no transition emit no duplicate notice.
There is no background retry worker: a further DELETE drives recovery.

### Access cost

The opt-in Human → Bot transition transaction has one candidate read returning
at most one edge, one point revoke, one pair-scoped private-token replacement
DELETE and one token INSERT. On a candidate miss, the guarded point revoke
ends the transaction before token replacement/insertion; it does not scan
pending requests. A claim transaction has one pair-scoped read returning at
most one token and one point UPDATE (a missing candidate binds SQL NULL,
so the equality cannot match, and stops on zero affected rows). Delivery then uses the existing owner
metadata lookup and one point ACK DELETE or lease-release UPDATE. No storage
transaction or lock is held across HTTP delivery. Skipped/no-op adapters add no
request-storage operations; ordinary edge-only consumers retain their existing
contract. Persistent failures retain at most one private pending token per
pair; completed and superseded tokens do not accumulate in request history.

## Verification and limitations

Service regressions in `tests/friend_auth_revoke_retry.rs` cover auto/manual
approval, self/Owner retry after rebuilding the service, migrated live edges
without Connect history, no replay after success, unrelated/unapproved grants,
no-op/skipped resources, atomic token-write rollback and postcommit storage
failure without lost/duplicate owner notices. Memory token tests cover claim
exclusion, lease expiry, exact scoping and stale-attempt/new-transition fencing.
The admin migration-chain contract owns the SQLite/MySQL cross-instance token
and edge-only evidence checks; its runtime result must be reported separately.
Adapter regression tests exercise actual loopback HTTP requests for grant,
revoke, malformed/non-TC skips and failed acknowledgements. Backend service
regressions cover a deletion plugin returning `False`.

The internal endpoint accepts only BCS calls carrying a principal that passes the
Backend gateway-principal verifier. A verified principal is the internal-call
boundary and is used for authentication and audit; missing or invalid principals
are rejected. BCS forwards this verified principal, while OpenAPI Authorization and
Cookie credentials are intentionally not forwarded.

This change does not redesign principal verification, serialize concurrent
external grant/revoke calls or integrate legacy authorization rebuilds. The
lease fences local claims and acknowledgements, not the remote TC resource:
an in-flight external call that outlives its lease cannot be forcibly cancelled
or remotely fenced by this protocol. An unconfirmed remote success whose local
ACK was lost remains retryable; exactly-once remote delivery is not claimed.
