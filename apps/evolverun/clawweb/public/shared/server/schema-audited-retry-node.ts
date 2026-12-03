import type { IDatabase } from './db.js';
import { hasRetryAuditSchema } from './schema-retry-audit.js';
import type { Migration } from './schema-types.js';

type ColumnType = 'CHAR(36)' | 'CHAR(64)' | 'VARCHAR(190)' | 'BIGINT' | 'INT';
type Table = {
  name: string;
  columns: readonly (readonly [name: string, type: ColumnType, nullable?: true])[];
  primaryKey: readonly string[];
  uniqueKeys: readonly (readonly string[])[];
};

const tables: readonly Table[] = [
  {
    name: 'audited_retry_execution_owners',
    columns: [['retry_id', 'CHAR(36)'], ['token_digest', 'CHAR(64)']],
    primaryKey: ['retry_id'],
    uniqueKeys: [],
  },
  {
    name: 'audited_retry_node_executions',
    columns: [
      ['execution_id', 'CHAR(36)'], ['retry_id', 'CHAR(36)'], ['node_execution_id', 'BIGINT'],
      ['node_id', 'VARCHAR(190)'], ['attempt', 'INT'], ['registration_digest', 'CHAR(64)'], ['completion_digest', 'CHAR(64)', true],
    ],
    primaryKey: ['execution_id'],
    uniqueKeys: [['node_execution_id'], ['retry_id', 'node_id', 'attempt']],
  },
];

function createSqliteTable(table: Table): string {
  const columns = table.columns.map(([name, type, nullable]) =>
    `${name} ${type}${type.includes('CHAR') ? ' COLLATE BINARY' : ''} ${nullable ? 'NULL' : 'NOT NULL'}`);
  const keys = [`PRIMARY KEY (${table.primaryKey.join(', ')})`, ...table.uniqueKeys.map(key => `UNIQUE (${key.join(', ')})`)];
  return `CREATE TABLE IF NOT EXISTS main.${table.name} (${[...columns, ...keys].join(', ')})`;
}

function sameKey(found: readonly (string | null)[], expected: readonly string[]): boolean {
  return found.length === expected.length && expected.every((name, i) => found[i] === name);
}

function sameUniqueKeys(found: readonly (readonly (string | null)[])[], expected: Table['uniqueKeys']): boolean {
  return found.length === expected.length && expected.every(key => found.some(parts => sameKey(parts, key)));
}

// Undefined means neither the main nor the temporary schema contains the table.
async function inspectSqliteTable(db: IDatabase, table: Table): Promise<boolean | undefined> {
  const objects = await db.query<{ schema: string; type: string }>(
    `SELECT "schema", type FROM pragma_table_list WHERE name = ? COLLATE NOCASE AND "schema" IN ('main', 'temp')`, [table.name]);
  if (objects.length === 0) return undefined;
  if (objects.length !== 1 || objects[0].schema !== 'main' || objects[0].type !== 'table') return false;
  const [definition] = await db.query<{ sql: string }>(
    `SELECT sql FROM main.sqlite_schema WHERE type = 'table' AND name = ?`, [table.name]);
  // A binary index can mask a non-binary column; table_xinfo does not expose collations.
  if (!definition?.sql || /\bCOLLATE\b(?!\s+(?:BINARY(?![\w$\u0080-\uFFFF])|"BINARY"|`BINARY`|\[BINARY\]))/i.test(definition.sql)) return false;
  const columns = await db.query<{ name: string; type: string; notnull: number; dflt_value: string | null; pk: number; hidden: number }>(
    `SELECT * FROM pragma_table_xinfo(?, 'main')`, [table.name]);
  if (columns.length !== table.columns.length || !table.columns.every(([name, type, nullable]) => {
    const column = columns.find(c => c.name === name);
    return column && column.type.toUpperCase() === type && column.notnull === (nullable ? 0 : 1) && column.hidden === 0
      && (column.dflt_value === null || (nullable && /^NULL$/i.test(column.dflt_value)))
      && column.pk === table.primaryKey.indexOf(name) + 1;
  })) return false;

  const indexes = await db.query<{ name: string; origin: string; partial: number }>(
    `SELECT name, origin, partial FROM pragma_index_list(?, 'main') WHERE "unique" = 1`, [table.name]);
  let primaryKey: (string | null)[] = [];
  const uniqueKeys: (string | null)[][] = [];
  for (const index of indexes) {
    if (index.partial !== 0) return false;
    const parts = await db.query<{ name: string | null; coll: string }>(
      `SELECT name, coll FROM pragma_index_xinfo(?, 'main') WHERE "key" = 1 ORDER BY seqno`, [index.name]);
    if (parts.some(part => part.coll !== 'BINARY')) return false;
    const key = parts.map(part => part.name);
    if (index.origin === 'pk') primaryKey = key;
    else uniqueKeys.push(key);
  }
  return sameKey(primaryKey, table.primaryKey) && sameUniqueKeys(uniqueKeys, table.uniqueKeys);
}

