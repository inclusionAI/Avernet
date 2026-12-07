-- Apply before deploying the writer PR. No shared Task/Step columns are changed.
CREATE TABLE IF NOT EXISTS insight_session_recovery_schedule (
  id BIGINT PRIMARY KEY AUTO_INCREMENT COMMENT '主键ID',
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
  effect_slot_held BIGINT NOT NULL DEFAULT 0,
  version BIGINT NOT NULL DEFAULT 1,
  gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE(task_id),
  INDEX idx_recovery_schedule_due (control_plane_env, next_check_at_ms, task_id),
  INDEX idx_recovery_schedule_capacity (capacity_state, quota_pool, owner_id, bot_id, target_env),
  INDEX idx_recovery_schedule_effect (control_plane_env, effect_slot_held, task_id)
);
