import Database from 'better-sqlite3';
import { readFileSync } from 'node:fs';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations, type IDatabase } from '../db.js';
import { dialectFor } from '../db/dialect.js';
import * as registry from '../db/migrations-registry.js';
import { migrations } from '../schema.js';
import { hasRetryAuditSchema, retryAuditMigrations, retryAuditMysqlDdl } from '../schema-retry-audit.js';
import { auditedRetryNodeMigrations } from '../schema-audited-retry-node.js';
import { retryAuditProducerMigrations } from '../schema-retry-audit-producers.js';
import { retryAuditMysqlFixture } from './retry-audit-mysql-fixture.js';

const migration = retryAuditMigrations[0];
afterEach(() => vi.restoreAllMocks());

async function withSqlite(use: (raw: Database.Database, db: SqliteDatabase) => Promise<void>) {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  vi.spyOn(console, 'log').mockImplementation(() => {});
  try { await use(raw, db); }
  finally { await db.close(); }
}

it('registers v162 once, after v161, and rejects conflicting registrations', () => {
  const collected = registry.collectMigrations();
  expect(collected.filter(m => m.version === 162)).toEqual([migration]);
  expect(collected.indexOf(migration)).toBeGreaterThan(collected.findIndex(m => m.version === 161));
  expect(migration).toMatchObject({ sqliteOnly: true });
  expect(migration.selfHealing).toBeUndefined();
  const mutable = migrations as Array<(typeof migrations)[number]>;
  mutable.push({ version: 162, description: 'collision', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting retry audit migration version 162'); }
  finally { mutable.pop(); }
});

it('upgrades real historical rows without a backfill; only complete keys collide', async () => {
  await withSqlite(async (raw, db) => {
    const current = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version <= 161));
    try { await runMigrations(db, 'sqlite'); } finally { current.mockRestore(); }
    const ordinary = 'INSERT INTO run_logs (flow_id,level,message,timestamp,seq) VALUES (\'f\',\'info\',\'ordinary\',1,1)';
    raw.exec(ordinary.replace('timestamp', '"INTEGER"')); // Historical SQLite renderer rewrote the identifier.
    raw.exec("INSERT INTO flow_retry_requests (flow_id,request_id) VALUES ('f','r1'),('f','r2')");
    const exec = vi.spyOn(db, 'exec');
    expect(await hasRetryAuditSchema(db)).toBe(false);
    expect(exec).not.toHaveBeenCalled();
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(await hasRetryAuditSchema(db)).toBe(true);
    expect(raw.prepare('SELECT COUNT(*) AS n FROM schema_version WHERE version=162').get()).toEqual({ n: 1 });
    raw.exec(ordinary); // Legacy binary still uses the original insert shape.
    const old = { message: 'ordinary', timestamp: 1, retry_id: null, event_id: null, retry_epoch: null, event_type: null, retry_seq: null, event_details_json: null };
    expect(raw.prepare('SELECT message,timestamp,retry_id,event_id,retry_epoch,event_type,retry_seq,event_details_json FROM run_logs ORDER BY id').all())
      .toEqual([old, old]);
    expect(raw.prepare('SELECT retry_state, audit_next_seq, admitted_retry_epoch, claim_token FROM flow_retry_requests ORDER BY id').all())
      .toEqual(Array.from({ length: 2 }, () => ({ retry_state: null, audit_next_seq: null, admitted_retry_epoch: null, claim_token: null })));
    raw.exec("UPDATE flow_retry_requests SET admitted_retry_epoch=1 WHERE request_id='r1'");
    expect(() => raw.exec("UPDATE flow_retry_requests SET admitted_retry_epoch=1 WHERE request_id='r2'")).toThrow(/UNIQUE/);
    const audit = raw.prepare("INSERT INTO run_logs (flow_id,level,message,timestamp,seq,retry_id,event_id) VALUES (?,'info','audit',1,0,?,?)");
    audit.run('f', 'retry1', 'same-event');
    expect(() => audit.run('f', 'retry1', 'same-event')).toThrow(/UNIQUE/);
    expect(() => audit.run('f', 'retry2', 'same-event')).not.toThrow();
    expect(() => audit.run('another-flow', 'retry1', 'same-event')).not.toThrow();
    audit.run('f', '', '');
    expect(() => audit.run('f', '', '')).toThrow(/UNIQUE/);
  });
});

