// @vitest-environment node
import { readFileSync } from 'node:fs';
import Database from 'better-sqlite3';
import { expect, it } from 'vitest';
import { dialectFor } from '../db/dialect.js';
import { SqliteDatabase } from '../db/sqlite-database.js';
import { migrations } from '../schema.js';
import { workflowBindingMigrations } from '../schema-workflow-binding.js';

const bindingMigration = workflowBindingMigrations.find(migration => migration.version === 171)!;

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

it('delivers only the v171 column additions rendered for managed MySQL', () => {
  const tableAlter = 'ALTER TABLE bot_workflow_permissions';
  const columns = bindingMigration.sql.map(sql => dialectFor('mysql').renderDdl(sql).replace(`${tableAlter} `, ''));
  const delivered = readFileSync(new URL('../../../../scripts/sql/workflow-bindings-v171.mysql.sql', import.meta.url), 'utf8');

  expect(delivered.replace(/^--.*$/gm, '').replace(/\s+/g, ' ').trim())
    .toBe(`${tableAlter} ${columns.join(', ')};`);
});
