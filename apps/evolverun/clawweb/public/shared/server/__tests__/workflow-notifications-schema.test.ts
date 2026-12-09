import { allMigrations, collectMigrations } from '../db/migrations-registry.js';
import { workflowSnapshotMigrations } from '../schema-workflow-snapshot.js';
// @vitest-environment node
import Database from 'better-sqlite3';
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { dialectFor } from '../db/dialect.js';
import { workflowNotificationDdl, workflowNotificationMigrations } from '../schema-workflow-notifications.js';

function schemaSql(dbType: 'mysql' | 'sqlite' | 'zdas') { return workflowNotificationDdl.map(sql => dialectFor(dbType).renderDdl(sql)).filter(sql => !sql.startsWith('SELECT 0')); }
const tables = ['workflow_notifications', 'notification_deliveries'];
describe('Web v170 notification schema cross-runtime contract', () => {
  it('preserves reserved versions and registers the additive migration at170', () => {
    expect(workflowNotificationMigrations).toHaveLength(1);
    expect(workflowNotificationMigrations[0]).toMatchObject({ version: 170, description: 'Create durable workflow notifications and per-target delivery claims' });
  });
  it('allocates170 after the existing max169 without replacing snapshot147/148', () => {
    const other = allMigrations.filter(m => !workflowNotificationMigrations.includes(m));
    expect(Math.max(...other.map(m => m.version))).toBe(169);
    for (const version of [147, 148]) {
      expect(allMigrations.filter(m => m.version === version)).toEqual(workflowSnapshotMigrations.filter(m => m.version === version));
    }
    expect(allMigrations.filter(m => m.version === 170)).toEqual(workflowNotificationMigrations);
    expect(collectMigrations().map(m => m.version)).toEqual([...collectMigrations().map(m => m.version)].sort((a, b) => a - b));
  });
  it('fails fast if notification registration ever collides with another ledger entry', () => {
    const migration = workflowNotificationMigrations[0];
    const version = migration.version;
    try {
      migration.version = 147;
      expect(() => collectMigrations()).toThrow('Conflicting workflow notification migration version 147');
    } finally { migration.version = version; }
    expect(collectMigrations().filter(m => m.version === 170)).toHaveLength(1);
  });
  it('SQLite has exact nullable/default/type/PK semantics, milliseconds INTEGER and standard triggers', () => {
    const db = new Database(':memory:');
    try {
      for (const sql of schemaSql('sqlite')) db.exec(sql);
      for (const sql of schemaSql('sqlite')) db.exec(sql); // additive replay
      for (const table of tables) {
        const cols = db.prepare(`PRAGMA table_xinfo(${table})`).all() as any[];
        for (const col of cols) {
          expect(col.hidden).toBe(0);
          expect(col.notnull).toBe(['attempt_id', 'receipt_json'].includes(col.name) ? 0 : 1);
          expect(col.dflt_value).toBe(col.name.startsWith('gmt_') ? 'unixepoch()' : ['attempt_id', 'receipt_json'].includes(col.name) ? 'NULL' : null);
          if (col.name.endsWith('_at') || col.name.startsWith('gmt_')) expect(col.type).toBe('INTEGER');
          if (col.name.endsWith('_json')) expect(col.type).toBe('TEXT');
        }
        const pk = cols.filter(c => c.pk > 0).sort((a, b) => a.pk - b.pk).map(c => c.name);
        expect(pk).toEqual(table === tables[0] ? ['notification_id'] : ['notification_id', 'target_key']);
        expect(db.prepare('SELECT sql FROM sqlite_master WHERE type = ? AND name = ?').get('trigger', `trg_${table}_update`)).toBeTruthy();
      }
      db.prepare('INSERT INTO workflow_notifications (notification_id,flow_id,node_id,workflow_id,snapshot_json,created_at) VALUES (?,?,?,?,?,?)').run('a', 'f', 'n', 'w', '{}', 1_800_000_000_123);
      db.prepare('UPDATE workflow_notifications SET gmt_modified = 0 WHERE notification_id = ?').run('a');
      expect((db.prepare('SELECT created_at,gmt_modified FROM workflow_notifications').get() as any)).toMatchObject({ created_at: 1_800_000_000_123, gmt_modified: expect.any(Number) });
      expect((db.prepare('SELECT gmt_modified FROM workflow_notifications').get() as any).gmt_modified).toBeGreaterThan(0);
    } finally { db.close(); }
  });
  it.each(['mysql', 'zdas'] as const)('%s preserves255-char IDs,64-char hash PKs, nullable/no-default states and transactional engine', kind => {
    const sql = schemaSql(kind).join('\n');
    expect(sql).toContain('snapshot_json MEDIUMTEXT NOT NULL');
    expect(sql).toContain('flow_id VARCHAR(255) NOT NULL');
    expect(sql).toContain('target_name VARCHAR(255) NOT NULL');
    expect(sql).toContain('created_at BIGINT NOT NULL');
    expect(sql).toContain('updated_at BIGINT NOT NULL');
    expect(sql).not.toContain('VARCHAR(190)');
    expect(sql).not.toContain("DEFAULT 'pending'");
    expect(sql).toContain('receipt_json TEXT NULL DEFAULT NULL');
    expect(sql).toContain('INDEX idx_workflow_notifications_flow (flow_id(191))');
    expect(sql.match(/ENGINE=InnoDB/g)).toHaveLength(2);
    expect(sql).toContain('gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP');
    expect(sql).not.toContain('CREATE TRIGGER');
    for (const line of sql.split('\n').filter(line => /^\s*\w+ (?:VARCHAR|MEDIUMTEXT|TEXT|BIGINT|TIMESTAMP)/.test(line))) expect(line).toContain(' COMMENT ');
    expect(dialectFor(kind).renderDdl('CREATE TABLE IF NOT EXISTS old_table (id VARCHAR(255))')).toContain('VARCHAR(190)');
  });
  it.each(['mysql', 'sqlite'] as const)('managed %s artifact is generated from identical v170 dialect SQL', kind => {
    const content = readFileSync(new URL(`../../scripts/sql/migrate_v170_workflow_notifications_${kind}.sql`, import.meta.url), 'utf8');
    expect(content).toContain(schemaSql(kind).join(';\n\n') + ';\n');
    expect(content).not.toMatch(/(?:INSERT INTO schema_version|DROP TABLE)/);
  });
});
