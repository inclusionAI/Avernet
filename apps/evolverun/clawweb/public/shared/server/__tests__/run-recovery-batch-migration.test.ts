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

it('registers the additive migration once without reusing retired callback compensation v160', () => {
  const collected = registry.collectMigrations();
  expect(migration.version).toBe(162);
  expect(collected.filter(item => item.version === 162)).toEqual([migration]);
  expect(collected.some(item => item.version === 160)).toBe(false);
  const existing = migrations as (typeof migrations)[number][];
  existing.push({ version: 162, description: 'collision probe', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting run recovery batch migration version 162'); }
  finally { existing.pop(); }
});

it.each([false, true])('provisions SQLite additively and replays safely (v161 upgrade=%s)', async upgrade => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    let priorLedger: unknown[] = [];
    if (upgrade) {
      const through161 = registry.collectMigrations().filter(item => item.version < 162);
      const cap = vi.spyOn(registry, 'collectMigrations').mockReturnValue(through161);
      await runMigrations(db, 'sqlite');
      cap.mockRestore();
      priorLedger = await db.query('SELECT * FROM schema_version ORDER BY id');
      expect(priorLedger.at(-1)).toMatchObject({ version: 161 });
      expect(await hasRecoveryBatchActiveKey(db)).toBe(false);
    }
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(await hasRecoveryBatchActiveKey(db)).toBe(true);
    expect(await db.query(`SELECT * FROM ${recoveryBatchTable}`)).toEqual([]);
    expect(await db.query('SELECT description FROM schema_version WHERE version = 162')).toEqual([{ description: migration.description }]);
    if (upgrade) expect(await db.query('SELECT * FROM schema_version WHERE version < 162 ORDER BY id')).toEqual(priorLedger);
    expect(await db.query(`SELECT name FROM pragma_index_info('idx_run_recovery_batch_preview_expiry') ORDER BY seqno`))
      .toEqual([{ name: 'kind' }, { name: 'expires_at_ms' }, { name: 'batch_id' }]);
  } finally { await db.close(); }
});

it('ships exactly the MySQL migration DDL, without touching other tables or the version ledger', () => {
  const script = readFileSync(new URL('../../scripts/sql/migrate_v162_run_recovery_batch_mysql.sql', import.meta.url), 'utf8');
  const sql = script.split('\n').filter(line => !line.startsWith('--')).join('\n').trim();
  expect(sql).toBe(`${runRecoveryBatchDdl({ dbType: 'mysql', dialect: mysqlDialect })};`);
  expect(sql).not.toMatch(/\b(?:ALTER|DROP|UPDATE|INSERT|DELETE|schema_version)\b/i);
});

it('adds v163 without deriving a historical origin from mutable columns', async () => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    const through162 = registry.collectMigrations().filter(item => item.version <= 162);
    const cap = vi.spyOn(registry, 'collectMigrations').mockReturnValue(through162);
    await runMigrations(db, 'sqlite');
    cap.mockRestore();
    await db.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, origin_bot_id, origin_session_id, origin_session_key)
      VALUES ('legacy', 'workflow', 'failed', 10, 'bot:owner', 'session', 'session')`);
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    expect(await db.query('SELECT launch_origin_json FROM flow_runs WHERE flow_id = ?', ['legacy'])).toEqual([{ launch_origin_json: null }]);
    expect(await db.query('SELECT version, description FROM schema_version WHERE version = 163'))
      .toEqual([{ version: launchOriginMigration.version, description: launchOriginMigration.description }]);
    const script = readFileSync(new URL('../../scripts/sql/migrate_v163_run_recovery_launch_origin_mysql.sql', import.meta.url), 'utf8');
    expect(script.split('\n').filter(line => !line.startsWith('--')).join('\n').trim()).toBe(`${runRecoveryLaunchOriginDdl};`);
  } finally { await db.close(); }
});
