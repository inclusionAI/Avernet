import type { IDatabase } from './db.js';
import type { Migration } from './schema-types.js';

export const recoveryBatchTable = 'workflow_run_recovery_batches';
export const recoveryBatchActiveKey = 'uk_run_recovery_batch_active_scope';

// Binary identifiers keep workflow scopes case-sensitive (and preserve trailing
// spaces) on MySQL regardless of the database's default collation. Keep the
// scoped index under 767 bytes without prefixing the unique active-scope key.
export function runRecoveryBatchDdl(db: Pick<IDatabase, 'dbType' | 'dialect'>): string {
  const sqlite = db.dbType === 'sqlite';
  const scopeType = sqlite ? 'TEXT' : 'VARBINARY(640)';
  const ddl = `CREATE TABLE IF NOT EXISTS ${recoveryBatchTable} (
  batch_id ${sqlite ? 'TEXT' : 'VARBINARY(64)'} NOT NULL PRIMARY KEY,
  scope ${scopeType} NOT NULL,
  owner_id VARCHAR(255) NOT NULL,
  expires_at_ms BIGINT NOT NULL,
  kind VARCHAR(7) NOT NULL,
  revision BIGINT NOT NULL,
  batch_json MEDIUMTEXT NOT NULL,
  active_scope ${scopeType} DEFAULT NULL,
  started_at_ms BIGINT DEFAULT NULL,
  updated_at_ms BIGINT NOT NULL,
  UNIQUE INDEX ${recoveryBatchActiveKey} (active_scope),
  INDEX idx_run_recovery_batch_latest (scope, kind, started_at_ms),
  INDEX idx_run_recovery_batch_preview_expiry (kind, expires_at_ms, batch_id)
)`;
  if (sqlite) return db.dialect.renderDdl(ddl);
  return db.dbType === 'mysql' ? `${ddl} ENGINE=InnoDB` : ddl;
}

/** A projection alone would accept a partial schema without the concurrency fence. */
export async function hasRecoveryBatchActiveKey(db: IDatabase): Promise<boolean> {
  if (db.dbType === 'sqlite') {
    const rows = await db.query(`SELECT 1 FROM pragma_index_list('${recoveryBatchTable}') AS indexes
      JOIN pragma_index_info(indexes.name) AS cols
      WHERE indexes."unique" = 1 AND indexes.partial = 0
        AND EXISTS (SELECT 1 FROM pragma_table_xinfo('${recoveryBatchTable}')
          WHERE name = 'active_scope' AND "notnull" = 0 AND hidden = 0)
      GROUP BY indexes.name HAVING COUNT(*) = 1 AND MAX(cols.name) = 'active_scope'`);
    return rows.length > 0;
  }
  const rows = await db.query(`SELECT 1 FROM information_schema.STATISTICS AS indexes
    WHERE indexes.TABLE_SCHEMA = DATABASE() AND indexes.TABLE_NAME = ? AND indexes.INDEX_NAME = ?
      AND EXISTS (SELECT 1 FROM information_schema.COLUMNS AS cols
        WHERE cols.TABLE_SCHEMA = indexes.TABLE_SCHEMA AND cols.TABLE_NAME = indexes.TABLE_NAME
          AND cols.COLUMN_NAME = 'active_scope' AND cols.IS_NULLABLE = 'YES')
    GROUP BY INDEX_NAME HAVING COUNT(*) = 1
      AND MAX(NON_UNIQUE) = 0 AND MAX(COLUMN_NAME) = 'active_scope' AND MAX(SUB_PART) IS NULL`,
  [recoveryBatchTable, recoveryBatchActiveKey]);
  return rows.length > 0;
}

export const runRecoveryBatchVersion = 165;
export const runRecoveryLaunchOriginVersion = 166;
export const runRecoveryLaunchOriginDdl = "ALTER TABLE flow_runs ADD COLUMN launch_origin_json TEXT NULL DEFAULT NULL COMMENT 'Original Bot and session from trusted engine registration; no credentials'";

export const runRecoveryBatchMigrations: readonly Migration[] = [{
  version: runRecoveryBatchVersion,
  description: 'Persist workflow run recovery batches and their active scope',
  sql: [],
  async migrate(db) {
    await db.exec(runRecoveryBatchDdl(db));
  },
}, {
  version: runRecoveryLaunchOriginVersion,
  description: 'Capture workflow recovery launch origin once at trusted engine registration',
  sql: [runRecoveryLaunchOriginDdl],
}];
