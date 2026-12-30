-- Additive, external provisioning (SQLite / MySQL). The three research tables must already exist.
CREATE TABLE IF NOT EXISTS cm_context_compression_worker (
  slot INTEGER NOT NULL PRIMARY KEY,
  worker_id VARCHAR(64) NOT NULL,
  label VARCHAR(64) NOT NULL,
  active_run_id VARCHAR(96),
  lease_until BIGINT NOT NULL
);
INSERT INTO cm_context_compression_worker (slot, worker_id, label, lease_until)
SELECT 1, '', '', 0 WHERE NOT EXISTS (SELECT 1 FROM cm_context_compression_worker WHERE slot = 1);
