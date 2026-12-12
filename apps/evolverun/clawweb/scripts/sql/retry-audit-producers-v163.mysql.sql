-- ClawWeb retry audit producers v163 — manual DDL for MySQL/OceanBase MySQL mode.
-- Prerequisite: provision and verify the physical v162 retry audit schema first.
-- Review on a representative staging database. Run the read-only preflight
-- first, then apply only the missing CREATE statements after approval.
-- MySQL-family DDL can commit after each statement. If a table already exists,
-- verify its full definition before proceeding; stop on an incompatible shape.
-- MySQL/ZDAS startup does not run this DDL or record v163. Do not insert a
-- schema_version row. Verify readiness with hasRetryAuditProducerSchema.

-- Read-only preflight (after selecting the reviewed schema).
SELECT DATABASE() AS schema_name, VERSION() AS server_version;
SHOW COLLATION LIKE 'ascii_bin';
SELECT TABLE_NAME, ENGINE, TABLE_TYPE FROM information_schema.TABLES
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME IN ('retry_audit_producers', 'retry_audit_producer_receipts');

-- Approved additive DDL. No existing tables are changed.
CREATE TABLE retry_audit_producers (
  producer_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  owner_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  durable_through BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (producer_id)
) ENGINE=InnoDB;

CREATE TABLE retry_audit_producer_receipts (
  producer_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  producer_seq BIGINT NOT NULL,
  event_fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  PRIMARY KEY (producer_id, producer_seq)
) ENGINE=InnoDB;

-- Read-only verification (also run for already-existing tables).
SHOW CREATE TABLE retry_audit_producers;
SHOW CREATE TABLE retry_audit_producer_receipts;
