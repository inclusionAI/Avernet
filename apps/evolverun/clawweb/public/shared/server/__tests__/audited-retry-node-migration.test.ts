import Database from 'better-sqlite3';
import { readFileSync } from 'node:fs';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations, type IDatabase } from '../db.js';
import { dialectFor } from '../db/dialect.js';
import * as registry from '../db/migrations-registry.js';
import { auditedRetryNodeMigrations, hasAuditedRetryNodeSchema } from '../schema-audited-retry-node.js';
import { retryAuditMysqlDdl } from '../schema-retry-audit.js';
import { migrations } from '../schema.js';
import { retryAuditMysqlFixture } from './retry-audit-mysql-fixture.js';

const [migration] = auditedRetryNodeMigrations;
const owners = 'audited_retry_execution_owners';
const executions = 'audited_retry_node_executions';
const ledgerVersion = 'SELECT MAX(version) AS v FROM schema_version';
const createOwners = `CREATE TABLE ${owners} (retry_id CHAR(36) NOT NULL PRIMARY KEY, token_digest CHAR(64) NOT NULL)`;
const createExecutions = `CREATE TABLE ${executions} (
  execution_id CHAR(36) NOT NULL PRIMARY KEY, retry_id CHAR(36) NOT NULL, node_execution_id BIGINT NOT NULL UNIQUE,
  node_id VARCHAR(190) NOT NULL, attempt INT NOT NULL, registration_digest CHAR(64) NOT NULL, completion_digest CHAR(64) NULL DEFAULT NULL,
  UNIQUE (retry_id, node_id, attempt))`;

let snapshot: Buffer;
beforeAll(async () => {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const prior = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version < 164));
  try {
    await runMigrations(db, 'sqlite');
    snapshot = raw.serialize();
  } finally {
    prior.mockRestore();
    log.mockRestore();
    warn.mockRestore();
    await db.close();
  }
});

afterEach(() => vi.restoreAllMocks());

async function usingV163(use: (raw: Database.Database, db: SqliteDatabase) => Promise<void>) {
  const raw = new Database(snapshot);
  const db = new SqliteDatabase(raw);
  vi.spyOn(console, 'log').mockImplementation(() => {});
  // Keep the schema-diff and ledger assertions scoped to the v164 upgrade.
  const scope = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version <= 164));
  try { await use(raw, db); }
  finally { scope.mockRestore(); await db.close(); }
}

