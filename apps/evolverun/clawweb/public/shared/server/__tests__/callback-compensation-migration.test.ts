import Database from 'better-sqlite3';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '../db.js';
import * as registry from '../db/migrations-registry.js';
import { migrations } from '../schema.js';
import { approvalConsumptionColumnDdl, approvalConsumptionMigrations } from '../schema-approval-consumption.js';
import { approvalInputSnapshotMigrations } from '../schema-approval-input-snapshot.js';
import { retryAuditMigrations } from '../schema-retry-audit.js';
import { retryAuditProducerMigrations } from '../schema-retry-audit-producers.js';
import { auditedRetryNodeMigrations } from '../schema-audited-retry-node.js';

const opened: SqliteDatabase[] = [];
const ledgerInsert = 'INSERT INTO schema_version (version, description) VALUES (?, ?)';
const callbackTablePattern = 'workflow_callback_compensation_*';
// Historical SQLite fixtures only: never registered or used to provision runtime schema.
const legacyTables = [
  {
    name: 'workflow_callback_compensation_previews',
    sql: `CREATE TABLE workflow_callback_compensation_previews (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      preview_id VARCHAR(64) NOT NULL UNIQUE,
      scope_key VARCHAR(64) NOT NULL,
      expires_ms INTEGER NOT NULL,
      dto_json LONGTEXT NOT NULL,
      frozen_cipher LONGTEXT,
      gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
      gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
    );
    INSERT INTO workflow_callback_compensation_previews VALUES
      (11, 'old-preview', 'old-scope', 1800000000123, '{"keep":"preview"}', 'old-preview-metadata', 100, 101);`,
  },
  {
    name: 'workflow_callback_compensation_batches',
    sql: `CREATE TABLE workflow_callback_compensation_batches (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      batch_id VARCHAR(64) NOT NULL UNIQUE,
      environment_key VARCHAR(64) NOT NULL,
      scope_key VARCHAR(64) NOT NULL,
      request_key VARCHAR(64) NOT NULL UNIQUE,
      request_hash VARCHAR(64) NOT NULL,
      metadata_json LONGTEXT NOT NULL,
      stopped INTEGER NOT NULL DEFAULT 0,
      gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
      gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
    );
    INSERT INTO workflow_callback_compensation_batches VALUES
      (12, 'old-batch', 'old-env', 'old-scope', 'old-request', 'old-hash', '{"keep":"batch"}', 1, 102, 103);`,
  },
  {
    name: 'workflow_callback_compensation_items',
    sql: `CREATE TABLE workflow_callback_compensation_items (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      item_id VARCHAR(64) NOT NULL UNIQUE,
      batch_id VARCHAR(64) NOT NULL,
      environment_key VARCHAR(64) NOT NULL,
      delivery_key VARCHAR(64) NOT NULL UNIQUE,
      flow_id TEXT NOT NULL,
      state VARCHAR(16) NOT NULL,
      frozen_cipher LONGTEXT NOT NULL,
      reason VARCHAR(128),
      http_status INTEGER,
      sending_until_ms INTEGER,
      audit_pending INTEGER NOT NULL DEFAULT 0,
      audit_id INTEGER,
      gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
      gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
    );
    CREATE INDEX idx_cb_comp_batch ON workflow_callback_compensation_items (batch_id);
    CREATE INDEX idx_cb_comp_work ON workflow_callback_compensation_items (environment_key, state);
    INSERT INTO workflow_callback_compensation_items VALUES
      (13, 'old-item', 'old-batch', 'old-env', 'old-delivery', 'old-flow', 'sending',
       'old-item-metadata', 'old-reason', 202, 1800000000456, 1, 42, 104, 105);`,
  },
];

function emptyDatabase() {
  const db = new SqliteDatabase(new Database(':memory:'));
  opened.push(db);
  return db;
}

