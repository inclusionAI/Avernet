import Database from 'better-sqlite3';
import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase, type IDatabase } from '../db.js';
import { dialectFor } from '../db/dialect.js';
import { migrations } from '../schema.js';
import * as registry from '../db/migrations-registry.js';
import { approvalInputSnapshotDdl, approvalInputSnapshotMigrations } from '../schema-approval-input-snapshot.js';

const migration = approvalInputSnapshotMigrations[0];
afterEach(() => vi.restoreAllMocks());

it('registers v161 exactly once beyond every assembled migration', () => {
  const all = registry.collectMigrations();
  expect(migration.version).toBe(161);
  expect(all.filter(m => m.version === 161)).toEqual([migration]);
  const allOthers = all.filter(m => m !== migration);
  expect(migration.version).toBeGreaterThan(Math.max(...allOthers.map(m => m.version)));
  expect(all.at(-1)).toBe(migration);
});

it('rejects a duplicate v161 without weakening existing registry guards', () => {
  const registrations = migrations as Array<(typeof migrations)[number]>;
  registrations.push({ version: 161, description: 'Conflicting snapshot probe', sql: [] });
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting approval input snapshot migration version 161'); }
  finally { registrations.pop(); }
});

it('upgrades the real v159 registry to v161 without changing consumption schema, decisions or history', async () => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw);
  const historical = registry.collectMigrations().filter(m => m.version <= 159);
  const capped = vi.spyOn(registry, 'collectMigrations').mockReturnValue(historical);
  try {
    await runMigrations(db, 'sqlite'); capped.mockRestore();
    expect(raw.prepare('SELECT MAX(version) AS version FROM schema_version').get()).toEqual({ version: 159 });
    raw.exec("INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,created_at,status,processed_at) VALUES ('consumed','n','wf','123',1,'approved',42)");
    const before = raw.prepare('SELECT * FROM approval_cards').get() as Record<string, unknown>;
    const ledger = raw.prepare('SELECT * FROM schema_version ORDER BY version').all();
    const index = raw.prepare("SELECT sql FROM sqlite_master WHERE name='idx_approval_cards_polling'").get();
    await runMigrations(db, 'sqlite');
    expect(raw.prepare('SELECT * FROM approval_cards').get()).toEqual({ ...before,
      params_json: null, input_json: null, input_snapshot_at: null, notification_ids: null, notification_names: null, comment: null });
    expect(raw.prepare('SELECT * FROM schema_version WHERE version < 161 ORDER BY version').all()).toEqual(ledger);
    expect(raw.prepare("SELECT sql FROM sqlite_master WHERE name='idx_approval_cards_polling'").get()).toEqual(index);
    expect(raw.prepare('SELECT MAX(version) AS version FROM schema_version').get()).toEqual({ version: 161 });
    expect(raw.prepare('SELECT COUNT(*) AS n FROM schema_version WHERE version=161').get()).toEqual({ n: 1 });
    expect(raw.prepare('SELECT * FROM schema_version WHERE version=160').all()).toEqual([]);
    await runMigrations(db, 'sqlite');
    expect(raw.prepare('SELECT COUNT(*) AS n FROM schema_version WHERE version=161').get()).toEqual({ n: 1 });
  } finally { capped.mockRestore(); await db.close(); }
});

