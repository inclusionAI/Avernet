// @vitest-environment node
import { readFileSync } from 'node:fs';
import Database from 'better-sqlite3';
import { expect, it, vi } from 'vitest';
import { runMigrations } from '../db.js';
import { dialectFor } from '../db/dialect.js';
import * as registry from '../db/migrations-registry.js';
import { SqliteDatabase } from '../db/sqlite-database.js';
import { migrations } from '../schema.js';
import { recoveryScheduleMigrations } from '../schema-session-recovery-schedule.js';
import * as bindingSchema from '../schema-workflow-binding.js';

const bindingMigration = bindingSchema.workflowBindingMigrations.find(migration => migration.version === 171)!;

async function migrateThrough(db: SqliteDatabase, version: number) {
  const historical = registry.collectMigrations().filter(m => m.version <= version);
  const cap = vi.spyOn(registry, 'collectMigrations').mockReturnValue(historical);
  try { await runMigrations(db, 'sqlite'); } finally { cap.mockRestore(); }
}

it('registers each binding migration exactly once alongside session maintenance v172', () => {
  const collected = registry.collectMigrations();
  const bindings = bindingSchema.workflowBindingMigrations;
  expect(bindings.map(m => m.version)).toEqual([171, 173, 174, 175]);
  expect(collected.filter(m => m.version >= 171 && m.version <= 175)).toEqual([
    bindings[0], recoveryScheduleMigrations.find(m => m.version === 172), bindings[1], bindings[2], bindings[3],
  ]);
});

it('rejects a workflow binding collision with session maintenance v172', () => {
  const collision = [...bindingSchema.workflowBindingMigrations, { ...bindingMigration, version: 172 }];
  const spy = vi.spyOn(bindingSchema, 'workflowBindingMigrations', 'get').mockReturnValue(collision);
  try { expect(() => registry.collectMigrations()).toThrow('Conflicting workflow binding migration version 172'); }
  finally { spy.mockRestore(); }
});

