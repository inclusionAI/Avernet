# Approval snapshot migration handoff

The engine owns unreleased snapshot migration **v37**; ClawWeb's migration numbers are not engine markers.
Published v36 owns the retry_epoch/state_json closeout fence and must not be
renamed or replaced. This old checkout may register a v35 -> v37 gap; when
integrating onto current dev, retain its existing v36 and append v37. This is a
source change, not a deployment claim.
This migration only adds `params_json`, `input_json`, `input_snapshot_at`,
`notification_ids`, and `notification_names` to `approval_cards`. It never
backfills historical cards or changes existing snapshot values/NULLs.

## Manual DDL and runtime

Use `scripts/sql/migrate_v37_sqlite.sql` (or the MySQL SQL with the owning
extension) once after the published v36 fence with all five columns absent. Then
start the matching runtime. Do not manually insert a schema version and do not
rerun the manual ALTERs. For partial installation or a shared database already
migrated by ClawWeb, run the matching SchemaMigrator directly instead.

For this exact migration only, the migrator validates existing columns, adds
only missing columns, rechecks the complete schema, then records v37. Subsequent
starts do not reapply or rerecord it, but still validate the actual five-column
metadata. A ledger marker alone cannot attest MEDIUMTEXT capacity. A shared `schema_version` ledger can have
higher or colliding ClawWeb numbers: only the exact engine version + description
marks this migration complete. This exception never reruns historical engine DDL.
Unrelated columns/owner entries are untouched.

Compatible columns must be ordinary/writable, nullable, and default to SQL NULL
(an omitted default is allowed). SQLite text columns must be TEXT. In MySQL, `params_json` and `input_json`
must be MEDIUMTEXT (a TEXT-capacity installation is rejected), and the two
notification columns must be TEXT. The timestamp must
be INTEGER/BIGINT in SQLite or signed BIGINT in MySQL (display width allowed).
SQLite `PRAGMA table_xinfo` also rejects primary-key/hidden/generated columns;
MySQL `SHOW COLUMNS` validates Null/Default/Extra/Key. Incompatible types,
non-NULL defaults, generated columns, unknown DDL, metadata/permission/connection
errors, failed ALTERs and failed ledger writes throw; no broad duplicate-error
catch or silent DDL-denied success is used.

SQLite rolls back failed migration transactions. MySQL DDL may survive a failed
transaction: fix the cause and rerun runtime validation; only a complete,
compatible installation may be recorded. Public taskguard has no bundled
MySQL/ZDAS adapter; its MySQL support here is the SQL/IDatabase contract for a
host-supplied adapter, not a production connection/deployment claim.

## Creation contract

Direct/API writers persist the actual resolved notification list separately from
approvers; it does not grant approval authority. Missing `notificationIds` means
SQL NULL (unknown), never guessed approvers. A host executor must explicitly send
its actual resolved defaults. Explicit empty card-web lists and CSV-delimiter
injection are rejected; names are paired before blank IDs are filtered.

Pending reuse is immutable: unknown+unknown or the same exact ID/name pairs only
(pair-preserving reordering is allowed). Known mismatch, swapped names, incomplete
historical pairing, or known/unknown transitions require explicit reconciliation.
Direct mode throws `NOTIFICATION_RECIPIENTS_RECONCILE_REQUIRED`; the API server
must return HTTP 409. Callers must stop delivery on any persistence failure. No
substring/leading-zero identity inference, snapshot refresh or NULL backfill occurs.
Pending creation is serialized by the write transaction; MySQL-compatible writers
lock the owning `flow_runs` row before the pending lookup, so concurrent workers
reuse the committed pending card or fail without inserting a second pending row.
In direct mode the same transaction checks the shared audited-retry mailbox
before pending reuse or insert. A `v2_managed` owner blocks both, including when
the parent row is missing. The reserved `audited-retry-card-web` delivery mode
is neither writable nor reusable by this path. An older schema with no mailbox
still permits ordinary creation.

Direct creation captures trusted `flow_runs.params_json`/`input_json` in its
transaction. API creation sends notification fields only: source JSON and snapshot
timestamps NEVER cross the request boundary. Each field has a 16,777,215 UTF-8-byte
budget before parsing AND after sanitizing, depth64/node16384 limits, recursive
runtime-envelope removal and credential-key redaction. Business `ticketId` and
`ticket_id` survive. Oversized/invalid/unavailable fields are NULL, not truncated;
source-row absence yields three NULLs, while any database read/write failure
rejects. Valid >64 KiB inputs are stored intact. Historical cards remain untouched.

Terminal history retention requires the persisted card identity and strict
callback CAS described in [round binding](card-web-approval-binding.md); do not
remove that safety boundary to shrink the patch. Legacy unbound waits require
original-owner reconciliation before rollout, never automatic latest-card inference.
The public executor/poller remain host-provided community stubs.

## Focused verification

Run `node --import tsx --test tests/db/approval-card-snapshot-migration.test.ts`
with an existing tsx installation. The suite uses real SQLite for a full
historical schema → manual SQL → two file reopen/runtime migrations, partial
installation, fresh upgrades, NULL preservation, and incompatible/error cases.
MySQL tests are strict interface/DDL simulations, not live database tests.
