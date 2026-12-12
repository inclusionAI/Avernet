import type { IDatabase } from './db.js';
import { hasRetryAuditSchema } from './schema-retry-audit.js';
import type { Migration } from './schema-types.js';

const tables = [
  {
    name: 'retry_audit_producers',
    columns: [['producer_id', 36], ['owner_fingerprint', 64], ['durable_through', null, '0']],
    primaryKey: ['producer_id'],
  },
  {
    name: 'retry_audit_producer_receipts',
    columns: [['producer_id', 36], ['producer_seq', null], ['event_fingerprint', 64]],
    primaryKey: ['producer_id', 'producer_seq'],
  },
] as const;
type ProducerTable = typeof tables[number];

function declaredType(length: number | null): string {
  return length === null ? 'BIGINT' : `CHAR(${length})`;
}

function createSqliteTable(table: ProducerTable): string {
  const columns = table.columns.map(([name, length, defaultValue]) =>
    `${name} ${declaredType(length)}${length === null ? '' : ' COLLATE BINARY'} NOT NULL${defaultValue === undefined ? '' : ` DEFAULT ${defaultValue}`}`);
  return `CREATE TABLE IF NOT EXISTS main.${table.name} (${columns.join(', ')}, PRIMARY KEY (${table.primaryKey.join(', ')}))`;
}

// Undefined means the main and temporary schemas do not contain the table.
async function inspectSqliteTable(db: IDatabase, table: ProducerTable): Promise<boolean | undefined> {
  const objects = await db.query<{ schema: string; type: string }>(
    `SELECT "schema", type FROM pragma_table_list WHERE name = ? COLLATE NOCASE AND "schema" IN ('main', 'temp')`, [table.name]);
  if (objects.length === 0) return undefined;
  // Exclude views, virtual tables, and temp objects that would shadow the main table.
  if (objects.length !== 1 || objects[0].schema !== 'main' || objects[0].type !== 'table') return false;
  const [definition] = await db.query<{ sql: string }>(
    `SELECT sql FROM main.sqlite_schema WHERE type = 'table' AND name = ?`, [table.name]);
  // table_xinfo does not expose column collations, and a BINARY primary-key
  // index can mask a NOCASE column. Allow only implicit or explicit BINARY.
  if (!definition?.sql || /\bCOLLATE\b(?!\s+(?:BINARY(?![\w$\u0080-\uFFFF])|"BINARY"|`BINARY`|\[BINARY\]))/i.test(definition.sql)) return false;
  const columns = await db.query<{ name: string; type: string; notnull: number; dflt_value: string | null; pk: number; hidden: number }>(
    `SELECT * FROM pragma_table_xinfo(?, 'main')`, [table.name]);
  const primaryKey: readonly string[] = table.primaryKey;
  if (columns.length !== table.columns.length || !table.columns.every(([name, length, defaultValue]) => {
    const column = columns.find(c => c.name === name);
    return column && column.type.toUpperCase() === declaredType(length) && column.notnull === 1 && column.hidden === 0
      && column.dflt_value === (defaultValue ?? null) && column.pk === primaryKey.indexOf(name) + 1;
  })) return false;

  const uniqueIndexes = await db.query<{ name: string; origin: string; partial: number }>(
    `SELECT name, origin, partial FROM pragma_index_list(?, 'main') WHERE "unique" = 1`, [table.name]);
  if (uniqueIndexes.length !== 1 || uniqueIndexes[0].origin !== 'pk' || uniqueIndexes[0].partial !== 0) return false;
  const key = await db.query<{ name: string | null; coll: string }>(
    `SELECT name, coll FROM pragma_index_xinfo(?, 'main') WHERE "key" = 1 ORDER BY seqno`, [uniqueIndexes[0].name]);
  return key.length === primaryKey.length && key.every((part, i) => part.name === primaryKey[i] && part.coll === 'BINARY');
}

