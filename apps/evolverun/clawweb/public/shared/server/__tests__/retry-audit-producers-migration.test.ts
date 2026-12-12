import Database from 'better-sqlite3';
import { readFileSync } from 'node:fs';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations, type IDatabase } from '../db.js';
import { dialectFor } from '../db/dialect.js';
import * as registry from '../db/migrations-registry.js';
import { migrations } from '../schema.js';
import { retryAuditMysqlDdl } from '../schema-retry-audit.js';
import { hasRetryAuditProducerSchema, retryAuditProducerMigrations } from '../schema-retry-audit-producers.js';
import { retryAuditMysqlFixture } from './retry-audit-mysql-fixture.js';

const migration = retryAuditProducerMigrations[0];
const producers = 'retry_audit_producers';
const receipts = 'retry_audit_producer_receipts';
const ledgerVersion = 'SELECT MAX(version) AS v FROM schema_version';
const createProducers = `CREATE TABLE ${producers} (
  producer_id CHAR(36) NOT NULL PRIMARY KEY, owner_fingerprint CHAR(64) NOT NULL, durable_through BIGINT NOT NULL DEFAULT 0)`;
const createReceipts = `CREATE TABLE ${receipts} (
  producer_id CHAR(36) NOT NULL, producer_seq BIGINT NOT NULL, event_fingerprint CHAR(64) NOT NULL, PRIMARY KEY (producer_id, producer_seq))`;

afterEach(() => vi.restoreAllMocks());

let v162Snapshot: Buffer;
beforeAll(async () => {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const prior = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version < 163));
  try {
    await runMigrations(db, 'sqlite');
    v162Snapshot = raw.serialize();
  } finally {
    prior.mockRestore();
    log.mockRestore();
    warn.mockRestore();
    await db.close();
  }
});

async function withV162(use: (raw: Database.Database, db: SqliteDatabase) => Promise<void>) {
  const raw = new Database(v162Snapshot);
  const db = new SqliteDatabase(raw);
  vi.spyOn(console, 'log').mockImplementation(() => {});
  // Isolate the v163 upgrade from subsequent migrations.
  const scope = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version <= 163));
  try { await use(raw, db); }
  finally { scope.mockRestore(); await db.close(); }
}

it('registers SQLite-only v163 after v162 and fails on a registry collision', () => {
  const collected = registry.collectMigrations();
  expect(collected.filter(m => m.version === 163)).toEqual([migration]);
  expect(collected.indexOf(migration)).toBeGreaterThan(collected.findIndex(m => m.version === 162));
  expect(migration).toMatchObject({ sqliteOnly: true, sql: [] });
  expect(migration.selfHealing).toBeUndefined();
  const mutable = migrations as Array<(typeof migrations)[number]>;
  mutable.push({ version: 163, description: 'collision', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting retry audit migration version 163'); }
  finally { mutable.pop(); }
});

it('upgrades SQLite v162 additively and gives producers and receipts the required keys and defaults', async () => {
  await withV162(async (raw, db) => {
    raw.exec("INSERT INTO run_logs (flow_id,level,message,timestamp,seq) VALUES ('f','info','existing',1,1)");
    const existingSchema = () => raw.prepare(`SELECT type, name, sql FROM sqlite_schema
      WHERE name NOT LIKE '%retry_audit_producer%' ORDER BY name`).all();
    const schemaBefore = existingSchema();
    const logsBefore = raw.prepare('SELECT * FROM run_logs').all();
    const exec = vi.spyOn(db, 'exec');
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
    expect(exec).not.toHaveBeenCalled();
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(existingSchema()).toEqual(schemaBefore);
    expect(raw.prepare('SELECT * FROM run_logs').all()).toEqual(logsBefore);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    expect(raw.prepare('SELECT COUNT(*) AS n FROM schema_version WHERE version = 163').get()).toEqual({ n: 1 });
    exec.mockClear();
    expect(await hasRetryAuditProducerSchema(db)).toBe(true);
    expect(exec).not.toHaveBeenCalled();

    const insertProducer = raw.prepare(`INSERT INTO ${producers} (producer_id, owner_fingerprint) VALUES (?, ?)`);
    insertProducer.run('p1', 'owner');
    expect(raw.prepare(`SELECT durable_through FROM ${producers} WHERE producer_id = 'p1'`).get()).toEqual({ durable_through: 0 });
    expect(() => insertProducer.run('p1', 'other')).toThrow(/UNIQUE/);
    expect(() => insertProducer.run('P1', 'owner')).not.toThrow();
    expect(() => insertProducer.run('p2', null)).toThrow(/NOT NULL/);

    const insertReceipt = raw.prepare(`INSERT INTO ${receipts} VALUES (?, ?, ?)`);
    insertReceipt.run('p1', 1, 'event');
    expect(() => insertReceipt.run('p1', 1, 'other')).toThrow(/UNIQUE/);
    expect(() => insertReceipt.run('p1', 2, 'event')).not.toThrow();
    expect(() => insertReceipt.run('P1', 1, 'event')).not.toThrow();
    expect(() => insertReceipt.run('p1', null, 'event')).toThrow(/NOT NULL/);
  });
});

it('finishes a compatible partial SQLite installation without touching its data', async () => {
  await withV162(async (raw, db) => {
    raw.exec(`${createProducers}; INSERT INTO ${producers} VALUES ('p1', 'owner', 7)`);
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
    await runMigrations(db, 'sqlite');
    expect(await hasRetryAuditProducerSchema(db)).toBe(true);
    expect(raw.prepare(`SELECT durable_through FROM ${producers}`).get()).toEqual({ durable_through: 7 });
  });
});

it.each([
  ['an absent event fingerprint', createReceipts.replace('event_fingerprint CHAR(64) NOT NULL, ', '')],
  ['a nullable key column', createReceipts.replace('producer_seq BIGINT NOT NULL', 'producer_seq BIGINT')],
  ['the wrong key order', createReceipts.replace('PRIMARY KEY (producer_id, producer_seq)', 'PRIMARY KEY (producer_seq, producer_id)')],
  ['a unique key in place of the primary key', createReceipts.replace('PRIMARY KEY', 'UNIQUE')],
  ['case-insensitive producer IDs', createReceipts.replace('CHAR(36) NOT NULL', 'CHAR(36) COLLATE NOCASE NOT NULL')],
  ['a case-insensitive column masked by a binary receipt key', createReceipts
    .replace('CHAR(36) NOT NULL', 'CHAR(36) COLLATE /* not the primary-key collation */ NOCASE NOT NULL')
    .replace('KEY (producer_id,', 'KEY (producer_id COLLATE BINARY,')],
  ['a view', `CREATE VIEW ${receipts} AS SELECT 'p' AS producer_id, 1 AS producer_seq, 'e' AS event_fingerprint`],
])('rejects %s without creating the missing peer table or recording v163', async (_defect, ddl) => {
  await withV162(async (raw, db) => {
    raw.exec(`${createProducers}; ${ddl}`);
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
    raw.exec(`DROP TABLE ${producers}`);
    await expect(runMigrations(db, 'sqlite')).rejects.toThrow(`Incompatible retry audit producer schema: ${receipts}`);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 162 });
    expect(raw.prepare('SELECT name FROM sqlite_schema WHERE name = ?').get(producers)).toBeUndefined();
  });
});