it('migrates a real SQLite database, keeps history NULL and permits old writers', async () => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  try {
    // The actual historical approval table, not a test-only recipient schema.
    for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
    raw.exec("INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,created_at) VALUES ('historical','n','wf','123',1)");
    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');
    const columns = raw.pragma('table_info(approval_cards)') as { name: string; type: string; notnull: number; dflt_value: string }[];
    for (const name of ['params_json', 'input_json', 'input_snapshot_at', 'notification_ids', 'notification_names', 'comment']) {
      expect(columns.find(column => column.name === name)).toMatchObject({ name, type: name === 'input_snapshot_at' ? 'INTEGER' : 'TEXT', notnull: 0, dflt_value: 'NULL' });
    }
    const recipients = () => raw.prepare('SELECT params_json,input_json,input_snapshot_at,notification_ids,notification_names FROM approval_cards').all();
    expect(recipients()).toEqual([{ params_json: null, input_json: null, input_snapshot_at: null, notification_ids: null, notification_names: null }]);
    raw.exec("INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,created_at) VALUES ('old-writer','n','wf','456',2)");
    expect(recipients()[1]).toEqual(recipients()[0]);
    expect(raw.prepare('SELECT MAX(version) AS version FROM schema_version').get()).toEqual({ version: 161 });
  } finally { await db.close(); }
});

describe.each(['mysql', 'zdas'] as const)('%s rendered approval input snapshot DDL', dbType => {
  it('uses nullable MEDIUMTEXT inputs, TEXT recipients and BIGINT metadata with comments, no JSON defaults/backfills/indexes', () => {
    const ddl = migration.sql.map(sql => dialectFor(dbType).renderDdl(sql));
    expect(ddl).toEqual(approvalInputSnapshotDdl);
    expect(ddl).toHaveLength(6);
    expect(ddl.filter(sql => / MEDIUMTEXT NULL DEFAULT NULL COMMENT/.test(sql))).toHaveLength(2);
    expect(ddl.find(sql => sql.includes("input_snapshot_at"))).toMatch(/BIGINT NULL DEFAULT NULL COMMENT/);
    expect(ddl.filter(sql => / TEXT NULL DEFAULT NULL COMMENT/.test(sql))).toHaveLength(3);
    expect(ddl.join('\n')).not.toMatch(/CREATE INDEX|UPDATE |INSERT |\bJSON\b|NOT NULL/);
  });
});

it.each(['params_json', 'notification_ids', 'comment'])('does not claim v161 after a database write failure adding %s', async column => {
  const raw = new Database(':memory:'); const db = new SqliteDatabase(raw);
  vi.spyOn(console, 'log').mockImplementation(() => {});
  try {
    // Replay unpublished v161 and fail the selected additive DDL on a real facade.
    await runMigrations(db, 'sqlite');
    raw.exec('DELETE FROM schema_version WHERE version = 161');
    const originalExec = db.exec.bind(db);
    const failure = new Error('permission denied');
    vi.spyOn(db, 'exec').mockImplementation((sql, params) => sql.includes(`ADD COLUMN ${column} `)
      ? Promise.reject(failure) : originalExec(sql, params));
    await expect(runMigrations(db as IDatabase, 'sqlite')).rejects.toBe(failure);
    expect(raw.prepare('SELECT version FROM schema_version WHERE version = 161').get()).toBeUndefined();
  } finally { await db.close(); }
});

it('keeps the operator SQL scripts consistent with the canonical migration', () => {
  const readDdl = (file: string) => readFileSync(new URL(file, import.meta.url), 'utf8')
    .split('\n').filter(line => !line.trimStart().startsWith('--')).join('\n').trim();
  const render = (dbType: 'mysql' | 'sqlite') => migration.sql
    .map(sql => dialectFor(dbType).renderDdl(sql).trim()).join(';\n') + ';';
  expect(readDdl('../../scripts/sql/migrate_v161_approval_inputs_mysql.sql')).toBe(render('mysql'));
  const sqliteDdl = readDdl('../../scripts/sql/migrate_v161_approval_inputs_sqlite.sql');
  expect(sqliteDdl).toBe(render('sqlite'));
  const raw = new Database(':memory:');
  try {
    for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(dialectFor('sqlite').renderDdl(ddl));
    raw.exec(sqliteDdl);
    const names = (raw.pragma('table_info(approval_cards)') as {name:string}[]).map(column => column.name);
    expect(names).toEqual(expect.arrayContaining(['params_json','input_json','input_snapshot_at','notification_ids','notification_names','comment']));
  } finally { raw.close(); }
});