it('resumes partial SQLite DDL after failure without advancing the ledger prematurely', async () => {
  await withSqlite(async (raw, db) => {
    const registrations = vi.spyOn(registry, 'collectMigrations').mockReturnValue(registry.collectMigrations().filter(m => m.version <= 161));
    try { await runMigrations(db, 'sqlite'); } finally { registrations.mockRestore(); }
    const original = db.exec.bind(db);
    const failure = new Error('storage offline');
    const spy = vi.spyOn(db, 'exec').mockImplementation((sql, params) => sql.includes('ADD COLUMN event_id')
      ? Promise.reject(failure) : original(sql, params));
    await expect(runMigrations(db, 'sqlite')).rejects.toBe(failure);
    expect(await hasRetryAuditSchema(db)).toBe(false);
    expect(raw.prepare('SELECT MAX(version) AS latest FROM schema_version').get()).toEqual({ latest: 161 });
    spy.mockRestore();
    await runMigrations(db, 'sqlite');
    expect(await hasRetryAuditSchema(db)).toBe(true);
    expect(raw.prepare('SELECT MAX(version) AS latest FROM schema_version').get()).toEqual({ latest: Math.max(...registry.collectMigrations().map(item => item.version)) });
  });
});

function mockMysql(dbType: 'mysql' | 'zdas', history = [161]) {
  const fixture = retryAuditMysqlFixture();
  const ledger = new Set(history);
  const execVersion = 'INSERT INTO schema_version (version, description) VALUES (?, ?)';
  const query = vi.fn<IDatabase['query']>(async <T>(sql: string, params?: unknown[]) => {
    if (sql === 'SELECT MAX(version) as v FROM schema_version') return [{ v: Math.max(...ledger) }] as T[];
    const rows = fixture.read<T>(sql, params);
    if (!rows) throw new Error(`Unexpected query: ${sql}`);
    return rows;
  });
  const exec = vi.fn<IDatabase['exec']>(async (sql, params) => {
    if (sql === execVersion) {
      const version = Number(params?.[0]);
      if (version >= 162 && version <= 164) throw new Error(`v${version} ledger access denied`);
      if (ledger.has(version)) return { affectedRows: 0 };
      ledger.add(version);
      return { affectedRows: 1 };
    }
    if (/^CREATE TABLE IF NOT EXISTS schema_version\b/.test(sql) || sql === future.sql[0]) return { affectedRows: 1 };
    throw new Error(`Unexpected statement: ${sql}`);
  });
  const db: IDatabase = { dbType, dialect: dialectFor(dbType), exec, query, transaction: fn => fn(db), close: async () => {} };
  return { db, exec, query, fixture, ledger };
}

const future = { version: 167, description: 'unrelated future version', sql: ['UPDATE migration_probe SET future = 1'] };
const stubRegistry = () => vi.spyOn(registry, 'collectMigrations').mockReturnValue([migration, ...retryAuditProducerMigrations, ...auditedRetryNodeMigrations, future]);

