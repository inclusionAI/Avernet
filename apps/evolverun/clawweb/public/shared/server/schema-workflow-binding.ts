import type { migrations } from './schema.js';

// TEXT affinity alone does not enforce the 64 lowercase hex characters.
function sqliteHashCheck(column: string): string {
  return `CHECK (typeof(${column}) = 'text' AND length(${column}) = 64
      AND instr(${column}, char(0)) = 0 AND ${column} NOT GLOB '*[^0-9a-f]*')`;
}

/**
 * Per-Bot workflow version bindings and launch admissions.
 *
 * ACL columns remain the source of direct permissions. The nullable binding
 * columns are additive on the same permission row:
 * - NULL in all four v171 columns means the row predates version binding;
 * - follow/lock are the only first-phase modes;
 * - v173 reserves previous_release_id without changing binding behavior;
 * - v174 stores frozen admission references separately from mutable ACLs.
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
}, {
  version: 173,
  // Like v171, shared MySQL/ZDAS schema changes are operator-only.
  sqliteOnly: true,
  description: 'Add nullable previous release ID to per-Bot workflow bindings',
  sql: [
    `ALTER TABLE bot_workflow_permissions ADD COLUMN previous_release_id BIGINT DEFAULT NULL`,
  ],
}, {
  version: 174,
  // MySQL/ZDAS operators provision workflow-bindings-v174.mysql.sql separately.
  sqliteOnly: true,
  description: 'Persist workflow launch admissions and their optional engine flow bindings',
  sql: [
    // SQLite distinguishes blobs from text in unique keys. Check the ASCII range
    // explicitly and reject embedded NULs, where length() and GLOB stop reading.
    `CREATE TABLE IF NOT EXISTS workflow_launch_admissions (
      launch_hash TEXT NOT NULL PRIMARY KEY ${sqliteHashCheck('launch_hash')},
      request_hash TEXT NOT NULL ${sqliteHashCheck('request_hash')},
      admission_id TEXT NOT NULL UNIQUE ${sqliteHashCheck('admission_id')},
      descriptor_json TEXT NOT NULL,
      flow_id VARCHAR(128) COLLATE BINARY DEFAULT NULL UNIQUE
        CHECK (flow_id IS NULL OR (typeof(flow_id) = 'text' AND length(flow_id) <= 128
          AND instr(flow_id, char(0)) = 0 AND flow_id NOT GLOB ('*[^' || char(1) || '-' || char(127) || ']*'))),
      gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
      gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
    )`,
    `CREATE TRIGGER IF NOT EXISTS trg_workflow_launch_admissions_update
      AFTER UPDATE OF flow_id ON workflow_launch_admissions FOR EACH ROW
      WHEN NEW.flow_id IS NOT OLD.flow_id AND NEW.gmt_modified = OLD.gmt_modified
      BEGIN
        UPDATE workflow_launch_admissions SET gmt_modified = (unixepoch()) WHERE launch_hash = NEW.launch_hash;
      END`,
  ],
}, {
  version: 175,
  sqliteOnly: true,
  description: 'Fence workflow launches to an exact pair of online publications',
  sql: [
    `CREATE TABLE IF NOT EXISTS workflow_instance_rollouts (
      permission_id INTEGER NOT NULL PRIMARY KEY,
      binding_revision INTEGER NOT NULL,
      phase VARCHAR(16) NOT NULL,
      restored_online_id VARCHAR(128) DEFAULT NULL,
      plan_json TEXT NOT NULL,
      gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
    )`,
  ],
}];
