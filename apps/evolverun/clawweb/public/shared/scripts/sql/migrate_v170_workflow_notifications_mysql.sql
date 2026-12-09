-- Web schema v170; runtime schema v46 has an independent migration ledger.
-- Additive only. Do not drop either table or clear claims on rollback.
-- DBA: preflight existing table types/defaults/PK and SQLite trigger compatibility
-- before recording progress. CREATE IF NOT EXISTS does not prove compatibility.
-- Managed runtime accounts do not execute this DDL automatically.

CREATE TABLE IF NOT EXISTS workflow_notifications (
    notification_id VARCHAR(64) NOT NULL COMMENT 'SHA256 run and node identity',
    flow_id VARCHAR(255) NOT NULL COMMENT 'Workflow run identity',
    node_id VARCHAR(255) NOT NULL COMMENT 'Expanded node identity',
    workflow_id VARCHAR(255) NOT NULL COMMENT 'Verified workflow identity',
    snapshot_json MEDIUMTEXT NOT NULL COMMENT 'Immutable rendered notification snapshot',
    created_at BIGINT NOT NULL COMMENT 'Creation time in milliseconds',
    gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT 'Creation time',
    gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT 'Modification time',
    PRIMARY KEY (notification_id),
    INDEX idx_workflow_notifications_flow (flow_id(191))
  ) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS notification_deliveries (
    notification_id VARCHAR(64) NOT NULL COMMENT 'SHA256 run and node identity',
    target_key VARCHAR(64) NOT NULL COMMENT 'SHA256 target type and identity',
    target_type VARCHAR(16) NOT NULL COMMENT 'user or group',
    target_id VARCHAR(255) NOT NULL COMMENT 'Resolved target identity',
    target_name VARCHAR(255) NOT NULL COMMENT 'Frozen recipient display name',
    status VARCHAR(16) NOT NULL COMMENT 'pending sending accepted partial rejected unknown',
    attempt_id VARCHAR(64) NULL DEFAULT NULL COMMENT 'Single initial sending attempt',
    receipt_json TEXT NULL DEFAULT NULL COMMENT 'Whitelisted terminal receipt',
    updated_at BIGINT NOT NULL COMMENT 'State change time in milliseconds',
    gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT 'Creation time',
    gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT 'Modification time',
    PRIMARY KEY (notification_id, target_key)
  ) ENGINE=InnoDB;