it.each(['mysql', 'zdas'] as const)('%s skips v162–v164 startup work, runs v167, and probes independently of MAX(version)', async dbType => {
  stubRegistry();
  const { db, fixture, exec, query, ledger } = mockMysql(dbType);
  const render = vi.spyOn(db.dialect, 'renderDdl');
  await runMigrations(db, dbType);
  expect(render.mock.calls.map(([ddl]) => ddl)).toEqual([
    expect.stringMatching(/^CREATE TABLE IF NOT EXISTS schema_version/), future.sql[0],
  ]);
  expect([...ledger]).toEqual([161, 167]);
  expect(exec).toHaveBeenCalledWith(future.sql[0]);
  expect(query.mock.calls.map(([sql]) => sql)).toEqual(['SELECT MAX(version) as v FROM schema_version']);
  for (const ddl of retryAuditMysqlDdl.slice(0, 3)) fixture.execute(ddl);
  expect(await hasRetryAuditSchema(db)).toBe(false);
  for (const ddl of retryAuditMysqlDdl.slice(3)) fixture.execute(ddl);
  query.mockClear();
  exec.mockClear();
  await runMigrations(db, dbType);
  expect(query.mock.calls.map(([sql]) => sql)).toEqual(['SELECT MAX(version) as v FROM schema_version']);
  expect(exec.mock.calls.map(([sql]) => sql)).toEqual([expect.stringMatching(/^CREATE TABLE IF NOT EXISTS schema_version/)]);
  expect([...ledger]).toEqual([161, 167]);
  exec.mockClear();
  expect(await hasRetryAuditSchema(db)).toBe(true);
  await expect(migration.migrate!(db)).rejects.toThrow('only SQLite can automatically migrate v162');
  expect(exec).not.toHaveBeenCalled();
});

it.each(['prefix', 'non-unique', 'ascii', 'default', 'engine'] as const)('rejects an incompatible externally provisioned %s', async defect => {
  stubRegistry();
  const { db, fixture, exec, ledger } = mockMysql('zdas');
  retryAuditMysqlDdl.forEach(ddl => fixture.execute(ddl));
  const eventId = fixture.columns.find(c => c.name === 'event_id')!;
  const index = fixture.indexes.find(i => i.column_name === 'event_id')!;
  if (defect === 'prefix') index.sub_part = 20;
  if (defect === 'non-unique') index.non_unique = 1;
  if (defect === 'ascii') eventId.collation = 'utf8mb4_bin';
  if (defect === 'default') eventId.column_default = '';
  if (defect === 'engine') fixture.tables[1].engine = 'MyISAM';
  await expect(hasRetryAuditSchema(db)).rejects.toThrow('Incompatible retry audit schema');
  await expect(runMigrations(db, 'zdas')).resolves.toBeUndefined();
  expect([...ledger]).toEqual([161, 167]);
  expect(exec.mock.calls.some(([sql]) => /ALTER|CREATE (?:UNIQUE )?INDEX/.test(sql))).toBe(false);
});

it.each(['missing', 'prefix', 'composite', 'non-unique', 'renamed'] as const)(
  'requires a full single-column unique request ID on MySQL/ZDAS: %s', async kind => {
    stubRegistry();
    const { db, fixture, exec, ledger } = mockMysql('zdas');
    const requestKey = fixture.indexes[0];
    if (kind === 'missing') fixture.indexes.shift();
    if (kind === 'prefix') requestKey.sub_part = 20;
    if (kind === 'composite') fixture.indexes.push({ ...requestKey, column_name: 'flow_id', seq: 2 });
    if (kind === 'non-unique') requestKey.non_unique = 1;
    if (kind === 'renamed') requestKey.name = 'legacy_unique_request';
    retryAuditMysqlDdl.forEach(ddl => fixture.execute(ddl));
    expect(await hasRetryAuditSchema(db)).toBe(kind === 'renamed');
    expect(exec).not.toHaveBeenCalled();
    await runMigrations(db, 'zdas');
    expect(ledger.has(162)).toBe(false);
  },
);

