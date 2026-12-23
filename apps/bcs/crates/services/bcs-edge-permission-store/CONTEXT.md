# bcs-edge-permission-store Context

## Provides

- The SQL authority implementation (`DbBotAuthorityStore`) for the bot
  authority management edges (bot-authority spec §5/§6/§7): owner/manager
  edge reads and the registration/lifecycle composition steps, manager
  single-item edits and trusted full-set sync, trusted ownership sync
  (owner replace, previous owner fully removed), ownership transfer
  lifecycle (request/refresh/accept/reject/cancel with one pending row
  per `(env, bot_id, target_owner_actor_id)`), the paged reads behind
  the twelve `/api/v1/collaboration/` authority routes, and the
  `bot_authority_changes` permission-scope audit ledger.
- One transaction per authority change, serialized on the Bot row:
  bot lock → owner guard → count guards → Human-existence guards →
  exact diff writes → post-state guard. Bounded retry (≤3) only for
  deterministic local rollbacks; `Timeout` maps to the pinned
  `bot_authority_tx_outcome_uncertain` and is never retried. Audit
  writes stay ≤99 rows per statement. Owner normalization excludes the
  owner from every manager operand; no path fabricates rows.
- `DbEdgeGrantStore` for the runtime edge-grant domain (grants,
  revocation, friend edge reads), carrying the new
  `(from_id, to_id, env, grant_kind, grant_ref_id)` unique key and the
  one-approved-owner-per-Bot uniqueness from migration 033/034.
- Default profile seeding uses the returned ID only for a one-row insert with a
  nonzero ID. An ignored insert or missing ID requires one indexed read of the
  active default; its stored Bot ID and environment must match byte-for-byte.
- A MySQL conformance surface for the authority contracts
  (`tests/authority_mysql.rs`, executed explicitly by CI with an
  injected fresh `BCS_TEST_MYSQL_URL`); SQLite runs the same harnesses
  by default.

## Bot policy profile

