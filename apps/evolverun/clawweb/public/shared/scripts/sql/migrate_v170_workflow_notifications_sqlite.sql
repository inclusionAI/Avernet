-- Web schema v170; runtime schema v46 has an independent migration ledger.
-- Additive only. Do not drop either table or clear claims on rollback.
-- DBA: preflight existing table types/defaults/PK and SQLite trigger compatibility
-- before recording progress. CREATE IF NOT EXISTS does not prove compatibility.
-- Managed runtime accounts do not execute this DDL automatically.

CREATE TABLE IF NOT EXISTS workflow_notifications (notification_id VARCHAR(64) NOT NULL , flow_id VARCHAR(255) NOT NULL , node_id VARCHAR(255) NOT NULL , workflow_id VARCHAR(255) NOT NULL , snapshot_json TEXT NOT NULL , created_at INTEGER NOT NULL , gmt_create INTEGER NOT NULL DEFAULT (unixepoch()) , gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()) , PRIMARY KEY (notification_id));
CREATE INDEX IF NOT EXISTS idx_workflow_notifications_flow ON workflow_notifications (flow_id);

CREATE TABLE IF NOT EXISTS notification_deliveries (notification_id VARCHAR(64) NOT NULL , target_key VARCHAR(64) NOT NULL , target_type VARCHAR(16) NOT NULL , target_id VARCHAR(255) NOT NULL , target_name VARCHAR(255) NOT NULL , status VARCHAR(16) NOT NULL , attempt_id VARCHAR(64) NULL DEFAULT NULL , receipt_json TEXT NULL DEFAULT NULL , updated_at INTEGER NOT NULL , gmt_create INTEGER NOT NULL DEFAULT (unixepoch()) , gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()) , PRIMARY KEY (notification_id, target_key));

CREATE TRIGGER IF NOT EXISTS trg_workflow_notifications_update
AFTER UPDATE ON workflow_notifications FOR EACH ROW
BEGIN
  UPDATE workflow_notifications SET gmt_modified = (unixepoch()) WHERE notification_id = NEW.notification_id;
END;

CREATE TRIGGER IF NOT EXISTS trg_notification_deliveries_update
AFTER UPDATE ON notification_deliveries FOR EACH ROW
BEGIN
  UPDATE notification_deliveries SET gmt_modified = (unixepoch()) WHERE notification_id = NEW.notification_id AND target_key = NEW.target_key;
END;
