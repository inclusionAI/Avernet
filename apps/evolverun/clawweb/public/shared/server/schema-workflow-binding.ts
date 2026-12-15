import type { migrations } from './schema.js';

/**
 * Per-Bot workflow version-binding fields.
 *
 * ACL columns remain the source of direct permissions. These four nullable
 * columns are an additive binding sidecar on the same permission row:
 * - NULL in all four columns means the row predates version binding;
 * - follow/lock are the only first-phase modes;
 * - canary fields are intentionally not part of this migration.
 */
export const workflowBindingMigrations: typeof migrations = [{
  version: 171,
  // Never acquire a DDL lock on a shared MySQL/ZDAS ACL table during an app
  // restart. Operators explicitly apply workflow-bindings-v171.mysql.sql before opt-in.
  sqliteOnly: true,
  description: 'Add per-Bot workflow follow/lock binding configuration',
  sql: [
    `ALTER TABLE bot_workflow_permissions ADD COLUMN binding_enabled INTEGER DEFAULT NULL`,
    `ALTER TABLE bot_workflow_permissions ADD COLUMN version_mode VARCHAR(16) DEFAULT NULL`,
    `ALTER TABLE bot_workflow_permissions ADD COLUMN primary_release_id BIGINT DEFAULT NULL`,
    `ALTER TABLE bot_workflow_permissions ADD COLUMN binding_revision BIGINT DEFAULT NULL`,
  ],
}];