async function hasMysqlTable(db: IDatabase, table: Table): Promise<boolean> {
  const objects = await db.query<{ table_type: string; engine: string | null }>(
    `SELECT TABLE_TYPE AS table_type, ENGINE AS engine FROM information_schema.TABLES
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
  if (objects.length !== 1 || objects[0].table_type !== 'BASE TABLE' || objects[0].engine?.toLowerCase() !== 'innodb') return false;
  const columns = await db.query<{
    name: string; column_type: string; max_length: number | string | null; is_nullable: string;
    column_default: string | null; collation: string | null; extra: string;
  }>(`SELECT COLUMN_NAME AS name, COLUMN_TYPE AS column_type, CHARACTER_MAXIMUM_LENGTH AS max_length,
      IS_NULLABLE AS is_nullable, COLUMN_DEFAULT AS column_default, COLLATION_NAME AS collation, EXTRA AS extra
      FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
  if (columns.length !== table.columns.length || !table.columns.every(([name, type, nullable]) => {
    const column = columns.find(c => c.name === name);
    if (!column || column.is_nullable !== (nullable ? 'YES' : 'NO') || column.extra !== '' || column.column_default !== null) return false;
    return type === 'BIGINT' || type === 'INT'
      // Older servers report an optional display width; unsigned/zerofill are not compatible.
      ? column.column_type.toUpperCase().replace(/\(\d+\)$/, '') === type
      : column.column_type.toUpperCase() === type && Number(column.max_length) === Number(type.split('(')[1].slice(0, -1))
        && column.collation?.toLowerCase() === 'ascii_bin';
  })) return false;

  const parts = await db.query<{ name: string; column_name: string | null; sub_part: number | null; seq: number | string }>(
    `SELECT INDEX_NAME AS name, COLUMN_NAME AS column_name, SUB_PART AS sub_part, SEQ_IN_INDEX AS seq
      FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND NON_UNIQUE = 0
      ORDER BY INDEX_NAME, SEQ_IN_INDEX`, [table.name]);
  const indexes = new Map<string, (string | null)[]>();
  for (const part of parts) {
    const key = indexes.get(part.name) ?? [];
    if (part.sub_part !== null || Number(part.seq) !== key.length + 1) return false;
    key.push(part.column_name);
    indexes.set(part.name, key);
  }
  const primaryKey = indexes.get('PRIMARY') ?? [];
  indexes.delete('PRIMARY');
  return sameKey(primaryKey, table.primaryKey) && sameUniqueKeys([...indexes.values()], table.uniqueKeys);
}

/** Check both v164 tables and physical v162 readiness without writes or ledger reads.
 * Incompatible v164 shape returns false; metadata and v162 incompatibility errors propagate. */
export async function hasAuditedRetryNodeSchema(db: IDatabase): Promise<boolean> {
  if (db.dbType === 'noop') return false;
  const hasTable = db.dbType === 'sqlite' ? inspectSqliteTable : hasMysqlTable;
  for (const table of tables) if (!await hasTable(db, table)) return false;
  return hasRetryAuditSchema(db);
}

function incompatible(table: Table): Error {
  return new Error(`Incompatible audited retry node schema: ${table.name}`);
}

export const auditedRetryNodeMigrations: readonly Migration[] = [{
  version: 164,
  description: 'Persist audited retry execution ownership and node executions',
  sql: [],
  sqliteOnly: true,
  async migrate(db) {
    if (db.dbType !== 'sqlite') throw new Error('Only SQLite can automatically migrate audited retry node schema v164');
    if (!await hasRetryAuditSchema(db)) throw new Error('Audited retry node schema v164 requires retry audit schema v162');
    const missing = [];
    for (const table of tables) {
      const ready = await inspectSqliteTable(db, table);
      if (ready === false) throw incompatible(table);
      if (ready === undefined) missing.push(createSqliteTable(table));
    }
    if (!missing.length) return;
    // As in v163, allow partial DDL to be replayed rather than holding a SQLite
    // writer lock across asynchronous metadata reads. Verify before recording.
    await db.exec(missing.join(';\n'));
    for (const table of tables) if (!await inspectSqliteTable(db, table)) throw incompatible(table);
  },
}];
