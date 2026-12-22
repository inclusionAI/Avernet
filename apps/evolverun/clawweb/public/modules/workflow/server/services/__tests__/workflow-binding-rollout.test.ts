// @vitest-environment node
import Database from 'better-sqlite3';
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { applyBoundWorkflowRollout, type BindingRolloutState } from '../workflow-binding-rollout.js';
import type { RolloutAuthority, RolloutEvent } from '../workflow-rollout-lifecycle.js';

const scope = { permissionId: '42', workflowId: 'invoice', botId: 'bot', ownerId: 'owner', env: 'pre' };
const previous = { botPublicationId: '18084', baasOnlinePublishId: '123487', workflowReleaseId: '903' };
const target = { botPublicationId: '18189', baasOnlinePublishId: '123533', workflowReleaseId: '904' };
const plan = { tenantId: 'tenant', scope, previous, target, expectedRevision: '5' };
const authority: RolloutAuthority = { confirm: async () => true, resolveCommit: async () => 'a'.repeat(40) };
let seed: Buffer, db: SqliteDatabase;
beforeAll(async () => {
  const raw = new Database(':memory:');
  const template = new SqliteDatabase(raw);
  await runMigrations(template, 'sqlite');
  // Model an existing OCB publication. The test uses no workflow journals.
  raw.exec(`DROP TABLE IF EXISTS workflow_launch_admissions;
    DROP TABLE IF EXISTS workflow_instance_rollouts;
    DROP TABLE IF EXISTS workflow_launch_processes;
    DROP TABLE IF EXISTS workflow_launch_process_scopes;
    DROP TABLE IF EXISTS workflow_rollout_intents;
    CREATE TABLE ac_bot_publish (id INTEGER PRIMARY KEY, ext TEXT NOT NULL);
    INSERT INTO ac_bot_publish VALUES (18189, '{"publish":{"online":"123533"}}');
    INSERT INTO bot_workflow_permissions (id, bot_id, bot_owner_id, workflow_id, env, can_execute,
      binding_enabled, version_mode, primary_release_id, binding_revision) VALUES (42,'bot','owner','invoice','pre',1,1,'lock',903,5)`);
  for (const v of [3, 4]) raw.prepare(`INSERT INTO workflow_deploy_history
    (id,pack_id,workflow_id,deploy_number,version,tag_name,action,spec_json,is_active)
    VALUES (?, 'finance', 'invoice', ?, ?, ?, 'deploy', ?, 0)`).run(900 + v, v, v, `deploy/invoice/#${v}`,
    JSON.stringify({ id: 'invoice', title: `Release ${v}`, nodes: [{ id: 'visit', executor: { type: 'agent' } }] }));
  seed = raw.serialize();
  await template.close();
});
beforeEach(() => { db = new SqliteDatabase(new Database(seed)); });
afterEach(() => db.close());
const read = () => db.query('SELECT primary_release_id, previous_release_id, binding_revision FROM bot_workflow_permissions');
const ext = async () => JSON.parse((await db.query<{ ext: string }>('SELECT ext FROM ac_bot_publish WHERE id=18189'))[0].ext);
async function apply(event: RolloutEvent, input = plan, confirmed = authority, restored?: string, failSave = false) {
  return db.transaction(async tx => {
    const [row] = await tx.query<{ ext: string }>('SELECT ext FROM ac_bot_publish WHERE id=18189');
    const before = JSON.parse(row.ext);
    const state = await applyBoundWorkflowRollout(tx, input, (before.workflowBindingRollout ?? null) as BindingRolloutState | null,
      event, confirmed, restored);
    if (failSave) throw new Error('publication ext write failed');
    const save = await tx.exec('UPDATE ac_bot_publish SET ext=? WHERE id=18189 AND ext=?',
      [JSON.stringify({ ...before, workflowBindingRollout: state }), row.ext]);
    if (save.affectedRows !== 1) throw new Error('publication conflict');
    return state;
  });
}

describe('publication-backed rollout without workflow launch/rollout tables', () => {
  it('updates both IDs only on the authoritative online transition, then clears the previous ID', async () => {
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 5 }]);
    const rolling = await apply('online_started');
    expect(rolling).toMatchObject({ phase: 'rolling', revision: '6' });
    expect(await apply('online_started')).toEqual(rolling);
    expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: 903, binding_revision: 6 }]);
    await expect(apply('old_traffic_stopped')).rejects.toMatchObject({ code: 'ROLLOUT_STATE_CONFLICT' });
    await apply('online_succeeded');
    expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: 903, binding_revision: 7 }]);
    await expect(apply('old_traffic_stopped', plan, { ...authority, confirm: async () => false }))
      .rejects.toMatchObject({ code: 'ROLLOUT_EVENT_NOT_VERIFIED' });
    await apply('old_traffic_stopped');
    expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: null, binding_revision: 8 }]);
    expect(await ext()).toMatchObject({ publish: { online: '123533' }, workflowBindingRollout: { phase: 'closed' } });
    await expect(apply('online_started')).rejects.toMatchObject({ code: 'ROLLOUT_STATE_CONFLICT' });
  });

  it('rolls back the grant change if storing publication state fails', async () => {
    await expect(apply('online_started', plan, authority, undefined, true)).rejects.toThrow('publication ext write failed');
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 5 }]);
    expect(await ext()).toEqual({ publish: { online: '123533' } });
  });

  it('rejects an unproven event and stale expected grant revision', async () => {
    await expect(apply('online_started', plan, { ...authority, confirm: async () => false }))
      .rejects.toMatchObject({ code: 'ROLLOUT_EVENT_NOT_VERIFIED' });
    await expect(apply('online_started', { ...plan, expectedRevision: '4' }))
      .rejects.toMatchObject({ code: 'ROLLOUT_STATE_CONFLICT' });
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 5 }]);
  });

  it('blocks stale replay and restores the old fixed release only after a distinct verified restore attempt', async () => {
    await apply('online_started');
    await apply('stop_target');
    await expect(apply('previous_restored', plan, authority, previous.baasOnlinePublishId))
      .rejects.toMatchObject({ code: 'ROLLOUT_STATE_CONFLICT' });
    await apply('previous_restored', plan, authority, '123999');
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 8 }]);
    expect(await ext()).toMatchObject({ workflowBindingRollout: { phase: 'restored', restoredOnlineId: '123999' } });
    await expect(apply('online_started')).rejects.toMatchObject({ code: 'ROLLOUT_STATE_CONFLICT' });
  });

  it('finds a missed first observation at online success without reopening old traffic', async () => {
    expect(await apply('online_succeeded')).toMatchObject({ phase: 'draining' });
    await apply('old_traffic_stopped');
    await apply('stop_target');
    await apply('previous_restored', plan, authority, '123999');
    expect(await read()).toMatchObject([{ primary_release_id: 903, previous_release_id: null }]);
  });
});
