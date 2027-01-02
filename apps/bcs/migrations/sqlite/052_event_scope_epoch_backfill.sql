-- 052 event scope epoch backfill (CR fix for the 1205 lock wait timeout bug).
--
-- SQLite mirror of mysql/056_event_scope_epoch_backfill.sql: the group
-- message append shared lock on bcs_event_scope_epochs is fail-closed as of
-- this change, so every existing group needs its scope epoch row. The
-- NOT EXISTS guard keeps this idempotent and safe to re-run; INSERT OR IGNORE
-- additionally tolerates a concurrent group-create insert that races the
-- NOT EXISTS read for the same key (a UNIQUE violation that would otherwise
-- abort the migration). SQLite auto-applies versioned migrations at startup
-- before serving traffic, so there is no mandatory pre-cut-over gate
-- (unlike the MySQL/OceanBase path in 056). As a best-effort sanity check on a
-- hand-edited or half-applied database, the same gate the MySQL/OceanBase
-- path uses is dialect-aware and can be run against a SQLite file:
--     bcs-admin db verify-epoch-backfill --sqlite-path <path>
-- It is a read-only check, so it cannot substitute for the startup
-- auto-migration that actually inserts any missing rows.
INSERT OR IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)
SELECT env, 'group', group_id, 0
FROM bcs_groups g
WHERE NOT EXISTS (
  SELECT 1 FROM bcs_event_scope_epochs e
  WHERE e.env = g.env
    AND e.scope_type = 'group'
    AND e.scope_id = g.group_id
)
