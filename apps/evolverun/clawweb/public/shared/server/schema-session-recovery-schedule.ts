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

export const recoveryMaintenanceColumnDdl = "ALTER TABLE insight_session_recovery_schedule ADD COLUMN maintenance_kind VARCHAR(20) NOT NULL DEFAULT 'normal' COMMENT 'Next maintenance work: normal, owner_expiry or cleanup'";
export const recoveryMaintenanceIndexDdl = {
  sqlite: 'CREATE INDEX IF NOT EXISTS idx_recovery_schedule_kind_due ON insight_session_recovery_schedule (control_plane_env, maintenance_kind, next_check_at_ms, task_id)',
  mysql: 'ALTER TABLE insight_session_recovery_schedule ADD INDEX idx_recovery_schedule_kind_due (control_plane_env, maintenance_kind, next_check_at_ms, task_id)',
};

export const recoveryScheduleMigrations: readonly Migration[] = [{
  version: 168,
  description: 'Add active self-healing schedule and capacity projection',
  sql: [],
  migrate: async db => {
    const ddl = db.dbType === 'sqlite'
      ? recoveryScheduleDdl.replace(/CHARACTER SET utf8mb4 COLLATE utf8mb4_bin/g, 'COLLATE BINARY') : recoveryScheduleDdl;
    await db.exec(db.dialect.renderDdl(ddl));
  },
}, {
  version: 169,
  description: 'Index self-healing maintenance by next work kind',
  sql: [],
  async migrate(db) {
    try { await db.exec(db.dialect.renderDdl(recoveryMaintenanceColumnDdl)); }
    catch (error) { if (!/duplicate column name\b/i.test(String(error))) throw error; }
    try { await db.exec(db.dialect.renderDdl(db.dbType === 'sqlite' ? recoveryMaintenanceIndexDdl.sqlite : recoveryMaintenanceIndexDdl.mysql)); }
    catch (error) { if (!/duplicate key name\b/i.test(String(error))) throw error; }
  },
}];
