-- Apply before enabling observation. No Task or Step writes.
CREATE TABLE IF NOT EXISTS insight_session_recovery_plan_observation (
  id BIGINT PRIMARY KEY AUTO_INCREMENT COMMENT 'Record ID',
  task_id VARCHAR(64) NOT NULL COMMENT 'Current session recovery task',
  owner_id VARCHAR(128) NOT NULL COMMENT 'Bot owner',
  bot_id VARCHAR(128) NOT NULL COMMENT 'Bot identifier',
  target_env VARCHAR(20) NOT NULL COMMENT 'Bot environment',
  control_plane_env VARCHAR(20) NOT NULL COMMENT 'Service environment',
  day_key CHAR(10) NOT NULL COMMENT 'Beijing calendar date',
  card_id CHAR(64) NOT NULL COMMENT 'Owner and day scoped simulated card',
  create_slot TINYINT DEFAULT NULL COMMENT '1 for creation, NULL for append or merge',
  issue_id CHAR(36) NOT NULL COMMENT 'Opaque issue identifier',
  first_task_id VARCHAR(64) NOT NULL COMMENT 'First task for this issue',
  session_hash CHAR(64) NOT NULL COMMENT 'Distinct affected session within issue',
  operation VARCHAR(12) NOT NULL COMMENT 'Simulated create, append or merge',
  observed_at_ms BIGINT NOT NULL COMMENT 'Observation timestamp',
  artifact_ref TEXT NOT NULL COMMENT 'Private draft and decision reference',
  gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT 'Created',
  gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT 'Updated',
  UNIQUE KEY uk_plan_observation_task (task_id),
  UNIQUE KEY uk_plan_observation_create (card_id, create_slot),
  INDEX idx_plan_observation_candidates (card_id, bot_id, target_env, issue_id)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
