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
-- untouched, and makes re-runs safe. Concurrent appends during the backfill
-- window are unaffected: they either see the row or fail closed exactly as
-- before, and this INSERT can never overwrite a live epoch.
INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)
SELECT env, 'group', group_id, 0
FROM bcs_groups g
WHERE NOT EXISTS (
  SELECT 1 FROM bcs_event_scope_epochs e
  WHERE e.env = g.env
    AND e.scope_type = 'group'
    AND e.scope_id = g.group_id
)
