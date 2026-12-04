import { readFileSync } from 'node:fs';
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '../db.js';
import { mysqlDialect } from '../db/dialect.js';
import * as registry from '../db/migrations-registry.js';
import { migrations } from '../schema.js';
import {
  hasRecoveryBatchActiveKey, recoveryBatchTable, runRecoveryBatchDdl, runRecoveryBatchMigrations, runRecoveryLaunchOriginDdl,
} from '../schema-run-recovery-batch.js';

const [migration, launchOriginMigration] = runRecoveryBatchMigrations;
afterEach(() => vi.restoreAllMocks());

it('registers v165 and v166 after the audited retry migrations without reusing retired v160', () => {
  const collected = registry.collectMigrations();
  expect(collected.some(item => item.version === 160)).toBe(false);
  expect(collected.filter(item => item.version >= 162 && item.version <= 166).map(item => item.version))
    .toEqual([162, 163, 164, 165, 166]);
  expect(collected.filter(item => item.version === 165)).toEqual([migration]);
  expect(collected.filter(item => item.version === 166)).toEqual([launchOriginMigration]);
});

it.each([165, 166])('rejects a run recovery migration collision at v%i', version => {
  const existing = migrations as (typeof migrations)[number][];
  existing.push({ version, description: 'collision probe', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow(`Conflicting run recovery batch migration version ${version}`); }
  finally { existing.pop(); }
});

it.each([0, 161, 164])('provisions SQLite additively and replays safely (starting at v%i)', async previousVersion => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    let priorLedger: unknown[] = [];
    if (previousVersion > 0) {
      const historical = registry.collectMigrations().filter(item => item.version <= previousVersion);
      const cap = vi.spyOn(registry, 'collectMigrations').mockReturnValue(historical);
      await runMigrations(db, 'sqlite');
      cap.mockRestore();
      priorLedger = await db.query('SELECT * FROM schema_version ORDER BY id');
      expect(priorLedger.at(-1)).toMatchObject({ version: previousVersion });
      expect(await hasRecoveryBatchActiveKey(db)).toBe(false);
    }
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(await hasRecoveryBatchActiveKey(db)).toBe(true);
    expect(await db.query(`SELECT * FROM ${recoveryBatchTable}`)).toEqual([]);
    expect(await db.query('SELECT description FROM schema_version WHERE version = 165')).toEqual([{ description: migration.description }]);
    if (previousVersion > 0) expect(await db.query('SELECT * FROM schema_version WHERE version <= ? ORDER BY id', [previousVersion])).toEqual(priorLedger);
    expect(await db.query(`SELECT name FROM pragma_index_info('idx_run_recovery_batch_preview_expiry') ORDER BY seqno`))
      .toEqual([{ name: 'kind' }, { name: 'expires_at_ms' }, { name: 'batch_id' }]);
  } finally { await db.close(); }
});

it('ships exactly the MySQL migration DDL, without touching other tables or the version ledger', () => {
  const script = readFileSync(new URL('../../scripts/sql/migrate_v165_run_recovery_batch_mysql.sql', import.meta.url), 'utf8');
  const sql = script.split('\n').filter(line => !line.startsWith('--')).join('\n').trim();
  expect(sql).toBe(`${runRecoveryBatchDdl({ dbType: 'mysql', dialect: mysqlDialect })};`);
  expect(sql).not.toMatch(/\b(?:ALTER|DROP|UPDATE|INSERT|DELETE|schema_version)\b/i);
});

it('adds v166 without deriving a historical origin from mutable columns', async () => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    const through165 = registry.collectMigrations().filter(item => item.version <= 165);
    const cap = vi.spyOn(registry, 'collectMigrations').mockReturnValue(through165);
    await runMigrations(db, 'sqlite');
    cap.mockRestore();
    await db.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id, origin_session_id, origin_session_key)
      VALUES ('legacy', 'workflow', 'failed', 10, 'bot:owner', 'session', 'session')`);
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(await db.query('SELECT launch_origin_json FROM flow_runs WHERE flow_id = ?', ['legacy'])).toEqual([{ launch_origin_json: null }]);
    expect(await db.query('SELECT version, description FROM schema_version WHERE version = 166'))
      .toEqual([{ version: launchOriginMigration.version, description: launchOriginMigration.description }]);
    const script = readFileSync(new URL('../../scripts/sql/migrate_v166_run_recovery_launch_origin_mysql.sql', import.meta.url), 'utf8');
    expect(script.split('\n').filter(line => !line.startsWith('--')).join('\n').trim()).toBe(`${runRecoveryLaunchOriginDdl};`);
  } finally { await db.close(); }
});

it.each([false, true])('omits batch storage without recording v165 or removing an existing table (pre-existing=%s)', async existing => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    if (existing) await db.exec(runRecoveryBatchDdl(db));
    await runMigrations(db, 'sqlite', undefined, { runRecoveryBatchStorage: 'omit', runRecoveryLaunchOrigin: 'omit' });
    expect(await db.query('SELECT version FROM schema_version WHERE version IN (165, 166)')).toEqual([]);
    expect(await hasRecoveryBatchActiveKey(db)).toBe(existing);
    expect(await db.query(`SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?`, [recoveryBatchTable]))
      .toEqual(existing ? [{ name: recoveryBatchTable }] : []);
    expect(await db.query("SELECT name FROM pragma_table_info('flow_runs') WHERE name = 'launch_origin_json'")).toEqual([]);
  } finally { await db.close(); }
});
