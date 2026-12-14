import { allMigrations } from '../db/migrations-registry.js';
import { workflowSnapshotMigrations } from '../schema-workflow-snapshot.js';
// @vitest-environment node
import Database from 'better-sqlite3';
import { describe, expect, it, vi } from 'vitest';
import { runMigrations } from '../db.js';
import { SqliteDatabase } from '../db/sqlite-database.js';
import { dialectFor } from '../db/dialect.js';
import { legacyBotWorkflowPermissionStatements } from './legacy-bot-workflow-permissions-fixture.js';

// Historical v170 stays retired; existing tables and ledger entries are untouched.
describe('retired Web v170 notification schema', () => {
  it('runs ordinary SQLite migrations without creating notification tables or recording v170', async () => {
    const db = new SqliteDatabase(new Database(':memory:'));
    const exec = vi.spyOn(db, 'exec');
    try {
      await runMigrations(db, 'sqlite');

      expect(await db.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('workflow_notifications', 'notification_deliveries')")).toEqual([]);
      expect(await db.query('SELECT version FROM schema_version WHERE version = 170')).toEqual([]);
      expect(exec.mock.calls.map(([sql]) => sql).join('\n')).not.toMatch(/\b(?:workflow_notifications|notification_deliveries)\b/i);
      expect(await db.query("SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('flow_runs', 'node_executions') ORDER BY name"))
        .toEqual([{ name: 'flow_runs' }, { name: 'node_executions' }]);
      expect(await db.query('SELECT version FROM schema_version WHERE version = 169')).toEqual([{ version: 169 }]);
    } finally { await db.close(); }
  });

  it.each([169, 170, 200])('preserves existing SQLite tables, data and ledger at version %i', async current => {
    const db = new SqliteDatabase(new Database(':memory:'));
    try {
      for (const ddl of legacyBotWorkflowPermissionStatements()) await db.exec(ddl);
      await db.exec('CREATE TABLE schema_version (version INTEGER NOT NULL, description TEXT)');
      await db.exec('INSERT INTO schema_version (version, description) VALUES (?, ?)', [current, 'Existing deployment']);
      await db.exec('CREATE TABLE workflow_notifications (notification_id TEXT PRIMARY KEY, snapshot_json TEXT)');
      await db.exec('CREATE TABLE notification_deliveries (notification_id TEXT PRIMARY KEY, receipt_json TEXT)');
      await db.exec('INSERT INTO workflow_notifications VALUES (?, ?)', ['existing', '{"snapshot":"keep"}']);
      await db.exec('INSERT INTO notification_deliveries VALUES (?, ?)', ['existing', '{"receipt":"keep"}']);
      const schema = await db.query("SELECT type, name, sql FROM sqlite_master WHERE tbl_name IN ('workflow_notifications', 'notification_deliveries') ORDER BY type, name");
      const ledger = await db.query('SELECT * FROM schema_version');
      const exec = vi.spyOn(db, 'exec');

      await runMigrations(db, 'sqlite');

      expect(exec.mock.calls.map(([sql]) => sql).join('\n')).not.toMatch(/\b(?:workflow_notifications|notification_deliveries)\b/i);
      expect(await db.query("SELECT type, name, sql FROM sqlite_master WHERE tbl_name IN ('workflow_notifications', 'notification_deliveries') ORDER BY type, name")).toEqual(schema);
      expect(await db.query('SELECT * FROM workflow_notifications')).toEqual([{ notification_id: 'existing', snapshot_json: '{"snapshot":"keep"}' }]);
      expect(await db.query('SELECT * FROM notification_deliveries')).toEqual([{ notification_id: 'existing', receipt_json: '{"receipt":"keep"}' }]);
      // Later migrations may append to the ledger, but must not rewrite history or reapply v170.
      expect(await db.query('SELECT * FROM schema_version WHERE version <= ? OR version = 170', [current])).toEqual(ledger);
    } finally { await db.close(); }
  });
});

// Retired tables must not carry table-name-specific rendering rules either.
describe.each(['mysql', 'zdas'] as const)('generic DDL on %s', dbType => {
  it.each(['workflow_notifications', 'notification_deliveries'])('uses ordinary DDL rules for retired %s', table => {
    const dialect = dialectFor(dbType);
    const ddl = (name: string) => `CREATE TABLE IF NOT EXISTS ${name} (
      id VARCHAR(64) NOT NULL,
      flow_id VARCHAR(255) NOT NULL,
      PRIMARY KEY (id),
      INDEX idx_workflow_notifications_flow (flow_id)
    )`;
    const ordinary = dialect.renderDdl(ddl('ordinary_table'));

    expect(dialect.renderDdl(ddl(table))).toBe(ordinary.replace('ordinary_table', table));
    expect(dialect.columnTypes?.get(`${table}.flow_id`)).toEqual({ type: 'VARCHAR', length: 190 });
  });
});

describe('notification migration retirement preserves the shared registry', () => {
  it('reserves v170 without removing snapshot migrations v147/v148', () => {
    expect(allMigrations.some(migration => migration.version === 170)).toBe(false);
    for (const version of [147, 148]) {
      expect(allMigrations.filter(migration => migration.version === version))
        .toEqual(workflowSnapshotMigrations.filter(migration => migration.version === version));
    }
  });
});
