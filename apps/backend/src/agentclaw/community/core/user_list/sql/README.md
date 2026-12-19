# Shared-table membership migration

`2026_07_23_entity_user_list.sql` creates the current model for a new database;
`2026_10_22_membership_scopes.sql` is a one-time, offline-reviewed migration template
for an existing legacy table. Neither is an automatic runtime migration.

Before execution, inspect the real table using SHOW CREATE TABLE, SHOW INDEX and
information_schema.COLUMNS. Verify full-length composite unique-index support,
column charset/collation, engine/row-format/index byte limits, existing index names,
server DDL atomicity, and migration lock/online-DDL behavior. Source VARCHAR(1024)
plus scope columns can exceed ordinary MySQL index-byte limits; SQLite success or
an old CREATE script does not prove this ALTER is supported. Do not shrink paths,
use a unique prefix index, or change legacy entity_id collation to make it pass.
If the target rejects the full key, stop for a concrete reviewed storage/index plan.

Back up schema and rows before an approved migration. Pause membership writes,
apply the verified ALTER and compare all old rows/IDs/values and counts. Existing
rows receive subject_type=user and bot_type=all. Deploy all related readers and
writers before permitting department or Bot-specific records: old processes ignore
these dimensions and can misread/delete/upsert new records. The same requirement
applies to ad-hoc operations and external consumers.

User and department reads, candidate lookups, deletes and upserts use normal
string comparison under the existing entity_id column/index collation. On a
case-insensitive collation, paths differing only in case identify the same
membership within one scope; an upsert is idempotent and deletion accepts either
spelling. No binary cast or Python spelling-conflict check is applied. SQLite's
default collation is case-sensitive; tests use an explicit NOCASE fixture to
verify case-insensitive behavior without changing the production schema.

Rollback is not a blind code downgrade. Pause writes and identify new-scope records
and collisions that would violate the old three-column unique key. Preserve a
backup, obtain approval for any record disposition, and restore compatible data and
schema before re-enabling an old process. No automatic DELETE or DROP rollback is
provided. Removing a rule affects future eligibility, not already-issued tokens.

## `business_ext` column migration (`2026_12_11_bot_scale_business_ext.sql`)

`2026_12_11_bot_scale_business_ext.sql` adds the nullable `business_ext VARCHAR(2048) NULL`
column used by Bot-scoped allowlists (such as `user_list_type='service_bot_scale'`,
`subject_type='bot'`, `entity_id='{bot_id}:{entity_id}'`, `business_ext='{"capacity": 32}'`).
The column is nullable and does not participate in any index. Apply this offline DDL
before deploying code that reads or writes `business_ext`. For application rollback,
keep the nullable column in place rather than running `ALTER TABLE ... DROP COLUMN`;
previous processes ignore the column safely.
