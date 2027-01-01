-- 056 event scope epoch backfill (CR fix for the 1205 lock wait timeout bug).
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
-- see bootstrap/bcs/src/lib.rs `run`): a binary that ships before this
-- migration makes every pre-existing group's first event append fail closed
-- (`QueryRowsMissing`). Apply this migration BEFORE the cut-over using
-- `bcs-admin db migrate --apply`, then run the dedicated cut-over gate and
-- confirm zero stragglers remain before starting the new binary:
--     bcs-admin db verify-epoch-backfill
-- The gate exits non-zero while any straggler remains and the report lists
-- each offending env/group_id (capped at 100), so wire it into the release
-- checklist as a gate rather than a hand-run query. The underlying straggler
-- query the gate runs is, for reference/audit only:
--     SELECT g.env, g.group_id
--     FROM bcs_groups g
--     WHERE NOT EXISTS (
--       SELECT 1 FROM bcs_event_scope_epochs e
--       WHERE e.env = g.env AND e.scope_type = 'group' AND e.scope_id = g.group_id
--     );
-- The result set must be empty. If not, stop writes from the prior binary
-- (which is still the only writer during this window), re-run this migration
-- to backfill any groups the prior binary created during the window, then
-- re-run the cut-over gate until it reads zero. The creation-time epoch write
-- covers only groups the NEW binary creates after the cut-over; a group
-- created during the window by the prior binary keeps no epoch row and is NOT
-- covered automatically, so its first event append after cut-over fails
-- closed as QueryRowsMissing unless re-running this migration backfills it.
INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)
SELECT env, 'group', group_id, 0
FROM bcs_groups g
WHERE NOT EXISTS (
  SELECT 1 FROM bcs_event_scope_epochs e
  WHERE e.env = g.env
    AND e.scope_type = 'group'
    AND e.scope_id = g.group_id
)
