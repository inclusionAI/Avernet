-- Unpublished v161: execute only columns absent from PRAGMA table_info(approval_cards).
-- Ledger handling belongs to the application migration runner.

ALTER TABLE approval_cards ADD COLUMN params_json TEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN input_json TEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN input_snapshot_at INTEGER NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN notification_ids TEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN notification_names TEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN comment TEXT NULL DEFAULT NULL;
