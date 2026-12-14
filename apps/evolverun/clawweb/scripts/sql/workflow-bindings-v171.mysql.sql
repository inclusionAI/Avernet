-- ClawWeb schema v171: operator-managed for MySQL/ZDAS (including fresh installs).
-- Application startup never applies this change. Schedule with the DBA before
-- enabling version bindings; verify the online DDL/metadata-lock behavior for
-- this deployment. Existing workflow APIs do not require these columns.
-- Preflight with SHOW CREATE TABLE bot_workflow_permissions. Run the full ALTER
-- only if none of the four columns exist. If some exist, verify their definitions
-- and apply only the missing additions. Verify all four definitions before rollout.
-- No ACL updates, data backfill, or schema_version changes. Keep the columns on rollback.

ALTER TABLE bot_workflow_permissions
  ADD COLUMN binding_enabled BIGINT DEFAULT NULL,
  ADD COLUMN version_mode VARCHAR(16) DEFAULT NULL,
  ADD COLUMN primary_release_id BIGINT DEFAULT NULL,
  ADD COLUMN binding_revision BIGINT DEFAULT NULL;
