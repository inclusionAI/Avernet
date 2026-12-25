# BCS Database Migrations

This directory contains BCS database schema migrations.

Bot-owned Provider storage adds MySQL/OceanBase `029_bot_provider_storage.sql`
and SQLite `030_bot_provider_storage.sql`. These extend `bcs_bots` with Provider
identity, connection mode, webhook metadata and environment-scoped uniqueness;
they do not create a separate registration table. Gateway writes retain the
existing binding projection; upstream writes do not create bindings.
Apply remote DDL before new server code; SQLite bootstrap migrates automatically.
Follow the [rollout prerequisites](../docs/provider-bot-storage-migration.md).
Historical data correction must complete through a separate reviewed work order
before switching the delivery read source; no dedicated backfill tool is shipped.

The user confirmed PR #2358 has never been deployed and approved consolidating
its draft DB changes. Only this PR's unreleased slots are changed; upstream's
Fixed Loop migrations and all earlier bodies/identifiers remain unchanged.

MySQL/OceanBase queue tables (021/022) follow the existing `bcs_chat_runs`
convention: auto-increment `id` primary key and database-managed `gmt_create` /
`gmt_modified`. Business identity remains unique on `(env, delivery_id)` and
`env`, respectively. Queue `created_at_ms` / `updated_at_ms` remain application
timestamps; repositories neither write nor use the surrogate/audit columns.
SQLite schema and public delivery IDs are unchanged.

The 021/022 definitions were corrected before the planned first production
deployment. If the earlier PR DDL has already been applied, do not replay these
CREATE statements or replace recorded checksums: reconcile with an explicit
reviewed ALTER migration first. Fresh deployments use the corrected files.

Run reply normalization adds SQLite `027_run_reply_segments.sql` and MySQL/OceanBase
`026_run_reply_segments.sql`: an additive env/session/sender/run/sequence index.
The `run_reply` type uses existing message columns, with no historical backfill.
Apply remote DDL before enabling the updated queue path; SQLite bootstrap applies
its migration automatically. Rollback binaries must retain history filtering for
`run_reply` so internal summaries/diagnostic metadata are not exposed as chat.

Session-scoped delivery lookup adds MySQL `045_delivery_session_lookup.sql` and SQLite `043_delivery_session_lookup.sql`:
an additive `(env, session_id, source_message_id, kind, status)` index on
`bcs_message_deliveries`. Session deletion uses it to cancel every unfinished
lane of the Session, including Bots that are no longer participants. Apply the
remote DDL before new server code; SQLite bootstrap applies it automatically.
No backfill.

Conversation-activity sorting adds MySQL `047_message_activity_indexes.sql` and
SQLite `045_message_activity_indexes.sql`: additive
`(env, group_id, created_at)` / `(env, session_id, created_at)` indexes on
`bcs_messages`, covering the batched `MAX(created_at)` aggregates behind
`sort=last_activity` on the Group and Session list endpoints (design D2 evidence
gate). The pre-existing `(group_id, created_at)` / `(session_id, created_at)`
keys lack `env`, so the group aggregate re-planned to an env-wide scan on wide
IN lists; the new keys keep the per-candidate range inside the index and remove
the table fetch for `MAX()`. Apply the remote DDL before enabling the sort;
SQLite bootstrap applies it automatically. No backfill, no write-path change.

The open-source v1 baseline starts from a single MySQL/OceanBase init schema.
001 is the starting schema, not a snapshot of the latest schema. Fresh databases
must apply the subsequent numbered migrations in order as well.

| Version | File | Purpose |
| --- | --- | --- |
| 001 | `mysql/001_init_schema.sql` | Create the starting BCS schema for a fresh MySQL/OceanBase database |
| 002 | `mysql/002_add_owner_bot_id.sql` | Add message ownership metadata and its lookup index |
| 003 | `mysql/003_add_organizations.sql` | Add organizations and organization membership tables |
| 004 | `mysql/004_add_session_collection.sql` | Add session collection state |
| 005 | `mysql/005_add_session_collection_timestamp.sql` | Add session collection timestamp |
| 006 | `mysql/006_session_files.sql` | Add session file metadata |
| 007 | `mysql/007_add_human_input_runtime.sql` | Add generic node outcome and HumanInput responder metadata |
| 008 | `mysql/008_human_input_im_requests.sql` | Add persisted HumanInput IM request and queue state |
| 009 | `mysql/009_eventing.sql` | Add public Event, Subscription, fanout, Delivery, Attempt, and audit storage |
| 010 | `mysql/010_group_opening_message.sql` | Add Group opening-message configuration |
| 011 | `mysql/011_group_participant_tags.sql` | Add per-participant provider routing tags |
| 012 | `mysql/012_expand_session_ids.sql` | Expand canonical session identifiers to 128 characters |
| 013 | `mysql/013_add_bot_task_modes.sql` | Add task-claim and task-dream mode toggles on Bots |
| 014 | `mysql/014_edge_permission.sql` | Add A2A edge-permission tables (friend unification) |
| 015 | `mysql/015_add_bot_internal_attributes.sql` | Add persistent Provider Bot attributes (visibility, friend extension, check-in strategy) |
| 016 | `mysql/016_session_callback_lease_and_chat_runs.sql` | Add Session callback leases/recovery index and Direct Chat runs |
| 017 | `mysql/017_state_machine_rerun_lineage.sql` | Add State Machine Run lineage, activation identity, and natural rerun idempotency |
| 018 | `mysql/018_one_shot_opening_message_override.sql` | Persist request-level opening-message overrides for one-shot State Machine Runs |
| 019 | `mysql/019_invite_code.sql` | Invite-code schema |
| 020 | `mysql/020_human_participant_message_visibility.sql` | Human participant message visibility |
| 021 | `mysql/021_message_deliveries.sql` | Canonical-message target deliveries (SQLite version 022) |
| 022 | `mysql/022_message_delivery_policy.sql` | Environment-scoped live queue policy (SQLite version 023) |
| 023 | `mysql/023_delivery_worker_queries.sql` | Bounded worker query indexes (SQLite version 024) |
| 024 | `mysql/024_delivery_context_selection.sql` | Bounded inject selection (SQLite version 025) |
| 025 | `mysql/025_delivery_pending_abort.sql` | Pending abort lookup (SQLite version 026) |
| 026 | `mysql/026_run_reply_segments.sql` | Run reply reconstruction index (SQLite version 027) |
| 027 | `mysql/027_provider_bot_webhook.sql` | Per-Bot Provider webhook endpoint (SQLite version 028) |
| 028 | `mysql/028_fixed_loop_runtime.sql` | Fixed Loop snapshot plan, failure/Judge state, opening/dispatch checkpoints and recovery indexes (SQLite version 029) |
| 029 | `mysql/029_bot_provider_storage.sql` | Bot-owned Provider identity, delivery mode and webhook metadata (SQLite version 030) |

The consolidated Fixed Loop schema is MySQL 028 and SQLite
`029_fixed_loop_runtime.sql`. Each includes three nullable snapshot plan columns,
the `failure_action` and Judge phase/lease fields, the Run/Session recovery
indexes, and the opening-history/Bot-dispatch checkpoint table and lookup index.
Apply MySQL 028 before starting the new runtime, including v1 traffic with the
scanner disabled. SQLite 029 checks each column and resumes after any partial
step; it records the version only after all columns, indexes and tables succeed.
Existing rows retain their values, nullable new fields remain NULL, and the
Judge lease token starts at zero. This schema
migration does not enable v2 execution; runtime/recovery release gates still apply.

