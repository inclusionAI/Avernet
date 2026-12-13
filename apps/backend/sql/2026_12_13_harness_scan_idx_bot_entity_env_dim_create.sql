-- Dima Bug: 2026120800121354236
-- Slow query: get_latest_dim_records scans full history (up to 4.37M rows / 6.4s)
-- because existing idx_bot_env(bot_id,env) does not cover entity_id.
--
-- This composite index covers the full WHERE clause (bot_id, entity_id, env),
-- the PARTITION BY column (scan_dim), and the ORDER BY column (gmt_create),
-- enabling the per-dimension latest-record query to use index-only scan
-- without additional sort or row lookup.
--
-- WARNING: bot_id is varchar(1024) and scan_dim is varchar(256).
-- Verify key length does not exceed OceanBase limit before executing.
-- If the total key length exceeds the limit, consider using
-- (entity_id, bot_id, env, scan_dim, gmt_create) column order
-- or prefix indexes on bot_id / scan_dim.

ALTER TABLE ac_harness_scan_record
  ADD INDEX idx_bot_entity_env_dim_create
    (bot_id, entity_id, env, scan_dim, gmt_create);
