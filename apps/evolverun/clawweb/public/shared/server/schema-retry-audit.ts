import type { IDatabase } from './db.js';
import type { Migration } from './schema-types.js';

const tables = [
  {
    name: 'run_logs',
    columns: [
      ['retry_id', 'CHAR(36)', 'Stable retry request UUID'],
      ['retry_epoch', 'INT', 'Admitted execution epoch (NULL before admission)'],
      ['event_type', 'VARCHAR(64)', 'Retry audit event type'],
      ['event_id', 'CHAR(64)', 'Lowercase SHA-256 retry event identifier'],
      ['retry_seq', 'BIGINT', 'Append order within a retry request'],
      ['event_details_json', 'TEXT', 'Sanitized retry event details as JSON'],
    ],
    index: 'uk_run_logs_retry_event',
    parts: ['flow_id', 'retry_id', 'event_id'],
  },
  {
    name: 'flow_retry_requests',
    columns: [
      ['retry_state', 'VARCHAR(24)', 'Audited retry lifecycle state'],
      ['request_fingerprint', 'CHAR(64)', 'Immutable retry request SHA-256'],
      ['admitted_retry_epoch', 'INT', 'Execution epoch allocated to this request'],
      ['admission_fingerprint', 'CHAR(64)', 'Immutable retry admission SHA-256'],
      ['claim_token', 'CHAR(36)', 'Fencing token for the current claim'],
      ['lease_expires_at_ms', 'BIGINT', 'Claim lease expiry in Unix milliseconds'],
      ['audit_next_seq', 'BIGINT', 'Next audit sequence (NULL starts at 1)'],
    ],
    index: 'uk_flow_retry_requests_admitted_epoch',
    parts: ['flow_id', 'admitted_retry_epoch'],
  },
] as const;

