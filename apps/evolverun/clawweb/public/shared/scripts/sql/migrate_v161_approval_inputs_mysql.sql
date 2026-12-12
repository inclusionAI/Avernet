-- Unpublished v161: run only missing columns after inspecting the physical schema.
-- Do not change migration ledgers manually; let the application migration runner verify/apply them.
-- No historical input or notification backfill. Existing comment columns must be skipped.

ALTER TABLE approval_cards ADD COLUMN params_json MEDIUMTEXT NULL DEFAULT NULL COMMENT 'Sanitized flow_runs params captured when creating this approval card';
ALTER TABLE approval_cards ADD COLUMN input_json MEDIUMTEXT NULL DEFAULT NULL COMMENT 'Sanitized flow_runs input captured when creating this approval card';
ALTER TABLE approval_cards ADD COLUMN input_snapshot_at BIGINT NULL DEFAULT NULL COMMENT 'Source observed at card creation, Unix seconds; NULL means unavailable';
ALTER TABLE approval_cards ADD COLUMN notification_ids TEXT NULL DEFAULT NULL COMMENT 'Resolved notification target IDs; NULL means unknown, not delivery receipt';
ALTER TABLE approval_cards ADD COLUMN notification_names TEXT NULL DEFAULT NULL COMMENT 'Notification names aligned with resolved target ID slots';
ALTER TABLE approval_cards ADD COLUMN comment TEXT NULL DEFAULT NULL COMMENT 'Approval action comment; compatibility for public v15 installations';