it('registers only one v164, after v163, and rejects a conflicting version', () => {
  const collected = registry.collectMigrations();
  expect(collected.filter(m => m.version === 164)).toEqual([migration]);
  expect(collected.indexOf(migration)).toBeGreaterThan(collected.findIndex(m => m.version === 163));
  expect(migration).toMatchObject({ sqliteOnly: true, sql: [] });
  expect(migration.selfHealing).toBeUndefined();
  const mutable = migrations as Array<(typeof migrations)[number]>;
  mutable.push({ version: 164, description: 'collision', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting retry audit migration version 164'); }
  finally { mutable.pop(); }
});

it('upgrades SQLite v163 by adding only two tables and enforces the audited keys', async () => {
  await usingV163(async (raw, db) => {
    raw.exec("INSERT INTO run_logs (flow_id,level,message,timestamp,seq) VALUES ('f','info','ordinary',1,1)");
    const existingSchema = () => raw.prepare('SELECT type, name, sql FROM main.sqlite_schema WHERE tbl_name NOT IN (?, ?) ORDER BY name').all(owners, executions);
    const schemaBefore = existingSchema();
    const logs = () => raw.prepare('SELECT * FROM run_logs').all();
    const logsBefore = logs();
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(existingSchema()).toEqual(schemaBefore);
    expect(logs()).toEqual(logsBefore);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 164 });
    expect(raw.prepare('SELECT COUNT(*) AS n FROM schema_version WHERE version = 164').get()).toEqual({ n: 1 });

    const insertOwner = raw.prepare(`INSERT INTO ${owners} VALUES (?, ?)`);
    insertOwner.run('retry', 'digest');
    expect(() => insertOwner.run('retry', 'other')).toThrow(/UNIQUE/);
    expect(() => insertOwner.run('RETRY', 'digest')).not.toThrow();
    expect(() => insertOwner.run('no-token', null)).toThrow(/NOT NULL/);
    expect(() => insertOwner.run(null, 'digest')).toThrow(/NOT NULL/);

    const insertExecution = raw.prepare(`INSERT INTO ${executions}
      (execution_id, retry_id, node_execution_id, node_id, attempt, registration_digest) VALUES (?, ?, ?, ?, ?, ?)`);
    insertExecution.run('e1', 'retry', 100, 'target', 1, 'registration');
    expect(raw.prepare(`SELECT completion_digest FROM ${executions} WHERE execution_id = ?`).get('e1')).toEqual({ completion_digest: null });
    expect(() => insertExecution.run('e1', 'retry', 101, 'target', 2, 'digest')).toThrow(/UNIQUE.*execution_id/);
    expect(() => insertExecution.run('e2', 'retry', 100, 'target', 2, 'digest')).toThrow(/UNIQUE.*node_execution_id/);
    expect(() => insertExecution.run('e2', 'retry', 101, 'target', 1, 'digest')).toThrow(/UNIQUE.*retry_id.*attempt/);
    expect(() => insertExecution.run('E1', 'retry', 101, 'target', 2, 'digest')).not.toThrow();
    expect(() => insertExecution.run('e2', 'RETRY', 102, 'target', 1, 'digest')).not.toThrow();
    expect(() => insertExecution.run('different-node', 'retry', 104, 'other', 1, 'digest')).not.toThrow();
    expect(() => insertExecution.run('e3', 'retry', 103, 'target', 3, null)).toThrow(/NOT NULL/);

    const exec = vi.spyOn(db, 'exec');
    const transaction = vi.spyOn(db, 'transaction');
    const query = vi.spyOn(db, 'query');
    expect(await hasAuditedRetryNodeSchema(db)).toBe(true);
    expect(exec).not.toHaveBeenCalled();
    expect(transaction).not.toHaveBeenCalled();
    expect(query.mock.calls.every(([sql]) => !sql.includes('schema_version'))).toBe(true);
  });
});

it('resumes after partial DDL without replacing rows or writing the ledger early', async () => {
  await usingV163(async (raw, db) => {
    const exec = db.exec.bind(db);
    const failure = new Error('disk temporarily unavailable');
    const interrupted = vi.spyOn(db, 'exec').mockImplementation(async (sql, params) => {
      if (sql.includes(`CREATE TABLE IF NOT EXISTS main.${executions}`)) {
        await exec(sql.split(';')[0]);
        throw failure;
      }
      return exec(sql, params);
    });
    await expect(runMigrations(db, 'sqlite')).rejects.toBe(failure);
    interrupted.mockRestore();
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    raw.exec(`INSERT INTO ${owners} VALUES ('retry', 'owner')`);
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
    await runMigrations(db, 'sqlite');
    expect(raw.prepare(`SELECT token_digest FROM ${owners}`).get()).toEqual({ token_digest: 'owner' });
    expect(await hasAuditedRetryNodeSchema(db)).toBe(true);
    raw.exec(`DROP TABLE ${executions}`);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 164 });
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
  });
});

it('requires physical v162 but not the separate v163 producer schema', async () => {
  await usingV163(async (raw, db) => {
    raw.exec('DROP TABLE retry_audit_producers; DROP INDEX uk_run_logs_retry_event');
    await expect(runMigrations(db, 'sqlite')).rejects.toThrow('requires retry audit schema v162');
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    raw.exec(`${createOwners}; ${createExecutions}`);
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
    raw.exec('CREATE UNIQUE INDEX uk_run_logs_retry_event ON run_logs (flow_id, retry_id, event_id)');
    expect(await hasAuditedRetryNodeSchema(db)).toBe(true);
    await runMigrations(db, 'sqlite');
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 164 });
  });
});

