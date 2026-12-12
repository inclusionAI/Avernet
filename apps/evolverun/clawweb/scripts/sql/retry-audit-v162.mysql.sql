-- ClawWeb workflow retry audit v162 — approval draft for MySQL/OceanBase MySQL mode.
-- REVIEW DRAFT, not a batch script. Paste section 0 only for read-only preflight.
-- After approval, submit only the missing ALTER statements from sections 1 and 2,
-- in separate change steps. MySQL-family DDL can commit after each statement.
-- Do not blindly replay after a partial change; inspect the live definitions again.

-- 0. Read-only preflight: select the reviewed tenant/schema first; compare the
-- actual table definitions, version, row format, partitioning and index placement.
SELECT DATABASE() AS schema_name, VERSION() AS server_version;
SHOW COLLATION LIKE 'ascii_bin';
SELECT TABLE_NAME, ENGINE, ROW_FORMAT, TABLE_COLLATION FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('run_logs', 'flow_retry_requests', 'flow_runs');
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, CHARACTER_SET_NAME,
  COLLATION_NAME, CHARACTER_OCTET_LENGTH,
  CASE
    WHEN TABLE_NAME = 'run_logs' AND COLUMN_NAME = 'flow_id' THEN CHARACTER_OCTET_LENGTH + 36 + 64
    WHEN TABLE_NAME = 'flow_retry_requests' AND COLUMN_NAME = 'flow_id' THEN CHARACTER_OCTET_LENGTH + 4
    WHEN TABLE_NAME = 'flow_retry_requests' AND COLUMN_NAME = 'request_id' THEN CHARACTER_OCTET_LENGTH
  END AS projected_full_key_data_bytes
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND ((TABLE_NAME = 'run_logs' AND COLUMN_NAME = 'flow_id')
    OR (TABLE_NAME = 'flow_retry_requests' AND COLUMN_NAME IN ('flow_id', 'request_id')));
SHOW CREATE TABLE run_logs;
SHOW INDEX FROM run_logs;
SHOW CREATE TABLE flow_retry_requests;
SHOW INDEX FROM flow_retry_requests;
-- The repository renders v73 flow_id VARCHAR(255) as VARCHAR(190) on ZDAS;
-- if the actual column is utf8mb4 VARCHAR(190), 760 + 36 + 64 = 860 bytes
-- before any engine-specific overhead, over the configured ZDAS 767-byte budget.
-- Use actual column metadata, not the table default or actual stored UUID length.
-- STOP if the target budget is unknown, too small, or partition/index placement
-- is incompatible. Require DBA confirmation and rehearsal on the same engine,
-- tenant configuration, partitioning and representative volume. No prefix keys,
-- flow_id narrowing/charset changes, or alternate keys without design review.
-- flow_retry_requests must already enforce full UNIQUE(request_id): exactly one
-- key part, Non_unique=0, Sub_part=NULL, any name (including PRIMARY).
-- If absent, STOP. Before a separate approved legacy repair, check for NULLs and
-- duplicates under the column's actual collation. These reads can scan data;
-- run them only on an approved snapshot or in an approved window:
--   SELECT 1 FROM flow_retry_requests WHERE request_id IS NULL LIMIT 1;
--   SELECT COUNT(*) AS n FROM flow_retry_requests GROUP BY request_id HAVING COUNT(*) > 1 LIMIT 1;
-- If either returns a row, investigate; do not delete/merge rows automatically.
-- With a clean key, request separate approval for a full single-column
-- ALTER TABLE ... ADD UNIQUE KEY, verify it, then repeat this preflight.
-- Require transactional tables and rehearse multi-NULL behavior, DDL lock/space
-- impact, and ordinary read/write compatibility before applying. No backfill,
-- flow_runs changes, or replacement of existing indexes in v162.

-- 1. Add nullable columns; existing and old-client rows omit them and remain NULL.
ALTER TABLE run_logs
  ADD COLUMN retry_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Stable retry request UUID',
  ADD COLUMN retry_epoch INT NULL DEFAULT NULL COMMENT 'Admitted execution epoch (NULL before admission)',
  ADD COLUMN event_type VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Retry audit event type',
  ADD COLUMN event_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Lowercase SHA-256 retry event identifier',
  ADD COLUMN retry_seq BIGINT NULL DEFAULT NULL COMMENT 'Append order within a retry request',
  ADD COLUMN event_details_json TEXT NULL COMMENT 'Sanitized retry event details as JSON';

ALTER TABLE flow_retry_requests
  ADD COLUMN retry_state VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Audited retry lifecycle state',
  ADD COLUMN request_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Immutable retry request SHA-256',
  ADD COLUMN admitted_retry_epoch INT NULL DEFAULT NULL COMMENT 'Execution epoch allocated to this request',
  ADD COLUMN admission_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Immutable retry admission SHA-256',
  ADD COLUMN claim_token CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Fencing token for the current claim',
  ADD COLUMN lease_expires_at_ms BIGINT NULL DEFAULT NULL COMMENT 'Claim lease expiry in Unix milliseconds',
  ADD COLUMN audit_next_seq BIGINT NULL DEFAULT NULL COMMENT 'Next audit sequence (NULL starts at 1)';

-- 2. Add full-column unique indexes. Validate repeated NULL tuples are accepted
-- on the target engine in preprod. NULL is not the empty string: duplicate fully
-- specified keys (including empty-string values) are rejected.
ALTER TABLE flow_retry_requests ADD UNIQUE KEY uk_flow_retry_requests_admitted_epoch (flow_id, admitted_retry_epoch);
ALTER TABLE run_logs ADD UNIQUE KEY uk_run_logs_retry_event (flow_id, retry_id, event_id);

-- 3. Verify both full unique definitions and all nullable columns before enabling
-- audit writers. Ordinary logging remains compatible; retry readers use the
-- (flow_id, retry_id) prefix and order by retry_seq. No extra large index by default.
SHOW CREATE TABLE run_logs;
SHOW INDEX FROM run_logs;
SHOW CREATE TABLE flow_retry_requests;
SHOW INDEX FROM flow_retry_requests;
-- v162 is a SQLite-only application migration. MySQL/ZDAS startup neither checks
-- nor runs this DDL and never reads or writes a v162-specific ledger row, even
-- in default migrate mode. Ordinary and later migrations use the existing cursor.
-- On MySQL/ZDAS, operators own the DDL and record completion in the change ticket
-- by default. Do not insert a v162 row into schema_version just to enable retry:
-- a manual row can advance MAX(version) past pending ordinary migrations. Any
-- exception to that bookkeeping policy belongs to the DB operator, not startup.
-- Enable audited retry only after the on-demand read-only hasRetryAuditSchema
-- check and manual verification pass; an old v162 ledger row is not evidence.
-- SQLite continues to provision and record v162 automatically.
-- Roll back the writer/feature first. Keep additive schema and audit data intact.