it('preserves a legacy ACL row and leaves all four v171 binding fields null', async () => {
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    const aclMigration = migrations.find(migration => migration.version === 18)!;
    for (const sql of aclMigration.sql) await db.exec(db.dialect.renderDdl(sql));
    await db.exec(`INSERT INTO bot_workflow_permissions (
      id, bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, [42, 'bot-1', 'owner-1', 'workflow-1', 'dev', 1, 1, 0, 100, 200]);
    const legacyRows = await db.query('SELECT * FROM bot_workflow_permissions');
    expect(legacyRows).toHaveLength(1);

    for (const sql of bindingMigration.sql) await db.exec(db.dialect.renderDdl(sql));

    expect(await db.query('SELECT * FROM bot_workflow_permissions')).toEqual([{
      ...legacyRows[0],
      binding_enabled: null,
      version_mode: null,
      primary_release_id: null,
      binding_revision: null,
    }]);
  } finally {
    await db.close();
  }
});

it('applies v173 once after session maintenance and preserves legacy ACLs and v171 bindings without a backfill', async ({ onTestFinished }) => {
  const db = new SqliteDatabase(new Database(':memory:'));
  onTestFinished(() => db.close());
  await migrateThrough(db, 172);
  expect(await db.query(`SELECT name FROM pragma_table_info('insight_session_recovery_schedule') WHERE name = 'task_type'`))
    .toEqual([{ name: 'task_type' }]);

  const previousReleaseColumn = () => db.query(`SELECT type, "notnull", dflt_value
    FROM pragma_table_info('bot_workflow_permissions') WHERE name = 'previous_release_id'`);
  expect(await previousReleaseColumn()).toEqual([]);
  await db.exec(`INSERT INTO bot_workflow_permissions (
    id, bot_id, bot_owner_id, workflow_id, env, can_view, can_execute, can_edit, gmt_create, gmt_modified,
    binding_enabled, version_mode, primary_release_id, binding_revision
  ) VALUES
    (42, 'legacy-bot', 'legacy-owner', 'workflow-1', 'dev', 1, 1, 0, 100, 200, NULL, NULL, NULL, NULL),
    (43, 'lock-bot', 'lock-owner', 'workflow-1', 'dev', 1, 1, 1, 110, 210, 1, 'lock', 9001, 3),
    (44, 'follow-bot', 'follow-owner', 'workflow-1', 'dev', 1, 0, 0, 120, 220, 1, 'follow', NULL, 2)`);
  const readRows = () => db.query('SELECT * FROM bot_workflow_permissions ORDER BY id');
  const before = await readRows();
  expect(before).toHaveLength(3);

  await runMigrations(db, 'sqlite');
  await runMigrations(db, 'sqlite');

  expect(await db.query('SELECT version FROM schema_version WHERE version BETWEEN 171 AND 174 ORDER BY id'))
    .toEqual([{ version: 171 }, { version: 172 }, { version: 173 }, { version: 174 }]);
  expect(await previousReleaseColumn()).toEqual([{ type: 'INTEGER', notnull: 0, dflt_value: 'NULL' }]);
  expect(await readRows()).toEqual(before.map(row => ({ ...row, previous_release_id: null })));
});

it('upgrades v173 to v174 and keeps distinct pending and bound admissions on replay', async ({ onTestFinished }) => {
  const db = new SqliteDatabase(new Database(':memory:'));
  onTestFinished(() => db.close());
  await migrateThrough(db, 173);
  const columns = () => db.query(`SELECT name, type, "notnull", pk FROM pragma_table_info('workflow_launch_admissions') ORDER BY cid`);
  expect(await columns()).toEqual([]);
  await runMigrations(db, 'sqlite');
  expect(await columns()).toEqual([
    { name: 'launch_hash', type: 'TEXT', notnull: 1, pk: 1 },
    { name: 'request_hash', type: 'TEXT', notnull: 1, pk: 0 },
    { name: 'admission_id', type: 'TEXT', notnull: 1, pk: 0 },
    { name: 'descriptor_json', type: 'TEXT', notnull: 1, pk: 0 },
    { name: 'flow_id', type: 'VARCHAR(128)', notnull: 0, pk: 0 },
    { name: 'gmt_create', type: 'INTEGER', notnull: 1, pk: 0 },
    { name: 'gmt_modified', type: 'INTEGER', notnull: 1, pk: 0 },
  ]);

  const descriptor = JSON.stringify({ permissionId: '42', revision: '3', releaseId: '9001', commit: 'abc', evidence: 'ref' });
  const insert = (launch: string, admission: string, request = 'f'.repeat(64)) => db.exec(
    `INSERT INTO workflow_launch_admissions (launch_hash, request_hash, admission_id, descriptor_json, gmt_modified)
     VALUES (?, ?, ?, ?, 1)`, [launch, request, admission, descriptor]);
  const first = 'a'.repeat(64), second = 'b'.repeat(64), third = 'c'.repeat(64);
  await insert(first, first);
  await insert(second, second);
  await insert(third, third);
  await expect(insert(first, 'd'.repeat(64))).rejects.toThrow(/UNIQUE.*launch_hash/);
  await expect(insert('d'.repeat(64), second)).rejects.toThrow(/UNIQUE.*admission_id/);
  await expect(insert('short', 'd'.repeat(64))).rejects.toThrow(/CHECK/);
  await expect(insert('d'.repeat(64), 'A'.repeat(64))).rejects.toThrow(/CHECK/);
  await expect(insert('d'.repeat(64), 'e'.repeat(64), 'x'.repeat(64))).rejects.toThrow(/CHECK/);

  const bind = (launch: string, flow: string | Buffer) => db.exec(
    'UPDATE workflow_launch_admissions SET flow_id = ? WHERE launch_hash = ?', [flow, launch]);
  await bind(first, 'Flow-1');
  await expect(bind(second, 'Flow-1')).rejects.toThrow(/UNIQUE.*flow_id/);
  await bind(second, 'flow-1');
  await expect(bind(third, Buffer.from('Flow-1'))).rejects.toThrow(/CHECK/);
  await expect(bind(third, 'x'.repeat(129))).rejects.toThrow(/CHECK/);
  await expect(bind(third, 'flów')).rejects.toThrow(/CHECK/);
  await expect(bind(third, 'Flow-1\0suffix')).rejects.toThrow(/CHECK/);
  await runMigrations(db, 'sqlite');
  expect(await db.query('SELECT version FROM schema_version WHERE version = 174')).toEqual([{ version: 174 }]);
  expect(await db.query(`SELECT flow_id, descriptor_json, gmt_create > 0 AS created, gmt_modified > 1 AS updated
    FROM workflow_launch_admissions ORDER BY launch_hash`)).toEqual([
    { flow_id: 'Flow-1', descriptor_json: descriptor, created: 1, updated: 1 },
    { flow_id: 'flow-1', descriptor_json: descriptor, created: 1, updated: 1 },
    { flow_id: null, descriptor_json: descriptor, created: 1, updated: 0 },
  ]);
});

it('delivers only the v171 column additions rendered for managed MySQL', () => {
  const tableAlter = 'ALTER TABLE bot_workflow_permissions';
  const columns = bindingMigration.sql.map(sql => dialectFor('mysql').renderDdl(sql).replace(`${tableAlter} `, ''));
  const delivered = readFileSync(new URL('../../../../scripts/sql/workflow-bindings-v171.mysql.sql', import.meta.url), 'utf8');

  expect(delivered.replace(/^--.*$/gm, '').replace(/\s+/g, ' ').trim())
    .toBe(`${tableAlter} ${columns.join(', ')};`);
});

it.each(['mysql', 'zdas'] as const)('delivers only the nullable v173 column rendered for %s', dbType => {
  const migration = bindingSchema.workflowBindingMigrations.find(migration => migration.version === 173);
  expect(migration?.sql).toEqual(['ALTER TABLE bot_workflow_permissions ADD COLUMN previous_release_id BIGINT DEFAULT NULL']);
  const delivered = readFileSync(new URL('../../../../scripts/sql/workflow-bindings-v173.mysql.sql', import.meta.url), 'utf8');

  expect(delivered.replace(/^--.*$/gm, '').replace(/\s+/g, ' ').trim())
    .toBe(`${dialectFor(dbType).renderDdl(migration!.sql[0])};`);
});

it('ships only the v174 operator table with full binary keys and native MySQL timestamps', () => {
  const delivered = readFileSync(new URL('../../../../scripts/sql/workflow-bindings-v174.mysql.sql', import.meta.url), 'utf8');
  const ddl = delivered.replace(/^--.*$/gm, '').replace(/ COMMENT '[^']*'/g, '').replace(/\s+/g, ' ').trim();
  const hash = 'CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL';
  expect(ddl).toBe([
    'CREATE TABLE IF NOT EXISTS workflow_launch_admissions (',
    `launch_hash ${hash}, request_hash ${hash}, admission_id ${hash},`,
    'descriptor_json LONGTEXT NOT NULL,',
    'flow_id VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL,',
    'gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,',
    'gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,',
    'PRIMARY KEY (launch_hash),',
    'UNIQUE KEY uk_workflow_launch_admission (admission_id),',
    'UNIQUE KEY uk_workflow_launch_flow (flow_id),',
    "CHECK (launch_hash REGEXP '^[0-9a-f]{64}$'),",
    "CHECK (request_hash REGEXP '^[0-9a-f]{64}$'),",
    "CHECK (admission_id REGEXP '^[0-9a-f]{64}$')",
    ') ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;',
  ].join(' '));
});
