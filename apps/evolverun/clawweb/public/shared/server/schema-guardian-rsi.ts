import type { IDatabase } from './db.js';

interface SqliteRow {
  name: string;
  unique?: number;
}

interface SqliteIndexColumnRow {
  seqno?: number;
  name?: string | null;
}

interface MysqlColumnRow {
  COLUMN_NAME?: string;
  column_name?: string;
  CHARACTER_MAXIMUM_LENGTH?: number | string | null;
  character_maximum_length?: number | string | null;
}

interface MysqlIndexRow {
  INDEX_NAME?: string;
  index_name?: string;
  NON_UNIQUE?: number | string;
  non_unique?: number | string;
}

async function tableExists(db: IDatabase, table: string): Promise<boolean> {
  if (db.dbType === 'sqlite') {
    const rows = await db.query<{ name: string }>(
      `SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?`,
      [table],
    );
    return rows.length > 0;
  }
  const rows = await db.query<{ TABLE_NAME?: string; table_name?: string }>(
    `SELECT TABLE_NAME FROM information_schema.TABLES
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`,
    [table],
  );
  return rows.length > 0;
}

async function hasColumn(db: IDatabase, table: string, column: string): Promise<boolean> {
  if (db.dbType === 'sqlite') {
    const rows = await db.query<{ name: string }>(`PRAGMA table_info(${table})`);
    return rows.some(row => row.name.toLowerCase() === column.toLowerCase());
  }
  const rows = await db.query<MysqlColumnRow>(
    `SELECT COLUMN_NAME FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND COLUMN_NAME = ?`,
    [table, column],
  );
  return rows.some(row => String(row.COLUMN_NAME ?? row.column_name ?? '').toLowerCase() === column.toLowerCase());
}

async function repairGuardianIdentifierLengths(db: IDatabase, table: string): Promise<void> {
  if (db.dbType === 'sqlite') return;

  const rows = await db.query<MysqlColumnRow>(
    `SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?
       AND COLUMN_NAME IN ('workflow_id', 'node_id')`,
    [table],
  );
  for (const column of ['workflow_id', 'node_id'] as const) {
    const row = rows.find(item => String(item.COLUMN_NAME ?? item.column_name ?? '').toLowerCase() === column);
    const length = Number(row?.CHARACTER_MAXIMUM_LENGTH ?? row?.character_maximum_length);
    if (Number.isFinite(length) && length < 190) {
      await db.exec(db.dialect.renderDdl(
        `ALTER TABLE ${table} MODIFY COLUMN ${column} VARCHAR(190) NULL`,
      ));
    }
  }
}

async function inspectUniqueIndex(
  db: IDatabase,
  table: string,
  indexName: string,
  column: string,
): Promise<{ exists: boolean; valid: boolean }> {
  if (db.dbType === 'sqlite') {
    const rows = await db.query<SqliteRow>(`PRAGMA index_list(${table})`);
    const index = rows.find(row => row.name.toLowerCase() === indexName.toLowerCase());
    if (!index) return { exists: false, valid: false };
    const columns = await db.query<SqliteIndexColumnRow>(
      `SELECT seqno, name FROM pragma_index_info(?) WHERE name IS NOT NULL ORDER BY seqno`,
      [index.name],
    );
    return {
      exists: true,
      valid: Number(index.unique) === 1 && columns.length === 1
        && String(columns[0]?.name ?? '').toLowerCase() === column.toLowerCase(),
    };
  }
  const rows = await db.query<MysqlIndexRow & {
    COLUMN_NAME?: string;
    column_name?: string;
    SUB_PART?: number | string | null;
    sub_part?: number | string | null;
    SEQ_IN_INDEX?: number | string;
    seq_in_index?: number | string;
  }>(
    `SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME, SUB_PART, SEQ_IN_INDEX
       FROM information_schema.STATISTICS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND INDEX_NAME = ?`,
    [table, indexName],
  );
  if (rows.length === 0) return { exists: false, valid: false };
  return {
    exists: true,
    valid: rows.length === 1
      && Number(rows[0]?.NON_UNIQUE ?? rows[0]?.non_unique) === 0
      && Number(rows[0]?.SEQ_IN_INDEX ?? rows[0]?.seq_in_index) === 1
      && (rows[0]?.SUB_PART ?? rows[0]?.sub_part) == null
      && String(rows[0]?.COLUMN_NAME ?? rows[0]?.column_name ?? '').toLowerCase() === column.toLowerCase(),
  };
}

