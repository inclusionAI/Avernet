-- Migration v37: approval launch-input and notification snapshots.
-- Additive only: historical rows stay NULL; never backfill from mutable runs.
-- Published v36 is the retry-epoch fence, NOT this snapshot migration.
-- One-time DDL after the published v36 fence, with all five
-- columns absent. If partly installed, do NOT rerun this script: use the matching
-- runtime SchemaMigrator to inspect/complete it. Do not manually INSERT a version.
-- After this script, start the matching runtime: it validates all five columns
-- (type, nullable, NULL default, ordinary/writable), then records its own version.
-- A higher/colliding ClawWeb version is not the engine's exact version+description
-- marker. Runtime adopts only these columns, not historical engine migrations.
-- Schema/permission/DDL failures still abort; MySQL DDL may persist on error.
ALTER TABLE approval_cards ADD COLUMN params_json MEDIUMTEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN input_json MEDIUMTEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN input_snapshot_at BIGINT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN notification_ids TEXT NULL DEFAULT NULL;
ALTER TABLE approval_cards ADD COLUMN notification_names TEXT NULL DEFAULT NULL;
