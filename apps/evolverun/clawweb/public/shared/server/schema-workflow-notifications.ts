import type { migrations } from './schema.js';

/** Cross-runtime schema: Web ledger v170, runtime ledger v46. v146 remains reserved.
 * Keep column types/defaults/nullability and SQLite trigger bodies aligned with the
 * runtime schema verifier. IDs do not participate in a 255-character MySQL key.
 */
export const workflowNotificationDdl = [
  `CREATE TABLE IF NOT EXISTS workflow_notifications (
    notification_id VARCHAR(64) NOT NULL COMMENT 'SHA256 run and node identity',
    flow_id VARCHAR(255) NOT NULL COMMENT 'Workflow run identity',
    node_id VARCHAR(255) NOT NULL COMMENT 'Expanded node identity',
    workflow_id VARCHAR(255) NOT NULL COMMENT 'Verified workflow identity',
    snapshot_json MEDIUMTEXT NOT NULL COMMENT 'Immutable rendered notification snapshot',
    created_at BIGINT NOT NULL COMMENT 'Creation time in milliseconds',
    gmt_create INTEGER NOT NULL DEFAULT (unixepoch()) COMMENT 'Creation time',
    gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()) COMMENT 'Modification time',
    PRIMARY KEY (notification_id),
    INDEX idx_workflow_notifications_flow (flow_id)
  )`,
  `CREATE TABLE IF NOT EXISTS notification_deliveries (
    notification_id VARCHAR(64) NOT NULL COMMENT 'SHA256 run and node identity',
    target_key VARCHAR(64) NOT NULL COMMENT 'SHA256 target type and identity',
    target_type VARCHAR(16) NOT NULL COMMENT 'user or group',
    target_id VARCHAR(255) NOT NULL COMMENT 'Resolved target identity',
    target_name VARCHAR(255) NOT NULL COMMENT 'Frozen recipient display name',
    status VARCHAR(16) NOT NULL COMMENT 'pending sending accepted partial rejected unknown',
    attempt_id VARCHAR(64) NULL DEFAULT NULL COMMENT 'Single initial sending attempt',
    receipt_json TEXT NULL DEFAULT NULL COMMENT 'Whitelisted terminal receipt',
    updated_at BIGINT NOT NULL COMMENT 'State change time in milliseconds',
    gmt_create INTEGER NOT NULL DEFAULT (unixepoch()) COMMENT 'Creation time',
    gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()) COMMENT 'Modification time',
    PRIMARY KEY (notification_id, target_key)
  )`,
  ...(['workflow_notifications', 'notification_deliveries'] as const).map(table =>
    `CREATE TRIGGER IF NOT EXISTS trg_${table}_update
AFTER UPDATE ON ${table} FOR EACH ROW
BEGIN
  UPDATE ${table} SET gmt_modified = (unixepoch()) WHERE ${table === 'workflow_notifications'
    ? 'notification_id = NEW.notification_id' : 'notification_id = NEW.notification_id AND target_key = NEW.target_key'};
END`),
];
export const workflowNotificationMigrations: typeof migrations = [{
  version: 170,
  description: 'Create durable workflow notifications and per-target delivery claims',
  sql: workflowNotificationDdl,
}];