it('rejects audited readiness if a real SQLite database loses the legacy request ID unique key', async () => {
  await withSqlite(async (raw, db) => {
    await runMigrations(db, 'sqlite');
    expect(await hasRetryAuditSchema(db)).toBe(true);
    raw.exec('DROP INDEX uk_flow_retry_requests_request_id');
    const exec = vi.spyOn(db, 'exec');
    expect(await hasRetryAuditSchema(db)).toBe(false);
    expect(exec).not.toHaveBeenCalled();
  });
});

it('does not turn a metadata outage into readiness, but still runs independent ordinary migrations', async () => {
  stubRegistry();
  const { db, exec, ledger } = mockMysql('mysql');
  const failure = new Error('metadata read failed');
  const query = db.query;
  db.query = async <T>(sql: string, params?: unknown[]) => {
    if (sql.includes('information_schema.COLUMNS')) throw failure;
    return query<T>(sql, params);
  };
  await expect(hasRetryAuditSchema(db)).rejects.toBe(failure);
  expect(exec).not.toHaveBeenCalled();
  await expect(runMigrations(db, 'mysql')).resolves.toBeUndefined();
  expect([...ledger]).toEqual([161, 167]);
});

it('does not trust an existing v162 ledger row for audited readiness when the physical schema is missing', async () => {
  stubRegistry();
  const { db, exec, query, ledger } = mockMysql('mysql', [161, 162, 167]);
  await runMigrations(db, 'mysql');
  expect(query.mock.calls.map(([sql]) => sql)).toEqual(['SELECT MAX(version) as v FROM schema_version']);
  expect(exec.mock.calls.map(([sql]) => sql)).toEqual([expect.stringMatching(/^CREATE TABLE IF NOT EXISTS schema_version/)]);
  expect(await hasRetryAuditSchema(db)).toBe(false);
  expect([...ledger]).toEqual([161, 162, 167]);
});

it('exposes the repository ZDAS key-budget conflict without changing the scoped key', () => {
  const runLogs = migrations.find(m => m.version === 73)!.sql[0];
  const requestIndex = migrations.find(m => m.version === 95)!.sql.find(ddl => ddl.includes('uk_flow_retry_requests_request_id'))!;
  const zdas = dialectFor('zdas');
  expect(runLogs).toContain('flow_id VARCHAR(255) NOT NULL');
  expect(zdas.renderDdl(runLogs)).toContain('flow_id VARCHAR(190) NOT NULL');
  expect(190 * 4 + 36 + 64).toBe(860);
  expect(860).toBeGreaterThan(zdas.maxIndexKeyLength);
  expect(zdas.renderDdl(requestIndex)).toContain('standalone CREATE INDEX skipped');
});

it('keeps the operator DDL equal to the v162 MySQL/OceanBase reference definitions', () => {
  const script = readFileSync(new URL('../../../../scripts/sql/retry-audit-v162.mysql.sql', import.meta.url), 'utf8');
  const sql = script.split('\n').filter(line => !line.startsWith('--')).join('\n');
  const operatorDdl = sql.split(';').map(s => s.trim()).filter(s => s.startsWith('ALTER TABLE')).flatMap(statement => {
    const [, table, clauses] = /^ALTER TABLE (\w+)\s+([\s\S]+)$/.exec(statement)!;
    return clauses.split(/,\s*\n\s*ADD COLUMN /).map((clause, i) => `ALTER TABLE ${table} ${i ? 'ADD COLUMN ' : ''}${clause}`);
  });
  expect(new Set(operatorDdl)).toEqual(new Set(retryAuditMysqlDdl));
  expect(operatorDdl).toHaveLength(15);
  expect(operatorDdl.filter(ddl => ddl.includes('ADD UNIQUE KEY'))).toHaveLength(2);
  expect(operatorDdl.filter(ddl => ddl.includes('ALTER TABLE run_logs ADD UNIQUE'))).toHaveLength(1);
  expect(sql).not.toMatch(/INSERT INTO|UPDATE\s+(run_logs|flow_retry_requests)|DROP\s|ALTER TABLE flow_runs/i);
});
