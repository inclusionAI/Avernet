-- Provision before enabling batch run recovery on managed MySQL.
-- Run with the schema owner's DDL permissions; no ledger updates or data backfill.
CREATE TABLE IF NOT EXISTS workflow_run_recovery_batches (
  batch_id VARBINARY(64) NOT NULL PRIMARY KEY,
  scope VARBINARY(640) NOT NULL,
  owner_id VARCHAR(255) NOT NULL,
  expires_at_ms BIGINT NOT NULL,
  kind VARCHAR(7) NOT NULL,
  revision BIGINT NOT NULL,
  batch_json MEDIUMTEXT NOT NULL,
  active_scope VARBINARY(640) DEFAULT NULL,
  started_at_ms BIGINT DEFAULT NULL,
  updated_at_ms BIGINT NOT NULL,
  UNIQUE INDEX uk_run_recovery_batch_active_scope (active_scope),
  INDEX idx_run_recovery_batch_latest (scope, kind, started_at_ms),
  INDEX idx_run_recovery_batch_preview_expiry (kind, expires_at_ms, batch_id)
) ENGINE=InnoDB;
