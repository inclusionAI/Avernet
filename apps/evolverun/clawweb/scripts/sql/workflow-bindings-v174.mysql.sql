-- ClawWeb schema v174: operator-managed for MySQL/ZDAS (including fresh installs).
-- Apply after workflow binding v173. Startup never applies or records this DDL.
-- Verify ascii_bin and enforced REGEXP checks on the target before rollout.
-- Check SHOW CREATE TABLE workflow_launch_admissions after provisioning, including
-- any pre-existing table. Stop on mismatched columns, collations or unique keys.
-- No raw business input or secrets. Do not modify schema_version or backfill runs.
-- Retain the table and all admissions on binary rollback.

CREATE TABLE IF NOT EXISTS workflow_launch_admissions (
  launch_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Lowercase hex digest of the scoped launch key',
  request_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Lowercase hex request fingerprint',
  admission_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'Stable lowercase hex admission identifier',
  descriptor_json LONGTEXT NOT NULL COMMENT 'Frozen permission, revision, release, commit and evidence references only',
  flow_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'Engine flow ID, NULL until bound',
  gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT 'Admission creation time',
  gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT 'Last modification time',
  PRIMARY KEY (launch_hash),
  UNIQUE KEY uk_workflow_launch_admission (admission_id),
  UNIQUE KEY uk_workflow_launch_flow (flow_id),
  CHECK (launch_hash REGEXP '^[0-9a-f]{64}$'),
  CHECK (request_hash REGEXP '^[0-9a-f]{64}$'),
  CHECK (admission_id REGEXP '^[0-9a-f]{64}$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