async function hasMysqlTable(db: IDatabase, table: ProducerTable): Promise<boolean> {
  const objects = await db.query<{ table_type: string; engine: string | null }>(
    `SELECT TABLE_TYPE AS table_type, ENGINE AS engine FROM information_schema.TABLES
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
  if (objects.length !== 1 || objects[0].table_type !== 'BASE TABLE' || objects[0].engine?.toLowerCase() !== 'innodb') return false;
  const columns = await db.query<{
    name: string; column_type: string; max_length: number | string | null; is_nullable: string;
    column_default: number | string | null; collation: string | null; extra: string;
  }>(`SELECT COLUMN_NAME AS name, COLUMN_TYPE AS column_type, CHARACTER_MAXIMUM_LENGTH AS max_length,
      IS_NULLABLE AS is_nullable, COLUMN_DEFAULT AS column_default, COLLATION_NAME AS collation, EXTRA AS extra
      FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
  if (columns.length !== table.columns.length || !table.columns.every(([name, length, defaultValue]) => {
    const column = columns.find(c => c.name === name);
    if (!column || column.is_nullable !== 'NO' || column.extra !== '') return false;
    if (defaultValue === undefined ? column.column_default !== null : String(column.column_default) !== defaultValue) return false;
    return length === null
      ? /^bigint(?:\(\d+\))?$/i.test(column.column_type) // signed; older servers include display width
      : column.column_type.toUpperCase() === declaredType(length) && Number(column.max_length) === length
        && column.collation?.toLowerCase() === 'ascii_bin';
  })) return false;

  const key = await db.query<{ name: string; column_name: string | null; sub_part: number | null; seq: number | string }>(
    `SELECT INDEX_NAME AS name, COLUMN_NAME AS column_name, SUB_PART AS sub_part, SEQ_IN_INDEX AS seq
      FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? AND NON_UNIQUE = 0
      ORDER BY SEQ_IN_INDEX`, [table.name]);
  return key.length === table.primaryKey.length && key.every((part, i) => part.name === 'PRIMARY'
    && Number(part.seq) === i + 1 && part.sub_part === null && part.column_name === table.primaryKey[i]);
}

/** Read-only readiness check for both producer tables and the physical v162
 * schema. Missing/incompatible producer tables return false; metadata errors
 * (including v162's incompatibility errors) propagate. The ledger is not read. */
export async function hasRetryAuditProducerSchema(db: IDatabase): Promise<boolean> {
  if (db.dbType === 'noop') return false;
  const hasTable = db.dbType === 'sqlite' ? inspectSqliteTable : hasMysqlTable;
  for (const table of tables) if (!await hasTable(db, table)) return false;
  return hasRetryAuditSchema(db);
}

function incompatible(table: ProducerTable): Error {
  return new Error(`Incompatible retry audit producer schema: ${table.name}`);
}

export const retryAuditProducerMigrations: readonly Migration[] = [{
  version: 163,
  description: 'Persist retry audit producer watermarks and event receipts',
  sql: [],
  sqliteOnly: true,
  async migrate(db) {
    if (db.dbType !== 'sqlite') throw new Error('Only SQLite can automatically migrate retry audit producer schema v163');
    if (!await hasRetryAuditSchema(db)) throw new Error('Retry audit producer schema v163 requires retry audit schema v162');
    const missing = [];
    for (const table of tables) {
      const ready = await inspectSqliteTable(db, table);
      if (ready === false) throw incompatible(table);
      if (ready === undefined) missing.push(createSqliteTable(table));
    }
    if (!missing.length) return;
    // Do not hold a SQLite writer lock across async metadata reads: a second
    // connection on the same JS thread can block that thread waiting for it.
    // Like v162, interrupted DDL is replayable and only recorded after verification.
    await db.exec(missing.join(';\n'));
    for (const table of tables) if (!await inspectSqliteTable(db, table)) throw incompatible(table);
  },
}];