it.each([
  ['a case-insensitive column masked by a binary producer key', createProducers
    .replace('CHAR(36) NOT NULL PRIMARY KEY', 'CHAR(36) COLLATE NOCASE NOT NULL')
    .replace('DEFAULT 0)', 'DEFAULT 0, PRIMARY KEY (producer_id COLLATE BINARY))')],
  ['a nonzero watermark default', createProducers.replace('DEFAULT 0', 'DEFAULT 1')],
])('rejects %s in SQLite producer schema', async (_defect, ddl) => {
  await withV162(async (raw, db) => {
    raw.exec(`${ddl}; ${createReceipts}`);
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
    await expect(runMigrations(db, 'sqlite')).rejects.toThrow(`Incompatible retry audit producer schema: ${producers}`);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 162 });
  });
});

it('does not trust a v163 ledger row once the physical receipts table is missing', async () => {
  await withV162(async (raw, db) => {
    await runMigrations(db, 'sqlite');
    raw.exec(`DROP TABLE ${receipts}`);
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 163 });
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
  });
});

it('requires physical v162 even if the SQLite ledger records it', async () => {
  await withV162(async (raw, db) => {
    raw.exec('DROP INDEX uk_run_logs_retry_event');
    await expect(runMigrations(db, 'sqlite')).rejects.toThrow('requires retry audit schema v162');
    expect(raw.prepare(ledgerVersion).get()).toEqual({ v: 162 });
    raw.exec(`${createProducers}; ${createReceipts}`);
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
  });
});

function mysqlProducerFixture(dbType: 'mysql' | 'zdas') {
  const v162 = retryAuditMysqlFixture();
  retryAuditMysqlDdl.forEach(ddl => v162.execute(ddl));
  const objects = [producers, receipts].map(table => ({ table, engine: 'InnoDB', table_type: 'BASE TABLE' }));
  const columns = [
    [producers, 'producer_id', 36], [producers, 'owner_fingerprint', 64], [producers, 'durable_through', null],
    [receipts, 'producer_id', 36], [receipts, 'producer_seq', null], [receipts, 'event_fingerprint', 64],
  ].map(([table, name, max_length]) => ({
    table, name, max_length, column_type: max_length === null ? 'bigint(20)' : `char(${max_length})`,
    is_nullable: 'NO', column_default: name === 'durable_through' ? '0' : null,
    collation: max_length === null ? null : 'ascii_bin', extra: '',
  }));
  const indexes = [[producers, 'producer_id', 1], [receipts, 'producer_id', 1], [receipts, 'producer_seq', 2]]
    .map(([table, column_name, seq]) => ({ table, name: 'PRIMARY', column_name, seq, sub_part: null as number | null }));
  const query = vi.fn<IDatabase['query']>(async <T>(sql: string, params?: unknown[]) => {
    const legacy = v162.read<T>(sql, params);
    if (legacy !== undefined) return legacy;
    if (params?.[0] === producers || params?.[0] === receipts) {
      const table = params[0];
      if (sql.includes('information_schema.TABLES')) return objects.filter(row => row.table === table) as T[];
      if (sql.includes('information_schema.COLUMNS')) return columns.filter(row => row.table === table) as T[];
      if (sql.includes('information_schema.STATISTICS')) return indexes.filter(row => row.table === table) as T[];
    }
    throw new Error(`Unexpected metadata query: ${sql}`);
  });
  const exec = vi.fn<IDatabase['exec']>(async () => { throw new Error('No writes allowed'); });
  const transaction = vi.fn<IDatabase['transaction']>(async () => { throw new Error('No write transaction allowed'); });
  const db: IDatabase = { dbType, dialect: dialectFor(dbType), query, exec, transaction, close: async () => {} };
  return { db, exec, query, transaction, objects, columns, indexes, v162 };
}