The [unique key](../../../migrations/README.md#permission-profile-name-key-mysql-054--sqlite-051)
is `(bot_id, env, name, status)`. Default-profile reads, friend joins and
registration guards require `name='default'` and `is_default=1` on the active
row. A flag on another named template cannot select it as the default. The
policy and multiple differently named runtime templates can coexist.

`DbBotPolicyStore` (`bot_policy.rs`) implements the dedicated `bot_policy`
profile port for one constructor-bound environment. `facts` is one
parameterized batch read over live entity Bots (`actor_kind='bot'`,
`is_deleted=0`) joined to **all** profiles named exactly `bot_policy`; the
decoder requires a single active, non-default record when present. The locking
recheck excludes any second same-name row via an anti-join, without adding a
round trip. Admission never initializes or falls back to visibility. MySQL
keeps indexable equality predicates and adds binary residuals for env, complete
ID, name, status and actor kind. A corrupt/duplicate row fails the whole batch.

Before Owner authorization, `registration_epoch` reads one aggregate over the
Bot's `sequence=0` records using `idx_change_bot` (env, bot_id, sequence).
Only Provider `initialize` events count. They are append-only, committed with
each Provider registration and same-UUID restoration, not ordinary transfers.
This is a lifecycle fence, not a source of permission. Never prune/rewrite
that history while requests are in flight. The transaction checks the same
count after locking the live Bot, including on retry, in the existing lock
guard step. Only policy GET/PATCH incur this extra pre-authorization read;
the scan cost scales with the individual Bot's sequence-zero audit history.

`ensure_at` takes one narrow pre-read (live Bot LEFT JOIN its policy rows). An
existing valid row is re-checked under the Bot row lock (MySQL `FOR UPDATE`;
SQLite write transaction) and returned without touching revision, digest or
updater. A missing row is seeded from the CURRENT stored `visibility` with a
conditional `INSERT ... SELECT ... LEFT JOIN ... p.id IS NULL` — no `REPLACE`
and no overwrite upsert. `save_at` never calls `ensure`: it re-verifies the
original id/revision/raw bytes under the same lock, inserts an explicit
Owner-requested value (even `false`) when no row exists, otherwise applies a
revision CAS (`ExecuteChecked(1)`); a same-value write skips the UPDATE. Both
paths read the true value back inside the transaction and record the
authenticated actor as `updated_by` without truncation. One known-rollback
retry re-merges after a concurrent profile update; a second conflict returns
`PolicyWrite::Conflict`. A live Bot with a tombstoned or duplicate policy row is
an integrity error, never a resurrection.

`bot_policy_sql` owns the pure statement builders (`facts_statement`,
`decode_facts`, `seed_statement`, `recheck_candidates`) shared with Group
admission. The locked recheck also accepts a live Human registry row for a
legacy Bot-typed participant, never an absent registration or a missing Bot
policy. A failed commit with missing facts can take one additional batched
identity check per affected chunk to keep Humans out of the blocking list.
`authority::lifecycle::retire_bot_policy_statement` provides the same-transaction
policy invalidation used by Bot/Provider tombstones (`status='deleted'`,
empty-object rules, SHA-256 of `{}`, `revision+1`, row ID retained).
`bot_policy_backfill` pages live entity Bots by `bcs_bots.id` in batches of 100
on the fixed environment, classifies the page with one policy read, and in
`--apply` performs one lock, one conditional seed write and one in-transaction
batch verification. If a concurrent first write wins and the checked insert
rolls back with a short count, reclassify the missing IDs once. Retry only a
strictly smaller, nonempty remainder; never retry unknown outcomes or ignore
invalid records. A page with an invalid record makes no writes; only missing
rows are inserted, so a restart is idempotent. `initialize_missing` is the
SQLite-startup helper that applies every page and then re-scans with a dry-run,
requiring `missing=0` and `invalid=0`; `bcs-admin bot-policy backfill` exposes
the same paging with dry-run by default and `--apply --maintenance` for writes.

The local acceptance record distinguishes SQLite/Memory coverage from the
MySQL-only gates that did not run, and marks the compatible rollback rehearsal
as unexercised: [verification.md](../../../specs/2026-12-16-public-group-bot-usage/verification.md).

## Consumes

- `bcs-service-api` port/repository contracts (`port::repo`) and domain
  types (`bcs-domain` edge_permission).
- DB plugin contracts (`bcs-db-api`); both SQL flavors through dialect
  helpers, never dialect-specific parsing in callers.

## Allowed dependencies

- `service-api/*`, `bcs-domain`, plugin API crates, utility crates.

## Forbidden dependencies

- `bootstrap/bcs`, `adapters/*`, transport/framework crates, and any
  raw environment/catalog access outside constructor parameters.

## Batch read cost

`roles_for` deduplicates requested (Human actor, Bot) pairs and reads those exact
pairs in chunks of 64 (at most 128 identity parameters plus the bound env per
statement), not one query per user and not the Cartesian product. Returned
management rows are bounded by two per pair. Bot state/owner completeness and
Human liveness remain chunked at 128 distinct ids; legacy creator reads touch
only version-0 Bots when fallback is enabled. For initialized Bots, round trips
are `2*ceil(B/128) + ceil(P/64) + ceil(H/128)` for B Bots, H Humans and P distinct
pairs; 100 users viewing one initialized Bot therefore use 5 SQL reads, not
400 scalar-role reads. Duplicate inputs preserve output order without more reads.
Storage/integrity failures still fail the whole batch. No positive cache, write
or transaction is added. MySQL uses the existing binary identity predicates;
SQLite query/row counts do not establish MySQL EXPLAIN or lock/contention results.

### Candidate owner projection

`ownerships_for` deduplicates exact input Bot IDs before bounded queries and
restores input order and multiplicity in its result. Missing/deleted/version-0
Bots project `None` (or the legacy creator under the migration shim); corrupt
initialized owner sets and storage failures still error the batch. Returned
owner rows are not deduplicated, so actual integrity failures remain observable.

For B distinct IDs the normal path uses `2*ceil(B/128)` statements (states and
owner actors); the legacy shim adds `ceil(L/128)` creator reads for L version-0
IDs. Empty input performs no reads. A healthy, fully-owned 100-item candidate
page therefore adds two statements, or three with legacy creators; zero-owner
cases add the re-check below. In a healthy initialized state, these return at
most B state rows plus B owner rows, not B rows in total.

A retirement can commit its tombstone and owner revocation between the state and
owner SELECTs. For U initialized IDs with no returned owner row, one liveness
re-check per 128-ID chunk (`ceil(U/128)` extra statements) distinguishes deleted
Bots (`None`) from still-live corrupt owner state (whole-batch error). Healthy
pages add no statements; the re-check starts no transaction and takes no lock.
This reasoning uses the existing single-primary, per-statement read visibility;
routing these reads to a lagged replica would require a shared snapshot instead.

MySQL state/creator/owner projection reads use an indexable raw identity `IN`
prefilter plus a binary residual predicate. The residual preserves byte-exact
case and trailing-space matching on retained collations. Each statement binds
at most 128 distinct IDs twice (257 parameters including env); SQLite binds each
ID once (129 including env). Query-count bounds alone do not establish scanned
row bounds. The opt-in `authority_ownerships_mysql` test runs the full migration
chain, captures generated statements, checks identity index key parts on a
20,000-Bot dataset and checks current/legacy collation behavior. No new cache,
write, lock, transaction, schema, or migration is added to the read path.

### Edge friendship candidate reads

`find_friend_peers` deduplicates and sorts input IDs before issuing one
`friend_ids(peer_id)` CTE read per 100 distinct candidates. Empty input and a
pair lookup issue zero and one read respectively. The same CTE backs the
unpaged compatibility list and the existing count/page projection. Returned
rows are limited to requested peers per chunk, and any failed chunk errors the
whole operation rather than returning partial results.

MySQL retains plain actor/peer/environment predicates for index use, then adds
binary actor, candidate, environment and profile-owner residuals so legacy
non-exact collations cannot change case or trailing-space semantics. Memory and
SQLite use the same reciprocal Bot friendship predicate. The Human-only
lookup uses its Human→Bot branch after checking the actor ID. No cache, write, lock, transaction,
or schema change is added. The SQLite and MySQL query counts measure calls at
the store boundary, not query-plan cost, latency or production concurrency.

### Human friend Bot lookup

Group creation queries only non-public requested Bots that did not pass the
existing management check. For B distinct candidate IDs, SQL uses
`ceil(B/100)` reads and returns at most B IDs using the current approved
Human-to-Bot grants on active default profiles. Empty input adds no read;
errors stop the operation. MySQL uses indexed identity prefilters and
byte-exact actor, environment and profile-owner residuals (at most 204 bound
values per batch). No full friend list scan, new cache, write, or lock is added
to Group creation. This is not a MySQL query-plan or contention measurement.

## Runtime ownership

Ownership sync guards both the target's and previous owner's approved manager
counts, including zero, under the Bot row lock. This adds at most two bounded
count queries per transaction; owner and Bot liveness pre-read query counts
stay unchanged. The command still uses at most four transaction attempts and
the existing ten-second transaction deadline. A manager grant racing pre-read
forces a fresh attempt; retirement is classified before owner-integrity errors.
Owner identity validation finishes before any write, and ownership audit states
use JSON serialization while preserving the existing field order.

Authority writes are the only permission-scope writers here; audit rows
append with a monotonic per-mutation sequence. Reads never audit.
Store-level error surfaces re-desensitize (stable codes), exposing no
SQL text. The environment is resolved once at construction.

## Tests

- `cargo test -p bcs-edge-permission-store`
- Candidate projection MySQL gate: `cargo test -p bcs-edge-permission-store
  --test authority_ownerships_mysql -- --ignored` (fresh empty
  `BCS_TEST_MYSQL_URL`; separate database from other MySQL gates).
- Plan §6 MySQL gate: `cargo test -p bcs-edge-permission-store
  --test authority_mysql authority_mysql_conformance -- --ignored
  --exact --nocapture` (needs `BCS_TEST_MYSQL_URL`, fresh empty DB).

Authority role lookup excludes Human management targets before owner/fallback
resolution, in both scalar and batched Bot-state queries. Actor kind is an
additional predicate on the existing statements; query counts and chunk bounds
are unchanged. A Human row with created_by is never a legacy-owned physical Bot.

## Request reads and source layout

`PermissionRequestRepoPort::list_inbox`, `list_sent`, `get_strict` and
`find_request_strict` return `ServiceResult`. SQL errors and invalid persisted
rows fail the complete read; implementations must not return empty/partial
success. Initial Connect decision/get and duplicate-pending reads use the strict
methods, and propagate errors through legacy/V1 friendship facades. Only a
missing row or a different permission workflow produces `FriendRequestNotFound`
at the Connect boundary. Non-Connect rows are excluded before totals and pagination;
they cannot be approved, rejected or cancelled through the friend APIs.

SQL implementations are separated into `edge_grants.rs`, `profiles.rs`,
`requests.rs` and `bot_config.rs`; shared row/statement mapping is in
`mapping.rs`. `memory.rs` implements the same repo ports, with conformance
coverage for both SQL and memory stores. Listing remains one SELECT per inbox/outbox, two for All. Create preflight looks
up only user-authored pending requests (LIMIT 1 per direction); it is not a lock.

## Friendship read authority

Friendship is decided exclusively by this crate's edge reads; there is no
friendship table, mirror or fallback anywhere in the runtime. The friend
predicate per environment is: an `approved` `edge_grants` row whose
`grant_kind` is `permission_profile`, referencing the peer Bot's *current,
still-valid* default profile. Bot↔Bot requires such a grant in **both**
directions. A remaining single grant is not a friendship and does not suppress
a fresh Connect request. Human→Bot needs only the Human's outbound grant;
it is visible to both parties without fabricating a Human default profile. Revoked,
non-default, rules-typed, other-environment and stale-inventory edges all
fail the predicate, and a failed store read fails the call rather than
reading as "no friends".

The legacy `/friends/*` facade, `/collaboration/friend-connections*` and the
V1 `/openapi/v1/collaboration/friend-connections*` surface, plus Group/Session/
A2A admission and Actor/Bot discovery, all read through these ports. Legacy
friend-request rows are not read or importable at all; only IDs that exist in
`permission_requests` remain decidable. The legacy unpaged friend list reuses
the fallible Bot-filtered edge-page query in batches of 100, not the older
unpaged N+1 profile reader. See
[rollout and retirement](../../../migrations/README.md#retiring-the-legacy-friendship-tables-sqlite-048--mysql-050).

Access costs (SQLite; candidate batch counts also checked on a disposable MySQL
database with `mysql_reciprocal_candidate_read_budget`):

- **Candidate friend reads** (`find_friend_peers`, `tests/friend_read_cost.rs`):
  dedup + sort first, then one `friend_ids(peer_id)` CTE read per 100 distinct
  candidates. Measured: 0/1/100/101/257 distinct candidates → 0/1/1/2/3
  queries with 0/1/100/(100+1)/(100+100+57) rows returned; duplicates never
  multiply rows. A single `has_friend_edge` pair is one bounded existence read.
  The unpaged compatibility list for 257 stored friends is one CTE scan
  returning 257 rows. An injected real DB failure on chunk two returns `Err`
  for the whole call — no partial friend set ever escapes.
- **Discovery/search pages**: page and count share the same live friend CTE —
  exactly 2 DB round trips per request (page first, count second), never
  filtered-then-paginated. Group creation's friend leg batches per anchor at
  the same ceil(candidates/100) bound: 101 protected candidates cost 2 reads.
  A Human DM costs 1 read in the core guard or 2 through V1. Session add-member
  accepts one `bot_uuid` per request, not a participant array. It costs 0–3
  friendship reads: distinct caller, driver and originator, stopping at the first
  sponsor. There is no per-member loop in this endpoint. A future bulk endpoint
  must call `find_friend_peers` once per anchor per chunk of remaining targets,
  not loop over the single-member command.
- **Creation and decisions**: pending forward/reverse rows commit in one
  transaction; auto-approved creation commits both edge writes, edge-ID reads
  and approved request snapshots in one transaction;
  approval/rejection/revocation likewise commit the request decision, edge and
  generated reverse row atomically. No legacy repo or relation-mirror round trips
  remain. Notifications fire only after commit; MySQL revoke updates select the
  locked exact edge IDs using the same binary residuals as candidate reads.

### Connect write identity and replay

- The store serializes creation and rechecks live friendship and pending requests
  **inside** the transaction, before inserting either row. SQLite uses its write
  transaction; InnoDB locks one or two `bcs_bots` registration keys in byte order
  before its first snapshot read. Requests involving a common Bot can therefore
  contend on its row. One bounded guard query and a conditional forward INSERT
  (no-op on a replay) distinguish the creator; only it emits post-commit effects.
- Both auto and manual approvals verify each upsert's exact actor IDs, environment
  and current target default profile in the same transaction. Non-exact conflicts
  on retained case-insensitive / PAD SPACE keys roll back the whole decision;
  a retry must never reactivate a different principal's revoked edge.
- New Bot↔Bot requests keep a random simple v4 forward UUID. The mirror has the
  same payload with version 8, providing a stable, one-to-one ID without new DDL;
  authorization still checks actor, environment, request kind and authorship.
  Bot↔Bot approvals require the two native Connect rows. A forward row alone
  cannot authorize two edges. Already-issued Connect pairs with independent IDs
  are resolved only among pending rows (at most two candidates per direction);
  ambiguous pairs fail without changing either request or any edge. There is no
  runtime mapping or repair of rows from the retired friendship ETL.
  A rejection/cancellation checks its linked mirror under the same transaction
  (one bounded read). A previously cancelled/rejected mirror keeps its original
  audit fields while the pending forward closes; an approved or invalid linked
  mirror fails the check. If a pre-atomic Connect writer left only the pending
  forward, rejection/cancellation closes that row alone. No mirror or grant is
  created, approval still fails, and either party can make a fresh request.

## Directed default-profile management

`DbDirectedEdgeStore` implements `DirectedEdgeRepoPort` for one injected environment.
A read-only snapshot validates both Bot Provider identities (including retained
retired identities), the active target default and the complete managed edge
shape. GET never seeds profiles. PUT/revoke lock both binding rows first, then
both Bot rows, sorting Bot IDs within each table to match Provider
webhook/retirement writers. They recheck
identity/lifecycle; PUT then creates a missing target default and the
single directed edge in ONE transaction. Existing defaults are never overwritten.
Query-result guards fail inside the transaction; ordinary INSERT/checked updates
never silently repair malformed historical rows. Revoke is allowed on retired
Bots, does not create profiles, and affects only the current active default in
that direction, not unrelated profile/rules grants. Valid same-owner/same-env
deleted profile history is excluded without rewriting it; dangling, wrong-owner
and cross-environment references still fail, including deleted references.
PUT creates/grants only the current active default, never migrates old edges.
Bot Provider metadata is mandatory; bindings cannot supply missing identity.
Missing/foreign endpoints (and missing Provider metadata) share a generic Forbidden
error, checked before either endpoint's lifecycle details. MySQL snapshot predicates
combine indexable equality with byte-exact identity residuals, so case-near-miss
IDs do not produce false integrity errors. Runtime gates are not changed here.

Healthy GET uses one transaction with three SELECTs. Mutation uses that preflight
plus one guarded write transaction, at most 16 statements per attempt in the
current plan. At most three attempts retry duplicate-key/condition failures and local
query-result guard InvalidInput rollbacks only (as in authority management);
unknown backend/commit outcomes are not retried. Preflight cardinality reads cap
Bot/default/managed-edge results at 3/2/2 respectively, enough to reject duplicate
or malformed state. Valid deleted history is filtered in SQL rather than
materialized; rows examined still depend on the pair's indexed history and require
representative EXPLAIN/load evidence for scale claims. The existing `bcs-admin`
full-chain MySQL gate runs the shared `directed_mysql` lifecycle/relationship
semantics and Bot-store `directed_writer_mysql` cases in its disposable schema,
using the production migration chain, without a separate workflow service/step.
The latter races grant/revoke with real webhook/retirement writers; a unit-plan
assertion pins the binding-before-Bot lock order. SQLite
results alone are not MySQL locking evidence or an EXPLAIN result.

`bcs_edge_grants` emits committed details only after the corresponding transaction
returns successfully. New directed operations carry ingress trace/request/Provider
context. Existing `DbEdgeGrantStore` upsert, unconditional revoke and
friend relation revoke, plus atomic Connect creation/decision commits, emit this target; unobservable old before-state is `unknown`,
not a fabricated created/reactivated outcome. Authority composites and Bot-store
lifecycle SQL do not all pass this boundary; this is not a claim of CDC/full-table
coverage. Application-external SQL cannot be captured here.


Shared writer attribution comes from the independent `bcs-edge-log-context` auxiliary crate: HTTP `request_id`, verified
`actor_id`/`caller_type`, and `providerId` only for a Provider caller. No additional
SQL or identity lookup is performed. `traceId` prefers the ingress-selected ID
propagated in that async scope, then falls back to existing ambient correlation;
without either it remains `missing`. No raw header parsing or span creation occurs
in the store. See
[edge log fields and output routing](../../../docs/observability/edge-grant-logging.md).

Log-only scope values never participate in SQL, authorization, retry or outcome
selection. The new directed command carries only business operands. Connect logs
are emitted after the existing transaction and winner checks; replays, rejected/
cancelled requests and rollbacks produce no fabricated edge-write events. Logging
adds zero SQL statements, identity reads, locks or retries.