/**
 * Guardian RSI writes into the shared healing-outcomes audit table. Older
 * ClawWeb databases may have the table but not the additive Guardian columns,
 * so inspect before altering and use a dialect-correct unique-index statement.
 */
async function migrateGuardianRsiSchema(db: IDatabase): Promise<void> {
  try {
    const table = 'workflow_healing_outcomes';
    if (!await tableExists(db, table)) return;

    if (!await hasColumn(db, table, 'evidence_json')) {
      await db.exec(db.dialect.renderDdl(
        `ALTER TABLE ${table} ADD COLUMN evidence_json TEXT COMMENT '处置审计证据JSON'`,
      ));
    }
    if (!await hasColumn(db, table, 'event_key')) {
      await db.exec(db.dialect.renderDdl(
        `ALTER TABLE ${table} ADD COLUMN event_key VARCHAR(128) COMMENT '处置审计事件幂等键'`,
      ));
    }

    // v138 widened workflow_id but legacy installations may still have
    // node_id (or both identifiers) at VARCHAR(64). Keep the repair monotonic:
    // widen only undersized columns and never shrink an existing wider schema.
    await repairGuardianIdentifierLengths(db, table);

    const index = await inspectUniqueIndex(db, table, 'uk_healing_outcome_event', 'event_key');
    if (index.valid) return;
    if (index.exists) {
      const drop = db.dbType === 'sqlite'
        ? `DROP INDEX IF EXISTS uk_healing_outcome_event`
        : `ALTER TABLE ${table} DROP INDEX uk_healing_outcome_event`;
      await db.exec(db.dialect.renderDdl(drop));
    }
    const ddl = db.dbType === 'sqlite'
      ? `CREATE UNIQUE INDEX IF NOT EXISTS uk_healing_outcome_event ON ${table} (event_key)`
      : `ALTER TABLE ${table} ADD UNIQUE INDEX uk_healing_outcome_event (event_key)`;
    await db.exec(db.dialect.renderDdl(ddl));
  } catch (error) {
    // Managed MySQL/ZDAS accounts can deny DDL even when the application has
    // to start. The repair is retried on the next boot; callers still receive
    // the original database error if they use a schema that is not provisioned.
    const message = error instanceof Error ? error.message : String(error);
    console.warn(`[clawweb] Guardian RSI schema repair skipped: ${message}`);
  }
}

export const guardianRsiMigrations = [{
  version: 177,
  description: 'Add Guardian RSI event key, evidence payload, and idempotency index',
  sql: [] as string[],
  selfHealing: true,
  recordLedgerOnce: true,
  migrate: migrateGuardianRsiSchema,
}, {
  version: 178,
  description: 'Add the read-only Guardian mechanism registry baseline',
  recordLedgerOnce: true,
  sql: [
    `CREATE TABLE IF NOT EXISTS guardian_mechanism_registry (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  registry_key VARCHAR(64) NOT NULL,
  mechanism_id VARCHAR(128) NOT NULL,
  revision VARCHAR(64) NOT NULL,
  workflow_id VARCHAR(190),
  status VARCHAR(32) NOT NULL,
  policy_digest VARCHAR(128) NOT NULL,
  operator_catalog_digest VARCHAR(128),
  provenance_json TEXT,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
  gmt_modified INTEGER NOT NULL DEFAULT (unixepoch()),
  UNIQUE (registry_key),
  INDEX idx_guardian_mechanism_scope (workflow_id, status, gmt_modified)
)`,
    `INSERT OR IGNORE INTO guardian_mechanism_registry
      (registry_key, mechanism_id, revision, workflow_id, status, policy_digest,
       operator_catalog_digest, provenance_json)
     VALUES ('792e804fe67ea9e7ab6ed0e140be6bc770e044db0640ca5710506ec94792e632',
       'guardian-policy', '1', NULL, 'baseline', 'builtin:guardian-policy-v1',
       'builtin:operators-v1', '{"source":"clawmind-guardian","promotion":"manual-only"}')`,
  ],
}];