it.each(['mysql', 'zdas'] as const)('probes physical %s schema without writes or ledger reads', async dbType => {
  const { db, exec, query, transaction, v162 } = mysqlProducerFixture(dbType);
  expect(await hasRetryAuditProducerSchema(db)).toBe(true);
  v162.indexes.length = 0;
  expect(await hasRetryAuditProducerSchema(db)).toBe(false);
  await expect(migration.migrate!(db)).rejects.toThrow('Only SQLite');
  expect(exec).not.toHaveBeenCalled();
  expect(transaction).not.toHaveBeenCalled();
  expect(query.mock.calls.every(([sql]) => /^SELECT\b/.test(sql) && !sql.includes('schema_version'))).toBe(true);
});

it.each(['missing', 'engine', 'view', 'column', 'length', 'collation', 'nullability', 'unsigned', 'generation', 'default', 'prefix', 'key order', 'not primary'])
  ('rejects %s in externally provisioned metadata', async defect => {
    const { db, exec, columns, indexes, objects } = mysqlProducerFixture('zdas');
    const watermark = columns.find(c => c.name === 'durable_through')!;
    const fingerprint = columns.find(c => c.name === 'event_fingerprint')!;
    const sequenceKeyPart = indexes.find(i => i.column_name === 'producer_seq')!;
    if (defect === 'missing') objects.pop();
    if (defect === 'engine') objects[1].engine = 'MyISAM';
    if (defect === 'view') objects[1].table_type = 'VIEW';
    if (defect === 'column') columns.pop();
    if (defect === 'length') fingerprint.max_length = 63;
    if (defect === 'collation') fingerprint.collation = 'ascii_general_ci';
    if (defect === 'nullability') watermark.is_nullable = 'YES';
    if (defect === 'unsigned') watermark.column_type = 'bigint unsigned';
    if (defect === 'generation') fingerprint.extra = 'STORED GENERATED';
    if (defect === 'default') watermark.column_default = '1';
    if (defect === 'prefix') indexes[0].sub_part = 10;
    if (defect === 'key order') sequenceKeyPart.seq = 1;
    if (defect === 'not primary') sequenceKeyPart.name = 'secondary';
    expect(await hasRetryAuditProducerSchema(db)).toBe(false);
    expect(exec).not.toHaveBeenCalled();
  });

it('propagates metadata failures and never accepts a NoOp database', async () => {
  const { db, query, exec } = mysqlProducerFixture('mysql');
  const failure = new Error('metadata unavailable');
  query.mockRejectedValueOnce(failure);
  await expect(hasRetryAuditProducerSchema(db)).rejects.toBe(failure);
  query.mockClear();
  expect(await hasRetryAuditProducerSchema({ ...db, dbType: 'noop' })).toBe(false);
  expect(query).not.toHaveBeenCalled();
  expect(exec).not.toHaveBeenCalled();
});

it('keeps the manual DDL to exactly the two additive InnoDB definitions', () => {
  const script = readFileSync(new URL('../../../../scripts/sql/retry-audit-producers-v163.mysql.sql', import.meta.url), 'utf8');
  const statements = script.replace(/^--.*$/gm, '').split(';').map(s => s.trim().replace(/\s+/g, ' ')).filter(Boolean);
  const ddl = statements.filter(s => !/^(?:SELECT|SHOW)\b/.test(s));
  const ascii = (length: number) => `CHAR(${length}) CHARACTER SET ascii COLLATE ascii_bin NOT NULL`;
  expect(ddl).toEqual([
    `CREATE TABLE ${producers} ( producer_id ${ascii(36)}, owner_fingerprint ${ascii(64)}, durable_through BIGINT NOT NULL DEFAULT 0, PRIMARY KEY (producer_id) ) ENGINE=InnoDB`,
    `CREATE TABLE ${receipts} ( producer_id ${ascii(36)}, producer_seq BIGINT NOT NULL, event_fingerprint ${ascii(64)}, PRIMARY KEY (producer_id, producer_seq) ) ENGINE=InnoDB`,
  ]);
});
