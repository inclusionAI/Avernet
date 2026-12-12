-- Apply only after 2026_11_27_product_relational_storage.sql when that legacy
-- non-unique index still exists. Name idempotency is durable, atomic storage state.
-- Stop writers and check duplicates first; do not silently backfill or delete:
--   SELECT avernet_tenant, env, name, COUNT(*)
--   FROM ac_context_collab_product_profile
--   GROUP BY avernet_tenant, env, name
--   HAVING COUNT(*) > 1;
-- If this query returns rows, preserve every referenced Profile and review the
-- immutable rows with the owning team before choosing the durable key.
ALTER TABLE ac_context_collab_product_profile
    DROP KEY idx_cc_profile_scope_name,
    ADD UNIQUE KEY uk_cc_profile_scope_name (avernet_tenant, env, name);
