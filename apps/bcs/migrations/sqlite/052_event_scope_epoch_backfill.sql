-- 052 event scope epoch backfill (CR fix for the 1205 lock wait timeout bug).
--
-- SQLite mirror of mysql/056_event_scope_epoch_backfill.sql: the group
-- message append shared lock on bcs_event_scope_epochs is fail-closed as of
-- this change, so every existing group needs its scope epoch row. The
-- NOT EXISTS guard keeps this idempotent and safe to re-run.
INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)
SELECT env, 'group', group_id, 0
FROM bcs_groups g
WHERE NOT EXISTS (
  SELECT 1 FROM bcs_event_scope_epochs e
  WHERE e.env = g.env
    AND e.scope_type = 'group'
    AND e.scope_id = g.group_id
)
