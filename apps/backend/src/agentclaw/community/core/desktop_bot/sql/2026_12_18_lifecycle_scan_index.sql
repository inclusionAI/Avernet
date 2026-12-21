-- Operator-applied migration; never run at application startup.
-- Purpose: keep DesktopBotLifecycle's periodic health scan a bounded index
-- range scan instead of a full-table scan. The scan reads ac_bots pages via
-- repo.search_bots_for_health_scan with an equality filter on
-- (avernet_tenant, env, bot_type, is_delete) — the first column is stamped by
-- the repo-wide tenant read guard, the rest by the scan read itself — and
-- ORDER BY id, so those equality columns ahead of the ordered primary key
-- let each page resolve from the index tail (no sort, no ac_bot_publish JOIN,
-- no COUNT(*)). Same leading-column convention as idx_bot_knowledge_candidates.
-- Context: in production every 2-minute round of the scan hit the database's
-- 10s max query timeout (MySQL 4012) through the old user-facing query shape.
-- Preflight: SHOW INDEX FROM ac_bots. Skip if an available, full-column
-- equivalent index already exists with these five leading columns in order.
-- If this name exists with a different definition, STOP for operator review.
-- Keep existing primary/unique keys and idx_bot_knowledge_candidates; do not
-- replace them.
CREATE INDEX idx_bots_health_scan
    ON ac_bots (avernet_tenant, env, bot_type, is_delete, id);
