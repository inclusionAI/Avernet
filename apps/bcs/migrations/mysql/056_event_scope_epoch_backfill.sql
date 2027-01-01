-- 056 event scope epoch backfill (CR fix for the 1205 lock wait timeout bug).
--
-- Declared record checksum for `bcs-admin db migrate --check-db`/`--apply`
-- (parsed by history.rs::mysql_declared_record_checksum). Unlike the 001
-- `init_schema` baseline, whose marker is an executable `INSERT IGNORE INTO
-- bcs_schema_migrations ... VALUES (1, ...)` that self-writes its own
-- migration record, 056's marker below is a `--` comment and is NOT executed:
-- the applier writes the `bcs_schema_migrations` row and takes this declared
-- value for its `checksum` column. Pinning 056's recorded checksum here
-- decouples it from this file's prose, so later comment-only edits to this
-- header do NOT change the recorded checksum and a database that already
-- applied 056 keeps passing `--check-db`. The declared value is the sha256 of
-- this file before the comment marker was added, so the recorded checksum is
-- unchanged from the prior apply and stays valid across future header
-- rewording. External auditors: compare the recorded `checksum` against this
-- declared marker value, NOT the whole-file sha256 -- adding this comment
-- marker changed the whole-file sha256, but the declared marker (and the
-- applier-written record) did not change. Do not edit the marker line: change
-- prose only above or below it, and re-run the cut-over gate below, never
-- this declared checksum. The parser anchors the marker on the
-- bcs_schema_migrations reference on the line above it, so a prose comment
-- that restates the `VALUES (56, ...)` pattern elsewhere cannot shadow it.
-- INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)
-- VALUES (56, 'event_scope_epoch_backfill', 'mysql', '3757379528a2286ca69e9797a6e0e97a41b7cc8be337107226887302f9674aee');
--
-- The group message append shared lock (`SELECT ... LOCK IN SHARE MODE` on
-- bcs_event_scope_epochs) is fail-closed as of this change: a group without
-- an epoch row aborts the append instead of silently skipping the §19.2
-- linearization point. Groups created through the current creation units of
-- work write the epoch row in the same transaction as the group row, but
-- groups created before that invariant existed (including normal/DM groups
-- on paths that never ran provisioning) may still lack the row.
--
-- This idempotent, one-time backfill inserts a scope epoch row for every
-- bcs_groups row across all environments. The NOT EXISTS guard keeps it a
-- no-op for groups that already have a row, leaves the existing epoch value
-- untouched, and makes re-runs safe. INSERT IGNORE additionally tolerates a
-- concurrent provisioning/group-create insert that races the NOT EXISTS read
-- for the same key (a 1062 that would otherwise abort the migration); that
-- concurrent row already satisfies the invariant, so dropping it is the
-- intended outcome. Concurrent appends during the backfill window are
-- unaffected: they either see the row or fail closed exactly as before, and
-- this INSERT can never overwrite a live epoch.
--
-- Deployment gate (MySQL/OceanBase is NOT auto-migrated at service startup,
-- see bootstrap/bcs/src/lib.rs `run`). A binary that ships before this
-- migration makes every pre-existing group's first event append fail closed
-- (`QueryRowsMissing`), so cut over in this fixed, unconditional order:
--   1. Apply 056 while it is still pending: `bcs-admin db migrate --apply`
--      (runs the INSERT IGNORE ... SELECT below once and registers 056).
--   2. Stop writes from the prior binary. It is the only writer during the
--      window, and only the NEW binary writes the scope epoch row at
--      group-create time, so a group the prior binary creates in the window
--      keeps no epoch row.
--   3. Re-run the backfill directly against this database by executing the
--      `INSERT IGNORE ... SELECT` at the bottom of this file. It is idempotent
--      and safe to re-run, so it backfills any group the prior binary created
--      in the window. `bcs-admin db migrate --apply` (including `--only 56`)
--      applies only PENDING migrations; once 056 is registered as applied it
--      does NOT re-run, so this re-backfill step runs the statement from this
--      file directly rather than relying on `db migrate --apply`.
--   4. Run the cut-over gate and confirm zero stragglers before starting the
--      new binary: `bcs-admin db verify-epoch-backfill`. Exit non-zero means a
--      straggler remains; repeat step 3 then this gate until it reads zero.
-- The gate is wired into the release checklist as a gate, not a hand-run
-- query: it exits non-zero while any straggler remains and the report lists
-- each offending env/group_id (capped at 100). The underlying straggler query
-- the gate runs is, for reference/audit only:
--     SELECT g.env, g.group_id
--     FROM bcs_groups g
--     WHERE NOT EXISTS (
--       SELECT 1 FROM bcs_event_scope_epochs e
--       WHERE e.env = g.env AND e.scope_type = 'group' AND e.scope_id = g.group_id
--     );
-- The result set must be empty.
INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)
SELECT env, 'group', group_id, 0
FROM bcs_groups g
WHERE NOT EXISTS (
  SELECT 1 FROM bcs_event_scope_epochs e
  WHERE e.env = g.env
    AND e.scope_type = 'group'
    AND e.scope_id = g.group_id
)
