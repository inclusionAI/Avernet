// Keep the deployed version reserved. Do not widen or shrink the shared Task column.
export const recoveryTaskContextMigration = {
  version: 141, description: "Reserve withdrawn recovery task context expansion", sql: [],
};

// Managed databases use session-recovery-plan-observation-v176.mysql.sql.
export const recoveryPlanObservationMigration = {
  version: 176,
  sqliteOnly: true,
  description: 'Observe session recovery plan notifications independently of task execution',
  sql: [
    `CREATE TABLE IF NOT EXISTS insight_session_recovery_plan_observation (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id VARCHAR(64) NOT NULL,
  owner_id VARCHAR(128) NOT NULL,
  bot_id VARCHAR(128) NOT NULL,
  target_env VARCHAR(20) NOT NULL,
  control_plane_env VARCHAR(20) NOT NULL,
  day_key CHAR(10) NOT NULL,
  card_id CHAR(64) NOT NULL,
  create_slot INTEGER DEFAULT NULL,
  issue_id CHAR(36) NOT NULL,
  first_task_id VARCHAR(64) NOT NULL,
  session_hash CHAR(64) NOT NULL,
  operation VARCHAR(12) NOT NULL,
  observed_at_ms BIGINT NOT NULL,
  artifact_ref TEXT NOT NULL,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
  gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()),
  UNIQUE(task_id),
  UNIQUE(card_id, create_slot)
)`,
    'CREATE INDEX IF NOT EXISTS idx_plan_observation_candidates ON insight_session_recovery_plan_observation (card_id, bot_id, target_env, issue_id)',
  ],
};
