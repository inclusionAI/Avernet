// @vitest-environment node
import Database from 'better-sqlite3';
import { expect, it } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { readWorkflowInstanceRolloutBinding } from '../workflow-instance-rollout-binding.js';

const scope = { permissionId: '42', botId: 'service-bot', ownerId: 'owner', workflowId: 'invoice-review', env: 'pre' };

async function setup() {
  const db = new SqliteDatabase(new Database(':memory:'));
  try {
    await runMigrations(db, 'sqlite');
    await db.exec(`INSERT INTO bot_workflow_permissions
      (id, bot_id, bot_owner_id, workflow_id, env, can_execute, binding_enabled, version_mode,
      primary_release_id, previous_release_id, binding_revision)
      VALUES (42, 'service-bot', 'owner', 'invoice-review', 'pre', 1, 1, 'lock',
      9223372036854775807, 9223372036854775806, 9007199254740993),
      (43, 'service-bot', 'owner', 'invoice-review', 'prod', 0, NULL, NULL, NULL, NULL, NULL),
      (9007199254740992, 'service-bot', 'owner', 'invoice-review', 'canary', 0, NULL, NULL, NULL, NULL, NULL),
      (9007199254740993, 'service-bot', 'owner', 'invoice-review', 'test', 1, NULL, NULL, NULL, NULL, NULL)`);
    return db;
  } catch (error) {
    await db.close();
    throw error;
  }
}

it('reads the exact physical grant, preserving database BIGINTs without numeric conversion', async ({ onTestFinished }) => {
  const db = await setup();
  onTestFinished(() => db.close());
  expect(await readWorkflowInstanceRolloutBinding(db, scope)).toEqual({
    scope, canExecute: true, enabled: true, mode: 'lock', bindingRevision: '9007199254740993',
    previousReleaseId: '9223372036854775806', primaryReleaseId: '9223372036854775807',
  });
  expect(await readWorkflowInstanceRolloutBinding(db, { ...scope, permissionId: '43', env: 'prod' })).toEqual({
    scope: { ...scope, permissionId: '43', env: 'prod' }, canExecute: false, enabled: false, mode: null,
    bindingRevision: null, previousReleaseId: null, primaryReleaseId: null,
  });
});

it('does not inherit from alternate environments, owners, or grant IDs', async ({ onTestFinished }) => {
  const db = await setup();
  onTestFinished(() => db.close());
  for (const identity of [
    { ...scope, permissionId: '43' }, { ...scope, env: 'prod' }, { ...scope, botId: 'SERVICE-BOT' },
    { ...scope, workflowId: 'invoice-review ' }, { ...scope, ownerId: '*' },
  ]) expect(await readWorkflowInstanceRolloutBinding(db, identity)).toBeNull();

  await db.exec('DELETE FROM bot_workflow_permissions WHERE id = ?', [scope.permissionId]);
  expect(await readWorkflowInstanceRolloutBinding(db, scope)).toBeNull();
});


it('looks up large physical IDs exactly without aliasing an adjacent permission', async ({ onTestFinished }) => {
  const db = await setup();
  onTestFinished(() => db.close());
  const first = { ...scope, permissionId: '9007199254740992', env: 'canary' };
  const second = { ...scope, permissionId: '9007199254740993', env: 'test' };
  expect(await readWorkflowInstanceRolloutBinding(db, first)).toMatchObject({ scope: first, canExecute: false });
  expect(await readWorkflowInstanceRolloutBinding(db, second)).toMatchObject({ scope: second, canExecute: true });
  expect(await readWorkflowInstanceRolloutBinding(db, { ...second, permissionId: first.permissionId })).toBeNull();
});
