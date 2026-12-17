-- ClawWeb schema v173: operator-managed for MySQL/ZDAS (including fresh installs).
-- Application startup never applies or records this change. Schedule with the
-- DBA and verify online DDL/metadata-lock behavior for this deployment.
-- After v171, use SHOW CREATE TABLE bot_workflow_permissions to check whether
-- previous_release_id is present. Run this ALTER only if it is absent; verify
-- the column is a nullable BIGINT with default NULL.
-- No ACL updates, data backfill, or schema_version changes. Keep the column on rollback.

ALTER TABLE bot_workflow_permissions
  ADD COLUMN previous_release_id BIGINT DEFAULT NULL;
