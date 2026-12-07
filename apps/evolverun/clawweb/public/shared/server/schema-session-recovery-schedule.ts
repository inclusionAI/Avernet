import type { Migration } from './schema-types.js';

/** Active scheduling records only. Task/Step remain the business and execution history. */
export const recoveryScheduleDdl = `CREATE TABLE IF NOT EXISTS insight_session_recovery_schedule (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  owner_id VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  bot_id VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
  target_env VARCHAR(20) NOT NULL,
  control_plane_env VARCHAR(20) NOT NULL,
  quota_pool VARCHAR(20),
  capacity_state VARCHAR(20) NOT NULL,
  execution_id VARCHAR(128),
  next_check_at_ms BIGINT,
  capacity_retry_at_ms BIGINT,
  effect_slot_held INTEGER NOT NULL DEFAULT 0,
  version BIGINT NOT NULL DEFAULT 1,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
  gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()),
  UNIQUE(task_id),
  INDEX idx_recovery_schedule_due (control_plane_env, next_check_at_ms, task_id),
  INDEX idx_recovery_schedule_capacity (capacity_state, quota_pool, owner_id, bot_id, target_env),
  INDEX idx_recovery_schedule_effect (control_plane_env, effect_slot_held, task_id)
)`;

export const recoveryScheduleMigrations: readonly Migration[] = [{
  version: 168,
  description: 'Add active self-healing schedule and capacity projection',
  sql: [],
  migrate: async db => {
    const ddl = db.dbType === 'sqlite'
      ? recoveryScheduleDdl.replace(/CHARACTER SET utf8mb4 COLLATE utf8mb4_bin/g, 'COLLATE BINARY') : recoveryScheduleDdl;
    await db.exec(db.dialect.renderDdl(ddl));
  },
}];