it.each([
  ['a missing column', createExecutions.replace('completion_digest CHAR(64) NULL DEFAULT NULL,', '')],
  ['a non-null completion digest', createExecutions.replace('NULL DEFAULT NULL', 'NOT NULL')],
  ['a non-NULL default', createExecutions.replace('DEFAULT NULL', "DEFAULT 'premature'")],
  ['a wrong integer declaration', createExecutions.replace('attempt INT', 'attempt BIGINT')],
  ['a missing unique key', createExecutions.replace('BIGINT NOT NULL UNIQUE', 'BIGINT NOT NULL')],
  ['wrong composite key order', createExecutions.replace('UNIQUE (retry_id, node_id, attempt)', 'UNIQUE (attempt, retry_id, node_id)')],
  ['an extra unique key', createExecutions.replace('registration_digest CHAR(64) NOT NULL', 'registration_digest CHAR(64) NOT NULL UNIQUE')],
  ['a non-binary column with a binary key', createExecutions.replace('retry_id CHAR(36)', 'retry_id CHAR(36) COLLATE NOCASE').replace('UNIQUE (retry_id,', 'UNIQUE (retry_id COLLATE BINARY,')],
  ['a partial unique key', `${createExecutions.replace(',\n  UNIQUE (retry_id, node_id, attempt)', '')}; CREATE UNIQUE INDEX partial_attempt ON ${executions}(retry_id, node_id, attempt) WHERE attempt > 0`],
  ['a view', `CREATE VIEW ${executions} AS SELECT 1`],
  ['a shadowing temporary table', `${createExecutions}; CREATE TEMP TABLE ${executions}(execution_id TEXT)`],
])('rejects %s in SQLite without creating the peer table or recording v164', async (_defect, ddl) => {
  await usingV163(async (raw, db) => {
    raw.exec(`${createOwners}; ${ddl}`);
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
    raw.exec(`DROP TABLE ${owners}`);
    await expect(runMigrations(db, 'sqlite')).rejects.toThrow(`Incompatible audited retry node schema: ${executions}`);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    expect(raw.prepare('SELECT name FROM main.sqlite_schema WHERE name = ?').get(owners)).toBeUndefined();
  });
});

function mysqlFixture(dbType: 'mysql' | 'zdas') {
  const v162 = retryAuditMysqlFixture();
  retryAuditMysqlDdl.forEach(ddl => v162.execute(ddl));
  const tables = [owners, executions].map(table => ({ table, table_type: 'BASE TABLE', engine: 'InnoDB' }));
  function column(table: string, name: string, column_type: string, max_length: number | null = null, is_nullable = 'NO') {
    return { table, name, column_type, max_length, is_nullable,
      column_default: null as string | null, collation: max_length === null ? null : 'ascii_bin', extra: '' };
  }
  const columns = [
    column(owners, 'retry_id', 'char(36)', 36), column(owners, 'token_digest', 'char(64)', 64),
    column(executions, 'execution_id', 'char(36)', 36), column(executions, 'retry_id', 'char(36)', 36),
    column(executions, 'node_execution_id', 'bigint(20)'), column(executions, 'node_id', 'varchar(190)', 190), column(executions, 'attempt', 'int'),
    column(executions, 'registration_digest', 'char(64)', 64), column(executions, 'completion_digest', 'char(64)', 64, 'YES'),
  ];
  function key(table: string, name: string, ...columns: string[]) {
    return columns.map((column_name, i) => ({ table, name, column_name, seq: String(i + 1), sub_part: null as number | null }));
  }
  const indexes = [
    ...key(owners, 'PRIMARY', 'retry_id'), ...key(executions, 'PRIMARY', 'execution_id'),
    ...key(executions, 'other_attempt_key_name', 'retry_id', 'node_id', 'attempt'), ...key(executions, 'uk_node', 'node_execution_id'),
  ];
  const query = vi.fn<IDatabase['query']>(async <T>(sql: string, params?: unknown[]) => {
    const legacy = v162.read<T>(sql, params);
    if (legacy !== undefined) return legacy;
    const table = params?.[0];
    if (table === owners || table === executions) {
      if (sql.includes('information_schema.TABLES')) return tables.filter(row => row.table === table) as T[];
      if (sql.includes('information_schema.COLUMNS')) return columns.filter(row => row.table === table) as T[];
      if (sql.includes('information_schema.STATISTICS')) return indexes.filter(row => row.table === table) as T[];
    }
    throw new Error(`Unexpected metadata query: ${sql}`);
  });
  const exec = vi.fn<IDatabase['exec']>(async () => { throw new Error('No writes allowed'); });
  const transaction = vi.fn<IDatabase['transaction']>(async () => { throw new Error('No write transaction allowed'); });
  const db: IDatabase = { dbType, dialect: dialectFor(dbType), query, exec, transaction, close: async () => {} };
  return { db, query, exec, transaction, tables, columns, indexes, v162 };
}