SQLite 029 already contains every Loop and checkpoint column. The separate
legacy-draft completion migration has been removed as part of this PR's
consolidation. The supported paths are a fresh database and an upgrade from 028;
automatic upgrades from earlier Loop development drafts are outside this release.
Use a fresh disposable test database for such drafts; retained data requires a
separately planned migration. This change does not rewrite database records.
The same version number can still represent different changes per dialect.
HumanInput index-size handling is manual; the MySQL chain ends at 029 and never
drops/rebuilds an existing HumanInput index automatically.

The Draft queue branch originally used MySQL 019–024 and SQLite 020–025.
After rebasing onto the invite-code/visibility migrations, its versions move by
two; upstream versions are never reassigned. A test database already migrated
with the old Draft must not be upgraded by deleting migration records or
blindly rerunning DDL. Back up and reconcile its schema/version records separately,
or use a fresh disposable test database. The normal checksum/name validation
remains fail-closed; this rebase does not modify any running local database.

The previous internal incremental SQL files were removed from the public
migration path and replaced by the v1 baseline. New public migrations should be
added after the baseline as `002_xxx.sql`, `003_xxx.sql`, and so on.

## Legacy friend request cutover

The friend HTTP compatibility facade and V1 routes use the same edge-permission
ConnectService. Friend membership comes from active default-profile grants in
`edge_grants`; request reads and decisions use `permission_requests`. There is
no legacy-table fallback and no automatic friendship/request ETL at startup.
Legacy-only friendships do not appear in these lists; existing edge friendships
and new-store request history are unchanged.

Legacy `bcs_friend_requests` rows are left untouched but are no longer visible
or actionable. Old pending request IDs return not-found on lookup/accept/reject;
users must send new requests. An old pending row does not block a fresh request
between the same actors. Old notifications/links must not be advertised as
resumable requests after cutover.

This switch requires **no additional schema migration or field widening** on
the existing chain (MySQL through 045; SQLite through 043). The requester
confirmed the existing env/creator/decider lengths suffice and explicitly
confirmed the PR's proposed MySQL 046 / SQLite 044 had not been executed on
retained databases, authorizing their removal. Only those two PR migrations
are withdrawn; earlier bodies, names and checksums remain unchanged. There is
no startup scan requiring legacy request coverage.

Rollout order:

1. Stop/drain every old friend-request writer before switching the instances.
2. Deploy the new binary on the existing current schema. No feature flag,
   additional cutover SQL or manual legacy ETL is required.
3. Verify old request IDs fail, new requests can be created/decided, and both
   route families list the same edge-owned relationships.
4. Do not roll back to an old request writer without a separate reconciliation
   plan: it could expose abandoned old pending requests and miss new decisions.

If a retained database unexpectedly already records either withdrawn migration,
stop and review a database-specific recovery plan; do not erase history, reuse
records or automatically narrow columns. Disposable draft/test databases may be
rebuilt. This source change executes no cleanup against any existing database.