async function databaseThrough(version: 158 | 159) {
  const db = emptyDatabase();
  const snapshot = vi.spyOn(registry, 'collectMigrations')
    .mockReturnValue(registry.collectMigrations().filter(m => m.version <= version));
  try { await runMigrations(db, 'sqlite'); }
  finally { snapshot.mockRestore(); }
  expect(await db.query('SELECT MAX(version) AS version FROM schema_version')).toEqual([{ version }]);
  return db;
}

beforeEach(() => { vi.spyOn(console, 'log').mockImplementation(() => {}); });
afterEach(async () => {
  vi.restoreAllMocks();
  for (const db of opened.splice(0)) await db.close();
});

describe('callback compensation requires no managed schema', () => {
  it('keeps compensation unregistered alongside approval consumption and input snapshots', () => {
    const collected = registry.collectMigrations();
    expect(collected.filter(m => m.version >= 158 && m.version <= 164)).toEqual([
      expect.objectContaining({ version: 158 }),
      approvalConsumptionMigrations[0],
      approvalInputSnapshotMigrations[0],
      retryAuditMigrations[0],
      retryAuditProducerMigrations[0],
      auditedRetryNodeMigrations[0],
    ]);
    expect(registry.allMigrations).toEqual(collected);
    expect(collected.flatMap(m => m.sql).join('\n')).not.toContain('workflow_callback_compensation_');
  });

  it('still rejects a future collision with approval version 159', () => {
    const registrations = migrations as Array<(typeof migrations)[number]>;
    registrations.push({ version: 159, description: 'Conflicting registration probe', sql: [] });
    try { expect(() => registry.collectMigrations()).toThrow('Conflicting approval consumption migration version 159'); }
    finally { registrations.pop(); }
  });

  it.each([0, 158, 159] as const)('runs the normal registry from v%i without creating compensation tables while recording approval inputs v161', async current => {
    const db = current === 0 ? emptyDatabase() : await databaseThrough(current);
    const exec = vi.spyOn(db, 'exec');

    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');

    expect(await db.query('SELECT name FROM sqlite_master WHERE name GLOB ?', [callbackTablePattern])).toEqual([]);
    expect(await db.query('SELECT version, description FROM schema_version WHERE version BETWEEN 159 AND 161')).toEqual([
      { version: 159, description: approvalConsumptionMigrations[0].description },
      { version: 161, description: approvalInputSnapshotMigrations[0].description },
    ]);
    expect(exec.mock.calls.some(([sql]) => sql.includes('workflow_callback_compensation_'))).toBe(false);
    expect(exec.mock.calls.filter(([sql, params]) => sql === ledgerInsert && Number(params?.[0]) >= 159 && Number(params?.[0]) <= 161)
      .map(([, params]) => params)).toEqual([...(current < 159 ? [[159, approvalConsumptionMigrations[0].description]] : []),
        [161, approvalInputSnapshotMigrations[0].description]]);
    expect(exec.mock.calls.filter(([sql]) => sql === db.dialect.renderDdl(approvalConsumptionColumnDdl)))
      .toHaveLength(current < 159 ? 1 : 0);
  });

  it('preserves deployed v159 decisions, consumption columns/index and historical ledger across input migration', async () => {
    const db = await databaseThrough(159);
    await db.exec(`INSERT INTO approval_cards
      (flow_id, node_id, workflow_id, approver_ids, created_at, status, processed_at)
      VALUES ('preserved-run', 'approval-node', 'workflow-a', '[]', 100, 'approved', 123)`);
    const rows = await db.query('SELECT * FROM approval_cards ORDER BY id');
    const ledger = await db.query('SELECT * FROM schema_version ORDER BY id');
    const consumption = await db.query("SELECT * FROM sqlite_master WHERE name='idx_approval_cards_polling'");
    const processed = (await db.query<{ name: string }>('PRAGMA table_info(approval_cards)')).find(column => column.name === 'processed_at');

    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');

    expect(await db.query('SELECT * FROM approval_cards ORDER BY id')).toEqual(rows.map(row => ({ ...row,
      params_json: null, input_json: null, input_snapshot_at: null, notification_ids: null, notification_names: null, comment: null })));
    expect(await db.query('SELECT * FROM schema_version WHERE version < 161 ORDER BY id')).toEqual(ledger);
    expect(await db.query("SELECT * FROM sqlite_master WHERE name='idx_approval_cards_polling'")).toEqual(consumption);
    expect((await db.query<{ name: string }>('PRAGMA table_info(approval_cards)')).find(column => column.name === 'processed_at')).toEqual(processed);
  });

  it.each([
    { label: 'installed v160', tables: legacyTables, recorded: true },
    { label: 'externally provisioned tables without v160', tables: legacyTables, recorded: false },
    { label: 'partially provisioned tables without v160', tables: legacyTables.slice(0, 1), recorded: false },
    { label: 'recorded v160 with absent tables', tables: [], recorded: true },
  ])('applies snapshot v161 without mutating callback history in $label', async ({ tables, recorded }) => {
    const db = await databaseThrough(159);
    for (const { sql } of tables) await db.exec(sql);
    if (recorded) await db.exec(ledgerInsert, [160, 'Add workflow terminal callback compensation metadata and leases']);
    const rows = await Promise.all(tables.map(({ name }) => db.query(`SELECT * FROM ${name} ORDER BY id`)));
    await db.exec(`INSERT INTO approval_cards
      (flow_id, node_id, workflow_id, approver_ids, created_at, status, processed_at)
      VALUES ('legacy-callback-run', 'approval-node', 'workflow-a', '123', 99, 'approved', 123)`);
    const approvals = await db.query('SELECT * FROM approval_cards ORDER BY id');
    const ledger = await db.query('SELECT * FROM schema_version ORDER BY id');
    const schema = await db.query('SELECT * FROM sqlite_master WHERE tbl_name GLOB ? ORDER BY name', [callbackTablePattern]);
    const sequences = await db.query("SELECT * FROM sqlite_sequence WHERE name NOT IN ('schema_version', 'guardian_mechanism_registry') ORDER BY name");
    const exec = vi.spyOn(db, 'exec');

    await runMigrations(db, 'sqlite');
    await runMigrations(db, 'sqlite');

    expect(exec.mock.calls.some(([sql]) => sql.includes('workflow_callback_compensation_'))).toBe(false);
    expect(exec.mock.calls.filter(([sql, params]) => sql === ledgerInsert && Number(params?.[0]) <= 161).map(([, params]) => params)).toEqual([[161, approvalInputSnapshotMigrations[0].description]]);
    expect(await Promise.all(tables.map(({ name }) => db.query(`SELECT * FROM ${name} ORDER BY id`)))).toEqual(rows);
    expect(await db.query('SELECT * FROM schema_version WHERE version < 161 ORDER BY id')).toEqual(ledger);
    expect(await db.query('SELECT version, description FROM schema_version WHERE version = 160')).toEqual(recorded ? [{ version: 160,
      description: 'Add workflow terminal callback compensation metadata and leases' }] : []);
    expect(await db.query('SELECT version, description FROM schema_version WHERE version = 161')).toEqual([{ version: 161,
      description: approvalInputSnapshotMigrations[0].description }]);
    expect(await db.query('SELECT * FROM approval_cards ORDER BY id')).toEqual(approvals.map(row => ({ ...row,
      params_json: null, input_json: null, input_snapshot_at: null, notification_ids: null, notification_names: null, comment: null })));
    const columns = await db.query<{ name: string; type: string; notnull: number }>('PRAGMA table_info(approval_cards)');
    for (const name of ['params_json', 'input_json', 'input_snapshot_at', 'notification_ids', 'notification_names', 'comment']) {
      expect(columns.find(column => column.name === name)).toMatchObject({ name, type: name === 'input_snapshot_at' ? 'INTEGER' : 'TEXT', notnull: 0 });
    }
    expect(await db.query('SELECT * FROM sqlite_master WHERE tbl_name GLOB ? ORDER BY name', [callbackTablePattern])).toEqual(schema);
    expect(await db.query("SELECT * FROM sqlite_sequence WHERE name NOT IN ('schema_version', 'guardian_mechanism_registry') ORDER BY name")).toEqual(sequences);
  });
});
