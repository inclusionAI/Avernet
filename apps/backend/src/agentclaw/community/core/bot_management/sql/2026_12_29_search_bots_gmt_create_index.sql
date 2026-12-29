-- Operator-applied migration; never run at application startup.
-- Purpose: cover BotRepository.search_bots equality filters on
-- (avernet_tenant, env, bot_type, is_delete) — where avernet_tenant is
-- injected by the repo-wide ORM read guard — followed by ORDER BY gmt_create
-- DESC, avoiding full-table scans on ac_bots. Same leading-column convention
-- as idx_bots_health_scan and idx_bot_knowledge_candidates.
-- Preflight: run `SHOW INDEX FROM ac_bots;` and record the preflight outcome
-- before applying DDL.
--   - Skip this migration if an available, full-column index with leading
--     columns (avernet_tenant, env, bot_type, is_delete, gmt_create) in order
--     already exists under any name.
--   - STOP for operator review if idx_bots_search_gc already exists with a
--     different column definition or uniqueness; do not drop or overwrite it.
-- Retain all existing primary/unique keys and secondary indexes, including
-- idx_bots_health_scan and idx_bot_knowledge_candidates; do not replace them.
CREATE INDEX idx_bots_search_gc
    ON ac_bots (avernet_tenant, env, bot_type, is_delete, gmt_create);

-- Rollback (operator-applied only):
-- Safety: ONLY drop idx_bots_search_gc if this migration actually created it
-- (verified against the recorded preflight SHOW INDEX FROM ac_bots; outcome).
-- Never drop a pre-existing index or any other index on ac_bots.
-- DROP INDEX idx_bots_search_gc ON ac_bots;