type AuditTable = (typeof tables)[number];
type AuditColumn = AuditTable['columns'][number];
const ascii = 'CHARACTER SET ascii COLLATE ascii_bin';
const isAscii = (type: string) => /^(VAR)?CHAR\(/.test(type);
const migrationHint = 'review scripts/sql/retry-audit-v162.mysql.sql';
const requestIdParts = ['request_id'] as const;

function columnDdl(table: AuditTable, [name, type, comment]: AuditColumn, sqlite: boolean): string {
  const base = `ALTER TABLE ${table.name} ADD COLUMN ${name} ${type}`;
  const nullable = type === 'TEXT' ? ' NULL' : ' NULL DEFAULT NULL';
  return sqlite ? `${base}${nullable}` : `${base}${isAscii(type) ? ` ${ascii}` : ''}${nullable} COMMENT '${comment}'`;
}

function indexDdl(table: AuditTable, sqlite: boolean): string {
  const columns = `(${table.parts.join(', ')})`;
  // The manual MySQL/ZDAS draft uses ALTER; ZDAS skips standalone CREATE INDEX in generic rendering.
  return sqlite ? `CREATE UNIQUE INDEX ${table.index} ON ${table.name} ${columns}`
    : `ALTER TABLE ${table.name} ADD UNIQUE KEY ${table.index} ${columns}`;
}

/** Reference definitions for the approved manual DDL; never executed by the MySQL/ZDAS migrator. */
export const retryAuditMysqlDdl = tables.flatMap(table => [
  ...table.columns.map(column => columnDdl(table, column, false)), indexDdl(table, false),
]);

function incompatible(object: string): Error {
  return new Error(`Incompatible retry audit schema: ${object}; ${migrationHint}`);
}

function compatibleNullDefault(value: string | null, sqlite: boolean, serverVersion?: string): boolean {
  // MariaDB returns unquoted text NULL for a SQL NULL default. MySQL can
  // return bare NULL for a string literal, so do not apply this rule there.
  return value == null || (sqlite ? /^\(*\s*NULL\s*\)*$/i.test(value) : value === 'NULL' && /mariadb/i.test(serverVersion ?? ''));
}

async function inspectColumns(db: IDatabase, table: AuditTable): Promise<Set<string>> {
  const present = new Set<string>();
  if (db.dbType === 'sqlite') {
    const cols = await db.query<{ name: string; type: string; notnull: number; pk: number; dflt_value: string | null; hidden: number }>(
      `PRAGMA table_xinfo(${table.name})`);
    for (const [name, type] of table.columns) {
      const column = cols.find(c => c.name.toLowerCase() === name);
      if (!column) continue;
      if (column.type.toUpperCase() !== type || column.notnull !== 0 || column.pk !== 0 || column.hidden !== 0
        || !compatibleNullDefault(column.dflt_value, true)) throw incompatible(`${table.name}.${name}`);
      present.add(name);
    }
    return present;
  }
  const cols = await db.query<{
    name: string; data_type: string; column_type: string; max_length: number | string | null; is_nullable: string;
    column_default: string | null; collation: string | null; extra: string; generation_expression: string | null;
    server_version: string;
  }>(`SELECT COLUMN_NAME AS name, DATA_TYPE AS data_type, COLUMN_TYPE AS column_type,
      CHARACTER_MAXIMUM_LENGTH AS max_length, IS_NULLABLE AS is_nullable, COLUMN_DEFAULT AS column_default,
      COLLATION_NAME AS collation, EXTRA AS extra, GENERATION_EXPRESSION AS generation_expression, VERSION() AS server_version
     FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
  for (const [name, type] of table.columns) {
    const column = cols.find(c => c.name.toLowerCase() === name);
    if (!column) continue;
    const dataType = type.split('(')[0].toLowerCase();
    const validAscii = !isAscii(type) || (column.collation?.toLowerCase() === 'ascii_bin'
      && Number(column.max_length) === Number(/\((\d+)\)/.exec(type)?.[1]));
    if (column.data_type.toLowerCase() !== dataType || !validAscii
      || /\b(?:unsigned|zerofill)\b/i.test(column.column_type) || column.is_nullable !== 'YES'
      || !compatibleNullDefault(column.column_default, false, column.server_version)
      || /\b(?:virtual|stored)\s+generated\b/i.test(column.extra) || column.generation_expression?.trim())
      throw incompatible(`${table.name}.${name}`);
    present.add(name);
  }
  return present;
}

function sameParts(found: ReadonlyArray<string | null>, expected: readonly string[]): boolean {
  return found.length === expected.length && expected.every((name, i) => found[i]?.toLowerCase() === name);
}

type IndexShape = { name?: string; parts: readonly string[] };

async function inspectIndexes(db: IDatabase, table: AuditTable, expected: readonly IndexShape[]): Promise<boolean> {
  const indexes = new Map<string, Array<string | null>>();
  if (db.dbType === 'sqlite') {
    const rows = await db.query<{ name: string; unique: number; partial: number }>(`PRAGMA index_list(${table.name})`);
    for (const row of rows) {
      const parts = row.unique === 1 && row.partial === 0 ? await db.query<{ name: string | null; coll: string }>(
        'SELECT name, coll FROM pragma_index_xinfo(?) WHERE "key" = 1 ORDER BY seqno', [row.name]) : [];
      indexes.set(row.name.toLowerCase(), parts.every(c => c.coll.toUpperCase() === 'BINARY') ? parts.map(c => c.name) : []);
    }
  } else {
    const parts = await db.query<{ name: string; column_name: string | null; non_unique: number | string; sub_part: number | null; seq: number | string }>(
      `SELECT INDEX_NAME AS name, COLUMN_NAME AS column_name, NON_UNIQUE AS non_unique, SUB_PART AS sub_part, SEQ_IN_INDEX AS seq
        FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ?`, [table.name]);
    const byName = new Map<string, typeof parts>();
    for (const part of parts) {
      const name = part.name.toLowerCase();
      const index = byName.get(name) ?? [];
      index.push(part);
      byName.set(name, index);
    }
    for (const [name, index] of byName) {
      index.sort((a, b) => Number(a.seq) - Number(b.seq));
      const fullUnique = index.every((c, i) => Number(c.non_unique) === 0 && c.sub_part == null && Number(c.seq) === i + 1);
      indexes.set(name, fullUnique ? index.map(c => c.column_name) : []);
    }
  }
  return expected.every(({ name, parts }) => {
    const named = name === undefined ? undefined : indexes.get(name);
    if (named && !sameParts(named, parts)) throw incompatible(`${table.name}.${name}`);
    return [...indexes.values()].some(found => sameParts(found, parts));
  });
}

async function inspectSqliteLogTimestamp(db: IDatabase): Promise<'present' | 'legacy' | 'missing'> {
  const columns = await db.query<{ name: string; type: string; notnull: number; hidden: number }>(
    'PRAGMA table_xinfo(run_logs)');
  const isTimestamp = (column: typeof columns[number]) => /INT/i.test(column.type) && column.notnull === 1 && column.hidden === 0;
  const timestamp = columns.find(c => c.name.toLowerCase() === 'timestamp');
  if (timestamp) return isTimestamp(timestamp) ? 'present' : 'missing';
  // The historical SQLite DDL renderer replaced the v73 identifier `timestamp`
  // with `INTEGER`, producing `INTEGER INTEGER NOT NULL`. Restore its name
  // locally without rewriting any rows or modifying historical migrations.
  const legacy = columns.find(c => c.name === 'INTEGER');
  if (legacy && legacy.type.toUpperCase() === 'INTEGER' && isTimestamp(legacy)) return 'legacy';
  return 'missing';
}

async function assertTransactionalTables(db: IDatabase): Promise<void> {
  if (db.dbType === 'sqlite') return;
  const rows = await db.query<{ name: string; engine: string | null }>(
    `SELECT TABLE_NAME AS name, ENGINE AS engine FROM information_schema.TABLES
      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('run_logs', 'flow_retry_requests', 'flow_runs')`);
  for (const name of ['run_logs', 'flow_retry_requests', 'flow_runs']) {
    if (!rows.some(row => row.name === name && row.engine?.toLowerCase() === 'innodb'))
      throw incompatible(`${name} is not a transactional table`);
  }
}

/** Read-only probe for external/managed DBs. Missing schema is not a retry capability;
 * incompatible definitions or metadata errors must never masquerade as readiness. */
export async function hasRetryAuditSchema(db: IDatabase): Promise<boolean> {
  if (db.dbType === 'noop') return false;
  if (db.dbType === 'sqlite' && await inspectSqliteLogTimestamp(db) !== 'present') return false;
  for (const table of tables) {
    if ((await inspectColumns(db, table)).size !== table.columns.length) return false;
    const expected: IndexShape[] = [{ name: table.index, parts: table.parts }];
    // v95 declared this as standalone CREATE UNIQUE INDEX, which ZDAS may skip.
    // All audited updates and locking lookups require a globally unique request ID.
    if (table.name === 'flow_retry_requests') expected.push({ parts: requestIdParts });
    if (!await inspectIndexes(db, table, expected)) return false;
  }
  await assertTransactionalTables(db);
  return true;
}

function concurrentSqliteDuplicate(error: unknown, kind: 'column' | 'index'): boolean {
  const { code, message } = (error ?? {}) as { code?: string; message?: string };
  return code === 'SQLITE_ERROR' && (kind === 'column'
    ? /^duplicate column name:/i.test(message ?? '') : /^index .* already exists$/i.test(message ?? ''));
}

export const retryAuditMigrations: readonly Migration[] = [{
  version: 162,
  description: 'Persist retry request admission, lease ownership, and flow audit events',
  sql: [],
  // MySQL/ZDAS are intentionally absent from the app migration ledger.
  sqliteOnly: true,
  async migrate(db) {
    if (db.dbType !== 'sqlite') throw incompatible('only SQLite can automatically migrate v162');
    if (!await inspectIndexes(db, tables[1], [{ parts: requestIdParts }]))
      throw incompatible('flow_retry_requests requires a full single-column UNIQUE(request_id)');
    const timestamp = await inspectSqliteLogTimestamp(db);
    if (timestamp === 'missing') throw incompatible('run_logs.timestamp');
    if (timestamp === 'legacy') {
      try { await db.exec('ALTER TABLE run_logs RENAME COLUMN "INTEGER" TO "timestamp"'); }
      catch (error) {
        const { code, message } = (error ?? {}) as { code?: string; message?: string };
        if (code !== 'SQLITE_ERROR' || !/^no such column: "?INTEGER"?$/i.test(message ?? '')
          || await inspectSqliteLogTimestamp(db) !== 'present') throw error;
      }
    }
    // SQLite migrations can resume after partial progress; verify before recording.
    for (const table of tables) {
      const present = await inspectColumns(db, table);
      const index = [{ name: table.index, parts: table.parts }];
      const hasIndex = await inspectIndexes(db, table, index);
      for (const column of table.columns) {
        if (present.has(column[0])) continue;
        try { await db.exec(columnDdl(table, column, true)); }
        catch (error) {
          if (!concurrentSqliteDuplicate(error, 'column') || !(await inspectColumns(db, table)).has(column[0])) throw error;
        }
      }
      if (hasIndex) continue;
      try { await db.exec(indexDdl(table, true)); }
      catch (error) {
        if (!concurrentSqliteDuplicate(error, 'index') || !await inspectIndexes(db, table, index)) throw error;
      }
    }
    if (!await hasRetryAuditSchema(db)) throw incompatible('missing column or unique index');
  },
}];