The remaining collaboration consumers were migrated off the mirrors in the
2026-12 follow-up; the reverse writeback, the mirror stores and the two legacy
tables no longer exist. See [retiring the legacy friendship
tables](#retiring-the-legacy-friendship-tables-sqlite-048--mysql-050) for the
schema retirement, rollout limits and the rollback boundary.

Evidence: `crates/services/bcs-db-migrations/src/migrations/friend_cutover_tests.rs`
checked unchanged history and no request import (its no-import case now lives
on, extended, in `retire_legacy_friendship_tests.rs`); the real SQLite
bootstrap/HTTP case in `crates/bootstrap/bcs/tests/integration_friend_cutover.rs`
covered old requests, new decisions, mirror-independent lists, revocation and
restart and now also proves the retirement migration end to end.
See the [change specification](../specs/2026-11-11-edge-friend-cutover/spec.md).

## Retiring the legacy friendship tables (SQLite 048 / MySQL 050)

**Production friendship data has already been migrated to the edge-permission
model (confirmed 2026-12-07).** Do not rerun the legacy ETL or backfill from
`bcs_friendships` or `bcs_friend_requests`. This release retires the old code and
schema; the data-migration confirmation does not mean the production tables or
views have already been dropped. Remote DDL is a separate DBA rollout step.

The 2026-12 release removes the legacy friendship implementation entirely:
the mirror stores, the dual writes and the two tables
`bcs_friendships` / `bcs_friend_requests` (plus their six indexes) are gone.
Friendship state is edge-owned (`edge_grants`, `permission_profiles`,
`permission_requests`) and the new binaries never read, write, create or probe
the retired objects. `bcs_actor_relations` is untouched: no numbered migration
deletes its historical mirror rows, and those rows no longer participate in
any friendship computation.

**Bootstrap vs. replay are different paths.** A fresh SQLite database never
creates the retired tables: startup bootstrap owns the two CREATE phases
(tables first, indexes after versioned migrations) and both phases skip the
frozen retired-object set, so a new database at the current chain tail and
every later restart stay clean. Replaying the historical versioned chain —
MySQL `001_init_schema.sql` and the intermediate SQLite versions — can still
create or alter the two tables transiently; that is an artifact of
unmodifiable history, not runtime support. The chain therefore includes the
retirement migration: SQLite `048_retire_legacy_friendship.sql`
and MySQL `050_retire_legacy_friendship.sql`, each exactly
`DROP TABLE IF EXISTS` for the two tables. The drops are idempotent and safe
to rerun; an interrupted apply records no success and converges on retry, and
no retired object is ever recreated afterwards.

**Rollout limits.**

1. Drain every instance and writer that still reads or mirrors the legacy
   tables before deploying the new binaries. A new binary must not share one
   SQLite file with a process that still reads the legacy schema: the first
   boot of the new binary executes the retirement migration against that file.
2. Take the SQLite backup BEFORE the first boot of the new binary, and the
   remote backup before any DDL window, per the existing recoverable-backup
   rule. Post-boot backups cannot restore the pre-retirement schema.
3. MySQL/OceanBase physical retirement follows the normal remote migration
   flow (`bcs-admin db migrate --dialect mysql --check-files/--check-db`,
   apply through the DBA process); it is never executed at application
   startup. Deploy and verify the new binaries do not depend on the retired
   tables first; the DBA may then schedule the physical DROP later. Deferring
   the DROP is not a rollback window — see the boundary below.
4. Restart behavior: SQLite startups rerun the filtered bootstrap, so a
   restart never rebuilds the retired tables or indexes. Versioned history,
   names and checksums stay byte-identical; the retirement only adds one
   table-retirement record per dialect; MySQL 051 independently appends the
   subsequent ETL-view cleanup record.

**Rollback boundary.** The boundary is the first friendship change written
after mirror writes stop — not the physical DROP. Once traffic is open and a
deployment cannot prove zero such changes, treat the boundary as crossed:
old binaries would read stale legacy tables and disagree with the edge-owned
truth. Never roll binaries back across it directly. Any return requires write
freeze, independent reconciliation of every post-cutover grant/decision and a
reviewed schema+data restore plan. The operator-facing record with the full
procedure is
[../specs/2026-12-07-retire-legacy-friendship/rollback-handoff.md](../specs/2026-12-07-retire-legacy-friendship/rollback-handoff.md).

Execution coverage: SQLite retirement, upgrade/interruption and restart
behavior run in the committed suite. The full MySQL history chain including
the 050 table retirement and 051 ETL-view cleanup is exercised by the
`BCS_TEST_MYSQL_URL`-gated
`full_mysql_migration_chain_applies_and_preserves_history`. Phase 4 checks that only
one concurrent revoke changes the two friend edges and that replaying a stale
approval leaves them revoked. It also checks Bot discovery page/count with retained
case-insensitive edge/profile collations: case-only and trailing-space Bot IDs
do not inherit the exact peer's friendship. MySQL results do not substitute
for running this gate on the deployed OceanBase version. The legacy
ETL/reconciliation and shadow-compare entries are retired together with the
tables; see [etl/README.md](etl/README.md).

## Retiring persistent legacy ETL views (MySQL 051)

| Version | File | Purpose |
| --- | --- | --- |
| 051 | `mysql/051_retire_legacy_friendship_etl_views.sql` | Drop the three persistent views left by the retired friendship ETL |

The historical one-off ETL created `v_ac_bot_map`, `v_ac_bot_friend_latest`
and `v_bcs_friend_requests_latest`. Deleting its scripts does not remove these
objects from an upgraded database. In particular, 050 drops
`bcs_friend_requests` but leaves `v_bcs_friend_requests_latest` invalid:
`mysqldump` can fail with error 1356 while inspecting the view's fields.
A database with this residue is not backup-clean even though migration 050
is recorded successfully.

051 executes only three exact-name `DROP VIEW IF EXISTS` statements. It works
with valid, invalid, missing or partially removed ETL views, including fresh
installations that never ran the ETL. It does not drop the System A source
tables (`ac_bots` / `ac_bot_friend`), touch unrelated views, or change any
edge/profile/request/relation rows. SQLite has no corresponding persistent ETL
views and no new migration. Frozen 001–050 files, names and recorded checksums
stay unchanged.

Apply through the normal remote DBA migration flow, not application startup.
Use `bcs-admin db migrate --dialect mysql --check-files` and `--check-db` to
inspect the chain and pending 051, then apply through the approved DDL process.
An interrupted 051 has no success record; rerunning the migration tolerates
already-dropped views and records completion only after all statements succeed.
A previously recorded 050 remains unchanged. After 051, verify that the three
names are absent from `information_schema.views` for the selected schema and
run the normal `mysqldump` backup without `--force` or view-exclusion workarounds.
If residue already blocks the pre-DDL logical backup, use the established
recoverable-backup procedure; do not treat a failed/partial dump as a backup.
Do not recreate retired views or replay the retired ETL as a rollback measure.
The friendship rollback boundary above remains unchanged.

Verification: the ordinary `bcs-admin` unit suite checks the exact cleanup SQL,
its separate 051 identity and the unchanged two-DROP 050 body. The ordinary
SQLite suite also exercises shared view cleanup, partial execution, replay and
retained-row assertions without adding a SQLite migration. The disposable
MySQL full-chain gate covers a fresh chain without ETL views and an actual
049 → 050 → 051 upgrade with the real retired-table view dependency, two valid
ETL-named views, interrupted cleanup, repeated SQL/runner execution, retained
rows/history and an unrelated
view. Actual `mysqldump` acceptance is separate from those catalog assertions:
reproduce success before 050, error 1356 after 050, then success after 051 on a
new disposable database. MySQL evidence does not certify OceanBase behavior.

## Chat gateway storage

[MySQL 053](mysql/053_chat_dist_sessions.sql) and [SQLite 050](sqlite/050_chat_dist_sessions.sql)
add `bcs_chat_dist_sessions` and one nullable `dist_task_id` on `bcs_chat_runs`.
The unique `(env, session_id, bot_uuid)` key preserves the first remote context
across ChatRun cleanup. Each turn has its own Task ID. Established sessions
can have multiple active Runs. Cancellation resolves the configured gateway
for the Bot and verifies the returned Task and context.

These versions replace an unreleased draft on the feature branch. If a disposable
fixture used the earlier checksums, recreate it from the complete chain. For a
retained database with an earlier checksum, stop the upgrade, preserve its
migration history and reconcile the schema through a separate versioned upgrade.

Drain active and uncertain A2A executions before upgrading. Apply the migration
before starting the new [gateway delivery](../crates/services/bcs-message-flow/CONTEXT.md#chat-gateway-routing)
code. Migration 039 and its physical tables remain historical. No business
path reads or writes those tables. There is no backfill or dual write.
To pause new sends, disable the direct rollout and keep the gateway configured
until the outstanding Tasks settle.

## Collaboration checkpoint progress version (MySQL 052 / SQLite 049)

| Version | File | Purpose |
| --- | --- | --- |
| 052 | `mysql/052_collaboration_checkpoint_progress_version.sql` | Add the checkpoint progress CAS version |
| 049 | `sqlite/049_collaboration_checkpoint_progress_version.sql` | Add the checkpoint progress CAS version |

`bcs_collaboration_delivery_checkpoints.progress_version` is an additive
`BIGINT NOT NULL DEFAULT 0` (SQLite `INTEGER NOT NULL DEFAULT 0`) used by the
terminal IM update CAS. Existing checkpoints keep
their `progress_json`, status, lease and deadline and start at version `0`;
the stored version counts updates after this migration, not historical
progress writes, so no backfill or history reconstruction is required.
History confirmation no longer compares JSON in SQL: it reads the pending
checkpoint by primary key, compares the immutable payload in Rust, then
confirms by status. Old history rows use the same payload and need no schema
change.

The MariaDB e2e VM runs the MySQL flavor but does not provide MySQL's native
JSON comparison semantics for `CAST(... AS JSON)`. These two paths therefore
must not compare `payload_json` or `progress_json` in SQL: terminal IM uses
the integer version CAS, and history confirmation compares the payload in Rust
before a status-only update.

Apply the remote DDL before the new binaries, with a short drain that stops
older terminal IM writers and recovery tasks first; then start the new version.
Recovery keeps the original deadline and the Sending/failed-is-unknown rules.
There is no dual write, backfill job or old-SQL fallback branch. Frozen
migration numbers, names and checksums stay unchanged; SQLite startup applies
049 automatically after 048.

**Pre-applied column reconciliation.** If `progress_version` was added manually
before this migration (for example in the MariaDB e2e environment), do not run
052 again: the plain `ADD COLUMN` fails when the column already exists. Verify
the column type, nullability and default, then record the migration with the
exact file checksum, for example from the repository root:

```bash
sha256sum apps/bcs/migrations/mysql/052_collaboration_checkpoint_progress_version.sql
```

Then record the result:

```sql
INSERT INTO bcs_schema_migrations (version, name, dialect, checksum)
VALUES (52, 'collaboration_checkpoint_progress_version', 'mysql', '<checksum>');
```

Do not edit 052 or reuse its version for a different body. A fresh database
applies 052 normally.

Verification: the collaboration store contract suite covers stale-version
rejection, version increment, lease takeover, Session re-activation, invalid
transitions, version overflow, history payload mismatch (Pending and
Delivered), field-order-insensitive comparison, concurrent confirmation and
read/write failure propagation on Memory and SQLite. The
`BCS_TEST_MYSQL_URL`-gated migration chain test covers the additive MySQL
migration; validate the two update paths on the target OceanBase version and
confirm their SQL no longer compares JSON.

## Permission profile name key (MySQL 054 / SQLite 051)

| Version | File | Purpose |
| --- | --- | --- |
| 054 | `mysql/054_bot_policy_profile.sql` | Replace the profile unique key in one ALTER |
| 051 | `sqlite/051_bot_policy_profile.sql` | Replace the active-only index in one transaction |

Both dialects keep `uk_profile_bot_env_default` but key it on
`(bot_id, env, name, status)`. A Bot can have `default`, `bot_policy`, `reader`
and `writer` active at once. The same name can have an active and a deleted
row, but not two rows of either status. `is_default` is neither part of the
key nor constrained by a `CHECK`. BCS identifies the active default by **both**
`name='default'` and `is_default=1`. No column or data is added by this DDL.

**The MySQL ALTER must run in a write-stop window.** It swaps the unique key
in one atomic `ALTER TABLE`; do not run it while older writers still insert
profiles. `bcs-admin migrate --apply` guards the version: it executes the ALTER
only when the live table has the complete pre-054 key, records the version
without replaying DDL when the post-054 key is already present, and refuses
an unexpected key or a reserved-name conflict. A version already recorded
goes through the ordinary checksum validation.

External executors of `bcs-admin migrate --emit-sql` must run these checks
before importing the emitted SQL on a pre-054 database. **Stop if either of
the first two queries returns a row.** Existing templates must not be
reinterpreted as policies or automatically merged. Use the column's collation
for this check because it also governs uniqueness.

```sql
SELECT id FROM permission_profiles WHERE name='bot_policy' LIMIT 1;
SELECT bot_id, env, name, status, COUNT(*) FROM permission_profiles
GROUP BY bot_id, env, name, status HAVING COUNT(*) > 1 LIMIT 1;
SELECT index_name, non_unique, seq_in_index, column_name, sub_part FROM information_schema.statistics
WHERE table_schema=DATABASE() AND table_name='permission_profiles'
  AND index_name='uk_profile_bot_env_default' ORDER BY seq_in_index;
```

The last query must return exactly `bot_id`, `env`, `is_default`, `status`
before 054 or `bot_id`, `env`, `name`, `status` afterwards, all with
`non_unique=0` and `sub_part IS NULL`. Stop on any other shape. Do not replay
the ALTER against a completed key.

SQLite startup applies 051 automatically after 050. The migration body runs in
one transaction: a guard `SELECT` rejects a pre-existing reserved-name row
before the `DROP INDEX`/`CREATE UNIQUE INDEX` pair, and a failed body leaves
the old index and all rows in place with no version-51 history record. If the
body completes but the version row is not written, retrying the same index swap
converges. Duplicate names in the same status (including deleted history)
abort the swap on either dialect; resolve them before retrying.

**PR #5458 draft compatibility.** Only this PR's MySQL 054 and SQLite 051
changed from the earlier slot design (commit `c69afc3c64`). Databases through
MySQL 053 / SQLite 050 upgrade normally. Check migration history, not just
profile data. If the earlier draft is recorded, do not replay this version or
edit the checksum: recreate disposable test databases. For retained data stop
the rollout, restore the pre-draft snapshot if no writes would be lost, or
use a separately reviewed forward migration preserving the original history.

Verification: the ordinary `bcs-db-migrations` suite covers the fresh, upgrade,
reserved-name-conflict and idempotent-replay paths on SQLite. The
`BCS_TEST_MYSQL_URL`-gated chain test covers MySQL in the full-chain CI job.
Real MySQL/OceanBase evidence is required before claiming the chain applies.

### Profile audit identity width (MySQL 055)

Apply `mysql/055_profile_audit_user_ids.sql` after 054 in the same write-stop
window, before enabling policy writes. It widens `permission_profiles.created_by`
and `updated_by` from 64 to 128 characters to retain the complete Provider
Owner ID (up to 128 bytes) on both first insert and update. It does not
change the name key or rewrite any policy value. SQLite already uses TEXT.
Keep the Provider `initialize` records in `bot_authority_changes` intact:
policy requests use their count to distinguish same-UUID registrations.

### Initializing missing `bot_policy` rows

Migrations 051/054 only make room for the dedicated profile; they do not create
policy rows. Existing Bots get their missing row from the maintenance backfill
(MySQL write-stop window) or the SQLite startup helper, both of which use the
same store implementation:

- `bcs-admin bot-policy backfill --sqlite-path <db>` is a dry-run that writes
  nothing and prints the environment, cursor and `scanned/missing/inserted/
  invalid` counts.
- Adding `--apply --maintenance` inserts only missing rows. The window must be a
  write-stop window: a page containing an invalid record (corrupt JSON,
  duplicate/escape-aliased keys, a tombstone, a duplicate profile or
  `is_default=1`) performs no writes and stops the command. Each apply page
  inserts in one Bot-locked transaction and verifies every inserted boolean in
  the same transaction; any anomaly rolls the page back and stops.
- The initial value is the CURRENT stored `visibility`: exactly `public` seeds
  `true`, everything else seeds `false`. Existing rows (including explicit
  `false`) are never overwritten, so a restart after an interrupted run is
  idempotent.
- Before switching traffic, rerun the dry-run from cursor 0 and require
  `missing=0` and `invalid=0`. A fresh database reports zero on both.

`DbBotPolicyStore::initialize_missing` is the SQLite-startup helper for that
flow (wired by the rollout task): it applies every page and then performs a
full dry-run verification, so a restart covers an earlier interrupted run and
an invalid row stops startup.

**Rollback boundary.** Once any Policy write has happened (backfill, SQLite
startup seeding or registration initialization), a build that does not know
`bot_policy` is no longer a rollback candidate: it would not preserve the
policy row, runtime isolation or the new admission rule, and must not touch the
upgraded data. A compatible rollback build must keep the same slot/index,
registration lifecycle and admission behavior. This branch has no such
previously released build to restore, and the isolated-environment rehearsal
(stop writes → upgrade → backfill/verify → switch → explicit close → compatible
rollback → reconnect → re-upgrade) could not be run here. The recorded status is
**兼容回退未演练**; keep maintenance mode and forward-fix instead. Disabling the
Owner entry or pausing admission is not a substitute for compatibility.

## Bot authority generated columns (MySQL/OceanBase 036)

The explicitly requested OceanBase compatibility correction keeps
`authority_owner_log` and `pending_log` on column-level
`CHARACTER SET utf8mb4 COLLATE utf8mb4_bin`. Their CASE expressions return
`to_id` / `bot_id` directly (or NULL), without expression-level
`CONVERT(... USING utf8mb4) COLLATE ...`, which was reported to cause OceanBase
schema errors. The owner/pending unique keys and their predicates are unchanged.

The original 036 is archived outside migration discovery, and the runner accepts
only its exact archived/current checksum pair without rewriting applied records.
This does not repair an already deployed schema or retry a partial migration.
Follow the [compatibility and repair guidance](reconciliation/bot-authority-generated-columns.md)
before changing a retained database.

## Schema Version Table

Both MySQL/OceanBase and SQLite use the same logical migration version model.
The shared record table is:

```sql
CREATE TABLE bcs_schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  dialect TEXT NOT NULL,
  checksum TEXT NOT NULL,
  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

Concrete column types may differ by dialect (`INT`/`VARCHAR`/`TIMESTAMP` for
MySQL, `INTEGER`/`TEXT` for SQLite), but the semantics must stay aligned.

## MySQL/OceanBase

`mysql/001_init_schema.sql` is generated from the sanitized online BCS schema.
It intentionally removes:

- runtime data and current `AUTO_INCREMENT = ...` values
- environment-specific database names, hosts, and datasource names
- OceanBase physical placement options such as `AUTO_INCREMENT_MODE`,
  `ROW_FORMAT`, `COMPRESSION`, `REPLICA_NUM`, `BLOCK_SIZE`,
  `USE_BLOOM_FILTER`, `TABLET_SIZE`, and `PCTFREE`
- non-business repro or legacy tables that are not referenced by BCS stores
- non-English SQL comments and schema comments

BCS does not auto-apply MySQL/OceanBase migrations at service startup. For
deployment-controlled changes, use `bcs-admin db migrate --dialect mysql
--emit-sql` and apply the emitted SQL through the DBA/deployment process.

`bcs-admin db migrate --dialect mysql --check-files` performs static validation
of the local migration files. `--check-db` connects to the configured
MySQL/OceanBase datasource, reads `bcs_schema_migrations`, and compares the
applied version/name/dialect/checksum records with the selected local migration
files without applying DDL. `--apply` executes pending migrations against the
configured datasource after an interactive `y/N` confirmation. Pass `-y` or
`--yes` to skip the prompt for scripted environments.

The baseline SQL creates `bcs_schema_migrations` and records version `1` after
all schema objects are created.

### Interrupted MySQL DDL

MySQL 8 InnoDB atomic DDL applies to one supported statement, not a whole
migration file. DDL implicitly commits, so wrapping multiple ALTER/CREATE
statements in a transaction cannot make the migration all-or-nothing. See the
[MySQL atomic DDL documentation](https://dev.mysql.com/doc/refman/8.0/en/atomic-ddl.html).
For example, 028 has five DDL statements: earlier statements can remain applied
when a later statement fails. The runner reports the failing statement number
and records the migration only after every statement succeeds. It does not
automatically resume a partially applied MySQL migration. `--check-db` compares
migration records, not the physical schema.

Before applying DDL to retained data, take a recoverable backup and rehearse on
a representative database. Index creation and ALTER may require metadata locks
and substantial time or disk space; online DDL does not eliminate those costs.
Complete the migration before deploying code that requires the new schema.

If an apply is interrupted, stop the rollout and inspect `SHOW CREATE TABLE`,
`SHOW INDEX` and `bcs_schema_migrations` against the unchanged migration file.
Include the failing statement in this inspection: a lost connection does not
prove that the server rolled it back. Do not blindly replay the file or ignore
duplicate-column/index errors. Use the reviewed DBA/deployment process to apply
only the missing changes, checking column definitions and index order as well
as object names. Only after the entire target schema is verified may that
process insert a missing success record using the original version, name,
dialect and checksum reported by `--check-db`, then rerun `--check-db`.
Do not rewrite existing records or drop applied objects merely to make replay
pass. If completion is unsafe, use the planned backup recovery procedure.

## Baseline column ownership

The explicitly requested 001 cleanup removes these duplicate definitions from
the active baseline. Their existing incremental migrations own the additions:

| Table | Columns removed from 001 | Owning migration |
| --- | --- | --- |
| `bcs_group_participants` | `tags_json` | 011 |
| `bcs_group_participants` | `message_view_scope` | 020 |
| `bcs_group_sessions` | `message_visibility_version` | 020 |
| `bcs_messages` | `visibility_domain`, `audience_kind`, `audience_actor_ids_json` | 020 |

Git history shows the five visibility columns were added to 001 by
`7ed95c4d4f`, together with migration 020. `tags_json` was already in the initial
001 (`eafb67756d`) but was also added by 011. No other later ADD COLUMN duplicates
were found in 001. The original baseline remains byte-for-byte in
`legacy/mysql/001_init_schema.sql`; the exact historical checksum compatibility
is documented in the [deployment guide](reconciliation/human-input-index-size.md).
This file cleanup does not execute DROP COLUMN or rewrite deployed records.
The subsequent MySQL syntax correction also archives the original 011/020
files and removes their unsupported ADD COLUMN guard, as documented in the
[syntax compatibility guide](reconciliation/mysql-syntax-compatibility.md).

Follow [the committed-migration rule](../AGENTS.md#freeze-committed-migrations):
new columns belong in a new migration with a unique later version. Do not add
them to a committed migration or maintain 001 as a current-schema snapshot.

## Fixed Loop MySQL verification

The focused Fixed Loop contracts run against a disposable MySQL 8.4 database
through the production DB plugin. They certify the consolidated 028 migration and
its repository consumers. They do not certify a fresh installation of the
entire historical migration chain.

```bash
# Set BCS_TEST_MYSQL_URL to a disposable database with no collaboration tables.
cargo test --package bcs-admin fixed_loop_migration_applies_to_real_mysql -- --ignored
cargo test --package bcs-collaboration-store --test mysql_store real_mysql_fixed_loop_snapshot_and_rerun_contract -- --ignored
```

The first test uses the four original table CREATE statements from 001 and the
actual 028 migration executor. It covers empty tables, legacy v1 rows,
column types, Run/Session recovery indexes, the checkpoint table and its index, early/late failed DDL without a
success record, repeated apply planning, and checksum mismatch rejection. The
Store test uses the documented
pre-Loop physical-schema fixture, then applies 028 unchanged. Text and Prepared
protocols cover immutable snapshot round-trip, environment isolation, changed
current Definitions, concurrent Chat/Service reruns, complete plan copying,
activation exactly once, and rollback when snapshot insertion fails. They also
cover saved Judge input/lease fencing, immutable opening/dispatch checkpoints,
dispatch send markers, concurrent ACK/expiry fencing, and concurrent fixed-ID
message writes without extra sequence allocation. Tests
refuse existing owned tables and clean up only tables they create.
Both commands are wired into the MySQL service steps in `unit-tests.yml`.

The duplicate 016 files have been consolidated into one active migration as an
explicitly authorized exception for PR #2339. That release validated the
001–028 chain; it did not add an automatic upgrade for either earlier split-016
lineage. Once merged, subsequent schema changes follow the migration freeze rules
in `src/bcs/AGENTS.md`.
Both original files are preserved byte-for-byte under `legacy/mysql/`, outside
migration discovery. Existing split-016 records are rejected with a specific
reconciliation diagnostic; the runner does not silently accept or rewrite
one old record as the complete merged migration. Follow the
[016 reconciliation guide](reconciliation/016-session-callback-and-chat-runs.md)
for an existing deployment's explicit reconciliation.

The 001/008 HumanInput index definitions use a 700-character prefix and the
complete static `--check-files` gate passes. Their original files are archived
under `legacy/mysql/`; the runner recognizes the documented historical checksum
pairs without rewriting old records. Existing tables and indexes are unchanged.
See [HumanInput index compatibility](#humaninput-index-compatibility).
The unsupported `ADD COLUMN IF NOT EXISTS` syntax in 002/007/011/013/015/017/018/020
has been corrected to `ADD COLUMN`. Original files are archived and only the
documented exact checksum pairs are accepted without rewriting old records.
See the [syntax compatibility guide](reconciliation/mysql-syntax-compatibility.md).
The disposable MySQL 8.4 full-chain test covers 001–029, repeated apply and
an upgrade from 020 with archived checksum records. It runs before the other
MySQL CI contracts and leaves the test database empty:

```bash
cargo test -p bcs-admin full_mysql_migration_chain_applies_and_preserves_history -- --ignored
```

This replaces the earlier 002 syntax blocker. Actual deployment-specific
schema/history reconciliation, OceanBase and full product release validation
remain tracked by FL-28/FL-29; static validation alone is not execution evidence.

For an existing deployment whose pre-Loop table structure has been verified,
028 can be checked/applied as a selected additive migration using the existing
`--only 28` workflow. The selection does not certify the complete history or
permit enabling v2. Either historical split-016 lineage still requires the
documented reconciliation; production rollout must satisfy the full release
gates.

## HumanInput index compatibility

The non-unique index in active 001/008 uses:

```sql
KEY `idx_human_input_scope_status`
  (`reply_scope_key`(700), `status`, `deadline_ms`, `created_at`)
```

Both `VARCHAR(768)` columns and full `UNIQUE(active_slot_key)` are unchanged.
No numbered migration drops or rebuilds an existing HumanInput index. Fresh
MySQL installations use the latest 001–029 chain; 001 and standalone 008 already
create the prefix index. Historical 001/008 checksums remain recognized without
rewriting their records, but accepting history does not inspect the live index.

If deployment reports `ERROR 1071: Specified key was too long`:

1. Check the failing statement and use `SHOW CREATE TABLE bcs_human_input_requests`
   (if the table exists) and `SHOW INDEX FROM bcs_human_input_requests` to inspect
   the actual engine, charset, column types and index parts. This scope-index fix
   must not be applied blindly to a different oversized index.
2. For a fresh or failed CREATE, use the current 001/008 definition above. The
   prefix applies only to `reply_scope_key` in this **non-unique** lookup index;
   keep the full `active_slot_key` unique index and both column lengths unchanged.
   Resume through the migration runner after checking the partial schema/history.
3. For an existing populated table, leave a working index alone. If that index
   blocks a planned charset/schema change, back up and arrange a DBA-reviewed
   maintenance window. Only then replace it with the prefix form; the operation
   can build an index and wait for locks even when online DDL is supported:

   ```sql
   ALTER TABLE bcs_human_input_requests
     DROP INDEX idx_human_input_scope_status,
     ADD INDEX idx_human_input_scope_status
       (reply_scope_key(700), status, deadline_ms, created_at);
   ```

   If the index is absent, use only `ADD INDEX`. Choose the DDL algorithm/locking
   mode supported by the target MySQL/OceanBase version; do not run this example
   automatically during startup or every deployment.
4. Verify prefix length 700, unchanged full slot uniqueness and exact-scope query
   results, then retain the change evidence separately. Do not rewrite migration
   checksums or mark failed migrations successful.

The automatic index replacement drafted as MySQL 028 in this PR was removed.
The latest MySQL chain ends at 029. A retained database that recorded that draft
keeps its record and index; `--to 27 --check-db` can inspect the selected chain,
while an unrestricted history check rejects its conflicting migration identity. Do not delete or
rewrite the record to silence that diagnostic.
See the [history and index guide](reconciliation/human-input-index-size.md).

```bash
cargo test -p bcs-admin human_input_index_migrations_apply_to_real_mysql -- --ignored
```

The test uses a disposable `BCS_TEST_MYSQL_URL`, executes corrected 001 and
standalone 008, and checks prefix collisions, full slot uniqueness and retained
historical records. The full-chain test validates all 29 active migrations.


## SQLite

SQLite local mode uses `crates/bootstrap/bcs/src/migrations.rs` for fresh
database bootstrap. The bootstrap DDL mirrors the public baseline schema in a
SQLite-compatible form.

The startup runner executes SQLite schema work in this order:

1. Ensure `bcs_schema_migrations` exists.
2. Create missing tables for fresh local databases.
3. Run SQLite-specific versioned migrations in numeric order.
4. Create missing indexes after versioned migrations have run.

Each migration is recorded only after all of its steps succeed. Re-running
startup must be idempotent, and checksum mismatches fail startup.

The current SQLite migration chain records consecutive versions `001` through
`048` (48 versions total).
Versions whose schema is already created by the startup bootstrap record
progress as no-ops; version `007` repairs the HumanInput output metadata on
existing databases, versions `008` and `009` add their tables through the
additive bootstrap DDL, version `010` migrates Eventing endpoint storage to
plaintext, version `011` adds Group opening-message configuration, versions
`012` and `014` record progress for the task-mode and internal-attribute Bot
columns added through the additive bootstrap DDL, version `013` adds the
edge-permission tables, version `015` adds per-participant provider routing
tags, version `016` records parity for SQLite's already unbounded `TEXT`
session identifiers, version `017` adds activation-aware callback lease columns
plus the periodic recovery index, version `018` adds State Machine Run lineage,
activation identity, and the unique direct-rerun constraint, and version `019`
adds the request-level one-shot opening-message override column. Version `020`
repairs invite-code identity, and `021` adds Human participant visibility.
Versions `022`–`027` add delivery queues, policy and query indexes; `028` adds
the per-Bot Provider webhook endpoint, and `029` adds
the fixed Loop snapshot plan, progression/session recovery indexes, saved
failure/Judge state and opening/dispatch checkpoints in one migration.
Version `030` adds Provider identity, delivery mode and webhook metadata to Bots,
with a unique environment-scoped Provider/ref index and no new table.
Versions `031`–`047` are described in their feature sections in this document
(delivery session lookup, group context presets, message activity indexes,
catalog labels, distributed immutable objects, among others). Version `048`
retires the two legacy friendship tables; see
[Retiring the legacy friendship tables](#retiring-the-legacy-friendship-tables-sqlite-048--mysql-050).

Versions `001`–`021` are defined in Rust. Independent SQL files were introduced
for `022`–`027` by the message congestion-control change; the runner loads them
explicitly with `include_str!`, rather than discovering a directory. `028`
adds the Provider webhook column. `029`
also has a SQL file; its Rust runner checks eight columns before adding them
and executes four idempotent index statements and the checkpoint table CREATE
(13 statements total). The checkpoint table CREATE includes all eight progress,
dispatch and recovery columns; no separate completion migration is needed.
A missing SQL file for an
earlier version therefore does not imply a missing
migration. `SQLITE_VERSIONED_MIGRATIONS` and its dispatch in
`crates/bootstrap/bcs/src/migrations.rs` define the complete chain; frozen DDL
and guarded schema operations are in its `migrations/` modules.
Future schema changes should use later numeric versions.
Do not add pre-open-source local schema repairs to the baseline migration.
Pre-baseline local SQLite files are not a compatibility target; recreate them
from the current bootstrap schema if needed.

BCS startup auto-runs the SQLite migration runner when
`[database].type = "sqlite"`. The same runner is also available manually:

```bash
# Infer the SQLite path from [database.sqlite].path
cargo run --package bcs-admin -- --config-dir configs db migrate --check-db
cargo run --package bcs-admin -- --config-dir configs db migrate --apply

# Or target a specific SQLite file
cargo run --package bcs-admin -- db migrate --dialect sqlite --sqlite-path ./bcs.db --check-db
```

For SQLite, `--emit-sql` is diagnostic output only. The real runner applies the
code-defined SQLite migration steps.

## Dialect Parity

The original documentation called for matching numbers. The implementation
did not preserve that convention: SQLite-specific repairs, bootstrap-owned
changes and different grouping/order produced separate histories. For example,
SQLite `002` repairs channel-binding audit timestamps, while MySQL `002` adds
message ownership; SQLite `010` repairs Eventing endpoint storage, while MySQL
`010` adds Group opening messages. Number equality is not a schema-parity check.

Preserve the committed identifiers and records in each dialect. Do not renumber
historical migrations to align them. Track logical schema changes using the
following mapping and verify both implementations. New migrations use the next
available number in their own dialect and document the corresponding change.

| Logical change | MySQL | SQLite |
| --- | --- | --- |
| Initial schema | 001 | 001 + bootstrap |
| Message ownership | 002 | bootstrap column repair |
| Organizations, collection, collection timestamp, Session files | 003–006 | 003–006 + bootstrap |
| HumanInput output metadata / requests | 007 / 008 | 007 / 008 |
| Eventing tables | 009 | 009; SQLite-only endpoint repair 010 |
| Group opening message | 010 | 011 |
| Participant tags | 011 | 015 |
| Session identifier width | 012 | 016 (TEXT parity record) |
| Bot task modes / internal attributes | 013 / 015 | 012 / 014 + bootstrap |
| Edge permissions | 014 | 013 |
| Callback lease / Direct Chat runs | merged 016 | 017 / bootstrap |
| Rerun lineage / opening override | 017 / 018 | 018 / 019 |
| Invite codes | 019 | bootstrap + 020 identity repair |
| Human participant visibility | 020 | 021 |
| Delivery queues, policy and query indexes | 021–026 | 022–027 |
| Per-Bot Provider webhook endpoint | 027 | 028 |
| Fixed Loop plan, recovery indexes, failure/Judge state and opening/dispatch checkpoints | 028 | 029 |
| Bot-owned Provider identity, delivery mode and webhook metadata | 029 | 030 |
| HumanInput index prefix | 001/008 for fresh databases; manual repair if required | no equivalent MySQL index-size limit |

The committed-migration freeze also applies to historical migration bodies in
Rust; do not bypass it by adding a column to SQLite bootstrap or an old function.

## Seed Data

Migrations are for DDL and necessary data backfills only. They should not create
default bots, service groups, templates, demo accounts, or test fixtures.

Seed data belongs in a separate seed path or command, for example:

- `src/bcs/seeds/`
- `scripts/dev-seed-*`
- `bcs-admin seed`

## Rollback

Fixed Loop schema is delivered by MySQL `028_fixed_loop_runtime.sql` and SQLite
`029_fixed_loop_runtime.sql`. The nullable `failure_action`
column records `retry` or `fail_run` with the Failed-attempt CAS, and is cleared
by the retry CAS. Apply this DDL before starting the new runtime, including v1
traffic with the experimental scanner disabled. SQLite bootstrap checks for the
column before adding it so migration replay is safe. Legacy NULL values are
preserved and cannot be proactively recovered by guessing a policy. No backfill
or cross-node transaction is required for this decision. Downgrade may retain the column;
concurrent old/new writers are unsupported because old writers do not maintain
this decision. Drain active Runs before downgrade; do not resume old-writer
failures with the new scanner without reconciling their saved failure facts.

The same migration also adds Node `runtime_phase` and the Judge
`recovery_lease_owner`, `recovery_lease_token`, `recovery_lease_until_ms` fields.
New rows start without a phase or lease and token zero. A saved artifact alone
does not backfill `judging` for old rows. The normal Judge path also requires these
columns, even with the scanner disabled. FinishJudge commits its Node result,
Judge audit and optional public Event in a single local transaction. Drain active
Runs before downgrade; old writers do not participate in this fencing contract.
SQLite 029 includes the full schema in this PR. Once merged, later schema
additions use a new version. Earlier Loop development drafts are outside the
automatic upgrade scope; normal migration identity validation remains enabled.

The same migration creates `bcs_collaboration_delivery_checkpoints` for the rendered
opening payload and its history barrier. Apply it before normal v1/v2 startup;
existing Runs are not backfilled from today's Group configuration. Opening
history uses the existing `bcs_messages.message_id` primary key with
`message_id = client_msg_id = {run_id}:000-panel`, without adding a Message
column or a distributed transaction. A legacy history row may retain its old
message ID when its client key and exact payload already match. The checkpoint
table may remain on downgrade; drain active Runs because old binaries neither
save nor honor this startup checkpoint.

Bot dispatch uses the same checkpoint table, adding Node/attempt, original
deadline, lease owner/token/until and saved error columns. Its Run lookup index is
`(env, aggregate_id, operation_kind, status)`. The immutable payload contains the
rendered request and target reference, excluding URLs, credentials and forwarding
headers. A durable send marker precedes IO; recovery can send an unsent Pending
request, but never replays Delivering. ACK and ambiguity expiry each use a small
checkpoint/Node transaction. Expiry records the existing failure decision and
retires the checkpoint, without overriding an accepted request or saved artifact.
The fallback dispatch deadline does not enable timeouts on accepted Nodes whose
timeout is disabled. Apply this migration before normal v1/v2 dispatch even when the
scanner is off; old writers do not honor this send barrier. No new migration
version or baseline column was added for this slice.

The same migration adds the experimental State Machine progression index.
The `(env, status, record_status, run_id)` index supports
bounded active-Run cursor scans without sorting all historical Runs. Apply it
before enabling the experimental scanner; downgrade can retain this index.
There is no new progression state table or data backfill.

Terminal Service Session recovery is also included in MySQL 028 / SQLite 029.
Its `(env, session_kind, status, session_id)`
index supports bounded Running Session scans without sorting historical Sessions.
Apply before enabling the experimental scanner; downgrade may retain the index.
Completion uses the existing Run `session_activation_count` and Session
`activation_count`, without a cross-Run/Session transaction or new state column.
Runs lacking saved activation metadata are excluded from proactive recovery and
cannot complete a Service Session through the guarded State Machine path.

Terminal IM uses the same checkpoint table with nullable `progress_json`
(JSON on MySQL, TEXT on SQLite) and the bounded pending-page index
`(env, operation_kind, status, aggregate_id)`. Other operation kinds leave progress
NULL. The immutable payload freezes the original target set, text, activation and
deadline; progress records cleanup and each recipient's send/ack state. MySQL 052
and SQLite 049 add `progress_version` as the progress CAS counter, so an update
no longer compares `progress_json` in SQL. The normal path saves this intent
before completing the Service Session, even when the scanner is disabled. Apply
this schema before starting this binary; already completed historical Sessions
are not backfilled. SQLite 029 creates these fields together with the checkpoint
table; no whole-workflow transaction is needed.
The new scanner preserves unknown sends without replay and fences old activations;
downgrade must drain pending IM as well as active Runs.

Missing startup recovery stores its typed `startup_failure` fact in the same
checkpoint table, with no schema change. The conditional Run failure and this
fact commit together only on the failure path; normal startup adds no writes.
The fact authorizes snapshot-less completion of the original failed Service
activation and is not a delivery operation. Keep it until Session completion
and the applicable audit retention boundary; do not infer it from error text.

Control-query optimization adds MySQL `025_delivery_pending_abort.sql` and
SQLite `026_delivery_pending_abort.sql`. Apply before the new worker starts;
SQLite applies it through bootstrap, remote databases require deployment DDL.
This adds only the `(env, status, abort_request_id, delivery_id)` index. Existing
run/cancel deadline indexes are reused. A binary downgrade can retain this index;
there is no data backfill or additional persisted delivery state in this migration.

Delivery worker optimization adds MySQL `023_delivery_worker_queries.sql` and
SQLite `024_delivery_worker_queries.sql` (dialect numbering differs due to the
earlier SQLite-only history). Apply before the optimized worker starts. The new
`downstream_run_id` column is a derived index projection of transport JSON, not
a new logical run identity. Older binaries do not maintain this projection;
mixed-version concurrent writers are unsupported, and a downgrade/re-upgrade
requires a reviewed alias-projection reconciliation before resuming the worker.

Migrations are forward-only. If a production migration must be reverted, author
a reviewed paired revert migration or DBA change plan. Automatic rollback is not
provided.

## A2A Card and task bindings (MySQL/SQLite 039)

`039_bot_a2a.sql` is the first published A2A migration. It adds only
`agent_card`, nullable `agent_card_url` and `agent_card_revision` to `bcs_bots`,
and creates `bcs_a2a_tasks`, `bcs_a2a_run_bindings` and `bcs_a2a_contexts`.
Every new table has an auto-increment `id`, `gmt_create` and `gmt_modified`.
Remote Task identity is unique in tasks; multiple Run bindings may reference it
through a foreign key. Context scope fields are explicit, not opaque JSON.

The feature's uncommitted drafts were consolidated after upstream reserved
versions through 038. Existing upstream migration bodies and identifiers are
unchanged. Fresh databases create the final schema directly, with no temporary
A2A tables, discarded columns or destructive replacement step.
The requester permits discarding old local A2A draft data: rebuild those
disposable databases rather than editing migration history. This does not supply
an upgrade or downgrade path for retained draft data. Trial services have not
been migrated by this source change.

See repository-root `docs/specs/a2a/task-bindings-v1.md` for query/write costs and
`docs/specs/a2a/minimal-card-registration-v1.md` for Card registration/refresh.

## Bot avatar column (MySQL/SQLite 040)

`040_bot_avatar.sql` adds only the nullable `bcs_bots.avatar_url TEXT NULL`
column in both dialects, keeping the version numbering aligned at 040.
There is no backfill and no default: existing Bot rows keep NULL, and the
column is written only when an avatar is stored. Apply remote DDL before
rolling out binaries that read the column; SQLite bootstrap applies the
migration automatically on startup. A downgrade may retain the column.

## Versioned login sessions (MySQL/SQLite 042)

Version 041 remains owned by the upstream `group_agent_cards` migration; its
DDL and history must not be changed. This unmerged OAuth migration follows it
as version 042 in both dialects. Disposable databases created from the earlier
feature-branch 041 OAuth migration must be rebuilt; retained databases require
a separately reviewed upgrade plan, not edited migration history/checksums.

`042_auth_session_version.sql` adds the strict versioned login-session columns
to `bcs_user_identities`: nullable `session_id`, non-null `session_revision`
(default 0), and the `session_expires_at` BIGINT/INTEGER Unix-seconds column
used for dialect-neutral expiry comparisons. The legacy `token_expire_at`
datetime column is kept in lockstep only for legacy tooling. Session scope
stays `(user_id, auth_source, env)` via the existing `uk_user_id` unique
index; the migration adds no index, table, or cache, and every session
operation remains exactly one SELECT or one conditional UPDATE.

Historical opaque browser tokens are invalidated on purpose: the V1 API auth
chain resolves sessions only by token hash + revision under scope, never by
the legacy token, so the migration clears `token`/`token_expire_at` exactly
once (spec §8.5/§9). The clear is guarded by the recorded version-42 migration
row — never by column guards — so re-running migrations never invalidates
live sessions a second time. Fresh databases go through the same body: the
columns are added by the chain's version-42 step, keeping fresh and upgraded
schemas identical. SQLite splits the file with the shared
`split_sql_statements` splitter and column-guards each `ADD COLUMN` so a
partially applied step resumes cleanly; bcs-admin applies the MySQL file and
records the version plus the file checksum itself.

**MySQL strict mode is mandatory for these deployments.** The session token
hash persisted under `token` (and the new `session_id`) is exactly 64
characters — SHA-256 hex in the pre-existing `varchar(64)` column, with
zero headroom. A permissive (non-strict) SQL mode silently truncates longer
values instead of failing the write, which a deployment must never accept:
a truncated stored hash no longer certifies the credential it was written
for. Provision the database with a strict SQL mode (e.g.
`STRICT_TRANS_TABLES`) and keep statements that would overflow failing
loudly.

### Rollout runbook (V1 API auth chain, 2026-11)

Order is mandatory; jumping ahead of either the config preparation or the
drain step leaves a window with no trusted writer (see
`api-contracts/v1/authentication/contract.md` §4):

1. **Prepare the required configuration OFFLINE first.** Add `[api.auth]`
   (chain + per-source tables, secrets as logical `[secret]`-backend
   references) and verify the logical secrets resolve in your secret backend
   BEFORE touching any instance. Do this while the old writers are still
   running: once they are drained, a missing or mis-typed section leaves the
   deployment without any BCS at all.
2. **Block / drain old writers.** Stop or drain every instance that still
   runs a pre-2026-11 binary writing sessions through the unconditional
   `update_token` path — the legacy `/auth/*` entry included. Mixed
   old/new writer binaries against one shared session store are NOT a
   supported upgrade path and not an allowed canary shape.
3. **Schema upgrade.** Apply the migration chain through
   `042_auth_session_version`. Only sessions are invalidated
   (`token`/`token_expire_at` cleared exactly once by the guarded body);
   identity rows and user assets are never deleted.
4. **Deploy the fixed writers.** All instances now run binaries whose two
   entries (legacy `/auth/*` and V1 `/openapi/v1/auth/*`) share the one
   strict engine; the legacy entry keeps its response shapes, not its old
   safety weaknesses.
5. **New login.** Pre-upgrade sid-less sessions are rejected by design;
   re-login is the recovery path, so announce it before step 2.

### Rollback runbook

- **Removing `[api.auth]` is not a rollback.** This build and later ones reject
  an absent section at startup (`InvalidConfig("api.auth is required for V1
  server startup")`); the raw parser/offline admin path is the only place an
  absent section remains representable. Prefer rolling back to a known-good
  build that accepts the SAME explicit config and secrets. If a compat-capable
  older build must be restored, it is version-bound: provide its own required
  config and secrets, and never restore a pre-2026-11 binary that writes
  sessions unconditionally or accepts sid-less JWTs.
- **To close only the V1 OAuth lifecycle**, keep an explicit gateway-only
  `[api.auth]` with `chain = ["gateway"]` and the required
  `[api.auth.gateway].signing_key_secret`. Remove OAuth-only public fields
  (`public_base_url`, `session_signing_key_secret`, `success_redirect_path`,
  `session_idle_timeout_minutes`) and `trusted_browser_origins` from the final
  merged section; gateway-only configuration rejects them. After restarting,
  V1 URL/callback/refresh/logout must return `auth_not_configured` 404, while
  V1 `/user` still accepts a valid Gateway Human. Legacy OAuth is unaffected:
  it is a separate chain and is not closed by this step.
- **To close ALL OAuth lifecycle writers**, also remove `[auth.oauth]` and
  remove `oauth_session` from the legacy `[auth].chain` (retain the deployment's
  explicitly approved non-OAuth sources), or block and drain both route
  families at ingress before any binary rollback. Closing legacy OAuth is a
  separate action from gateway-only `[api.auth]`: the V1 section never controls
  the legacy entry. Account for base/overlay
  merging: deleting an overlay key does not erase a base-file provider table.
  After restart, verify URL/callback/refresh/logout are unavailable on BOTH
  route families. Disabling routes alone does not revoke existing sessions
  or invalidate offline JWT readers; apply the deployment's session-revocation
  procedure as needed. Group-session signing and the `friend_auth_sync`
  resigner retain their independent configuration/secret contracts.
- **Never roll binaries back across the writer boundary.** Binary rollback
  must be coordinated with the configuration AND the JWT/schema
  compatibility policy: the `session_id`/`session_revision` columns and
  the sid/revision session JWT contract persist through downgrade, so a
  rollback target must still read them (or refuse sessions outright);
  binaries that write sessions unconditionally must never be re-enabled.
  If only such a binary remains, keep the OAuth entry closed, revoke
  related sessions, and run gateway-only.
- **Re-login after restore.** Rolling forward or back invalidates
  pre-upgrade sid-less sessions in both directions; after restoring the
  fixed writers + `[api.auth]`, users re-login through the new chain.

## Group Context presets

SQLite `044_group_context_preset.sql` and MySQL/OceanBase
`mysql/046_group_context_preset.sql` add the Group preset definitions and the
`created_from_preset` flag on context versions. Existing contexts read as `false`.
Apply remote DDL before starting the new server. SQLite applies its migration
during startup.

The preset table uses an auto-increment primary key, a unique Group/name pair,
and creation and modification timestamps.

## Channel session routes

Apply [MySQL 056](mysql/056_channel_routes.sql) before deploying any Channel
server. SQLite bootstrap applies
[052](sqlite/052_channel_routes.sql). The new `bcs_channel_routes` table starts
empty and requires no backfill. Its primary key selects one override per
conversation scope and its unique Session key prevents cross-group reuse.
Complete the rollout on all replicas before using
[session switching](../docs/channel-group-sessions.md#switching-a-bot-binding-to-an-existing-chat).
Restore default routes before rollback. Older servers ignore this table.
