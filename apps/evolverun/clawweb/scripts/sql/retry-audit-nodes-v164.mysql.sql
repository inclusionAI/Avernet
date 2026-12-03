-- ClawWeb audited retry node executions v164 — manual DDL for MySQL/OceanBase MySQL mode.
-- Prerequisite: provision and verify the physical v162 retry audit schema first.
-- Review on a representative staging database. Run the read-only preflight
-- first, then apply only the missing CREATE statements after approval.
-- MySQL-family DDL can commit after each statement. If a table already exists,
-- verify its full definition before proceeding; stop on an incompatible shape.
-- MySQL/ZDAS startup does not run or probe this DDL or record v164. Do not
-- insert a schema_version row. Verify readiness with hasAuditedRetryNodeSchema.

-- Read-only preflight (after selecting the reviewed schema).
SELECT DATABASE() AS schema_name, VERSION() AS server_version;
SHOW COLLATION LIKE 'ascii_bin';
SELECT TABLE_NAME, ENGINE, TABLE_TYPE FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME IN ('audited_retry_execution_owners', 'audited_retry_node_executions');

-- Approved additive DDL. No existing tables are changed.
CREATE TABLE audited_retry_execution_owners (
  retry_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  token_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  PRIMARY KEY (retry_id)
) ENGINE=InnoDB;

CREATE TABLE audited_retry_node_executions (
  execution_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  retry_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  node_execution_id BIGINT NOT NULL,
  node_id VARCHAR(190) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  attempt INT NOT NULL,
  registration_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  completion_digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  PRIMARY KEY (execution_id),
  UNIQUE KEY uk_audited_retry_node_execution (node_execution_id),
  UNIQUE KEY uk_audited_retry_attempt (retry_id, node_id, attempt)
) ENGINE=InnoDB;

-- Read-only verification (also run for already-existing tables).
SHOW CREATE TABLE audited_retry_execution_owners;
SHOW CREATE TABLE audited_retry_node_executions;
