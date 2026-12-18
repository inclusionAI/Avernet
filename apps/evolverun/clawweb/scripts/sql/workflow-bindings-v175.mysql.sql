-- Operator-only, after v174. Do not backfill permissions or change the migration ledger.
-- Keep terminal rows: stale routing must not re-enable a retired process.
CREATE TABLE IF NOT EXISTS workflow_instance_rollouts (
  permission_id BIGINT NOT NULL PRIMARY KEY COMMENT 'Physical bot_workflow_permissions.id',
  binding_revision BIGINT NOT NULL COMMENT 'Last lifecycle transition revision',
  phase VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  restored_online_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
  plan_json TEXT NOT NULL COMMENT 'Exact tenant, scope, publication pair and rollout starting revision',
  gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