it.each(['mysql', 'zdas'] as const)('probes the physical %s schema and v162 without writes or ledger access', async dbType => {
  const { db, query, exec, transaction, v162 } = mysqlFixture(dbType);
  expect(await hasAuditedRetryNodeSchema(db)).toBe(true);
  v162.indexes.length = 0;
  expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
  await expect(migration.migrate!(db)).rejects.toThrow('Only SQLite');
  expect(exec).not.toHaveBeenCalled();
  expect(transaction).not.toHaveBeenCalled();
  expect(query.mock.calls.every(([sql]) => /^SELECT\b/.test(sql) && !sql.includes('schema_version'))).toBe(true);
});

it.each(['missing', 'view', 'engine', 'unsigned', 'collation', 'nullability', 'default', 'prefix', 'key order', 'not primary', 'missing unique key'])
  ('rejects %s in externally provisioned metadata', async defect => {
    const { db, exec, tables, columns, indexes } = mysqlFixture('zdas');
    const registration = columns.find(c => c.name === 'registration_digest')!;
    const completion = columns.find(c => c.name === 'completion_digest')!;
    const attempt = columns.find(c => c.name === 'attempt')!;
    if (defect === 'missing') tables.pop();
    if (defect === 'view') tables[0].table_type = 'VIEW';
    if (defect === 'engine') tables[1].engine = 'MyISAM';
    if (defect === 'unsigned') attempt.column_type = 'int(11) unsigned';
    if (defect === 'collation') registration.collation = 'ascii_general_ci';
    if (defect === 'nullability') completion.is_nullable = 'NO';
    if (defect === 'default') completion.column_default = '';
    if (defect === 'prefix') indexes[2].sub_part = 20;
    if (defect === 'key order') [indexes[2].column_name, indexes[3].column_name] = [indexes[3].column_name, indexes[2].column_name];
    if (defect === 'not primary') indexes[1].name = 'unique_execution_id';
    if (defect === 'missing unique key') indexes.pop();
    expect(await hasAuditedRetryNodeSchema(db)).toBe(false);
    expect(exec).not.toHaveBeenCalled();
  });

it('propagates metadata failures and rejects NoOp without attempting metadata access', async () => {
  const { db, query, exec } = mysqlFixture('mysql');
  const failure = new Error('metadata offline');
  query.mockRejectedValueOnce(failure);
  await expect(hasAuditedRetryNodeSchema(db)).rejects.toBe(failure);
  query.mockClear();
  expect(await hasAuditedRetryNodeSchema({ ...db, dbType: 'noop' })).toBe(false);
  expect(query).not.toHaveBeenCalled();
  expect(exec).not.toHaveBeenCalled();
});

it('allows only the two new tables in the manual DDL', () => {
  const script = readFileSync(new URL('../../../../scripts/sql/retry-audit-nodes-v164.mysql.sql', import.meta.url), 'utf8');
  const statements = script.replace(/^--.*$/gm, '').split(';').map(s => s.trim().replace(/\s+/g, ' ')).filter(Boolean);
  const ddl = statements.filter(s => !/^(?:SELECT|SHOW)\b/.test(s));
  const ascii = (length: number) => `CHAR(${length}) CHARACTER SET ascii COLLATE ascii_bin`;
  expect(ddl).toEqual([
    `CREATE TABLE ${owners} ( retry_id ${ascii(36)} NOT NULL, token_digest ${ascii(64)} NOT NULL, PRIMARY KEY (retry_id) ) ENGINE=InnoDB`,
    `CREATE TABLE ${executions} ( execution_id ${ascii(36)} NOT NULL, retry_id ${ascii(36)} NOT NULL, node_execution_id BIGINT NOT NULL, node_id VARCHAR(190) CHARACTER SET ascii COLLATE ascii_bin NOT NULL, attempt INT NOT NULL, registration_digest ${ascii(64)} NOT NULL, completion_digest ${ascii(64)} NULL, PRIMARY KEY (execution_id), UNIQUE KEY uk_audited_retry_node_execution (node_execution_id), UNIQUE KEY uk_audited_retry_attempt (retry_id, node_id, attempt) ) ENGINE=InnoDB`,
  ]);
});
