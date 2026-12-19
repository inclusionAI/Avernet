// @vitest-environment node
import Database from 'better-sqlite3';
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { BotWorkflowPermissionRepository, WorkflowVersionConfigurationConflict } from '@avernet/clawweb-shared/server/repositories/bot-workflow-permission-repository';
import { WorkflowRolloutLifecycle, type RolloutAuthority } from '../workflow-rollout-lifecycle.js';
import { WorkflowLaunchService } from '../workflow-launch.js';
import type { WorkflowLaunchHost } from '../../contracts/workflow-launch.js';

const scope = { permissionId: '42', workflowId: 'invoice', botId: 'bot', ownerId: 'owner', env: 'pre' };
const previous = { botPublicationId: '18084', baasOnlinePublishId: '123487', workflowReleaseId: '903' };
const target = { botPublicationId: '18189', baasOnlinePublishId: '123533', workflowReleaseId: '904' };
const plan = { tenantId: 'tenant', scope, previous, target, expectedRevision: '5' };
const request = (launchKey: string) => ({ workflowId: 'invoice', launchKey, requestHash: 'a'.repeat(64) });
const auth: RolloutAuthority = { confirm: async () => true, resolveCommit: async (_, r) => (r.version === 3 ? 'a' : 'b').repeat(40) };
const host = (side: typeof target, deviceId = 'same-device'): WorkflowLaunchHost => ({
  tenantId: plan.tenantId, ...scope, authorizeReceipt: async () => true, resolveCommit: auth.resolveCommit,
  authorizeNew: async () => ({ permissionId: '42', generation: `process-${side.botPublicationId}`,
    process: { deviceId, generation: `process-${side.botPublicationId}`, stage: 'online', eligibility: 'admitted',
      botPublicationId: side.botPublicationId, baasOnlinePublishId: side.baasOnlinePublishId } }),
});
let seed: Buffer, db: SqliteDatabase, coordinator: WorkflowRolloutLifecycle, launcher: WorkflowLaunchService;
beforeAll(async () => {
  const raw = new Database(':memory:');
  const template = new SqliteDatabase(raw);
  await runMigrations(template, 'sqlite');
  raw.exec(`INSERT INTO bot_workflow_permissions (id, bot_id, bot_owner_id, workflow_id, env, can_execute,
    binding_enabled, version_mode, primary_release_id, binding_revision) VALUES (42,'bot','owner','invoice','pre',1,1,'lock',903,5)`);
  for (const v of [3, 4]) raw.prepare(`INSERT INTO workflow_deploy_history
    (id,pack_id,workflow_id,deploy_number,version,tag_name,action,spec_json,is_active)
    VALUES (?, 'finance', 'invoice', ?, ?, ?, 'deploy', ?, 0)`).run(900 + v, v, v, `deploy/invoice/#${v}`,
    JSON.stringify({ id: 'invoice', title: `Release ${v}`, nodes: [{ id: 'visit', executor: { type: 'agent' } }] }));
  seed = raw.serialize();
  await template.close();
});
beforeEach(() => {
  db = new SqliteDatabase(new Database(seed));
  coordinator = new WorkflowRolloutLifecycle(db, auth);
  launcher = new WorkflowLaunchService(db);
});
afterEach(() => db.close());
const read = () => db.query('SELECT primary_release_id, previous_release_id, binding_revision FROM bot_workflow_permissions');
async function candidate(who: WorkflowLaunchHost, key: string) {
  const result = await launcher.prepare(who, request(key));
  if (result.kind !== 'candidate') throw new Error('Expected a fresh candidate');
  return { id: result.release.releaseId, submit: () => launcher.admit(who, { ...request(key), candidateHash: result.candidateHash,
    workflowDigest: `sha256:${'1'.repeat(64)}`, packDigest: `sha256:${'2'.repeat(64)}` }) };
}

describe('fixed-to-fixed instance rollout', () => {
  it('routes 8 old and 2 new processes, then closes the old side without rebinding their receipts', async () => {
    const prior = await candidate(host(previous), 'before');
    const start = await coordinator.apply(plan, 'online_started');
    expect(await coordinator.apply(plan, 'online_started')).toEqual(start);
    expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: 903, binding_revision: 6 }]);
    await expect(prior.submit()).rejects.toMatchObject({ status: 409 });
    const receipts = [];
    for (let i = 0; i < 10; i++) {
      const who = host(i < 8 ? previous : target, `device-${i}`);
      const selected = await candidate(who, `new-${i}`);
      expect(selected.id).toBe(i < 8 ? '903' : '904');
      receipts.push(await selected.submit());
    }
    expect(receipts.filter(r => r.releaseId === '903')).toHaveLength(8);
    const old = await candidate(host(previous), 'pending');
    await coordinator.apply(plan, 'online_succeeded');
    await expect(old.submit()).rejects.toMatchObject({ code: 'OLD_PROCESS_RETIRED' });
    expect((await candidate(host(target), 'new')).id).toBe('904');
    await coordinator.apply(plan, 'old_traffic_stopped');
    expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: null, binding_revision: 8 }]);
    await expect(candidate(host(previous), 'late')).rejects.toMatchObject({ code: 'PROCESS_RETIRED' });
    expect(await launcher.prepare(host(target), request('new-0'))).toEqual({ ...receipts[0], created: false });
    expect((await candidate(host(target), 'fresh')).id).toBe('904');
    await expect(coordinator.apply(plan, 'online_started')).rejects.toMatchObject({ status: 409 });
  });

  it('never admits an old process if the first authoritative observation is already successful', async () => {
    await coordinator.apply(plan, 'online_succeeded');
    await expect(candidate(host(previous), 'stale')).rejects.toMatchObject({ code: 'OLD_PROCESS_RETIRED' });
    expect((await candidate(host(target), 'first')).id).toBe('904');
    await expect(coordinator.apply(plan, 'online_started')).rejects.toMatchObject({ status: 409 });
  });

  it('blocks new admissions during rollback and keeps V4 receipts after V3 restoration', async () => {
    await coordinator.apply(plan, 'online_started');
    const pin = await (await candidate(host(target), 'accepted')).submit();
    const stale = await candidate(host(target), 'abort');
    await coordinator.apply(plan, 'stop_target');
    await expect(stale.submit()).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
    await expect(candidate(host(previous), 'premature')).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
    await expect(coordinator.apply(plan, 'previous_restored', previous.baasOnlinePublishId)).rejects.toMatchObject({ status: 409 });
    await coordinator.apply(plan, 'previous_restored', '123990');
    await expect(candidate(host(previous), 'retired')).rejects.toMatchObject({ code: 'PROCESS_RETIRED' });
    expect((await candidate(host({ ...previous, baasOnlinePublishId: '123990' }), 'restored')).id).toBe('903');
    await expect(candidate(host(target), 'late')).rejects.toMatchObject({ code: 'PROCESS_RETIRED' });
    expect(await launcher.prepare(host(previous), request('accepted'))).toEqual({ ...pin, created: false });
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 8 }]);
  });

  it('requires a link before a staged process can take traffic and a fresh attempt after full-cutover rollback', async () => {
    const staged = host(target);
    const evidence = (await staged.authorizeNew(db, scope.workflowId))!;
    staged.authorizeNew = async () => ({ ...evidence, process: { ...evidence.process!, requiresRollout: true } });
    await expect(candidate(staged, 'too-soon')).rejects.toMatchObject({ code: 'ROLLOUT_NOT_READY' });
    await coordinator.apply(plan, 'online_started');
    expect((await candidate(staged, 'eligible')).id).toBe('904');
    await coordinator.apply(plan, 'online_succeeded');
    await coordinator.apply(plan, 'old_traffic_stopped');
    await coordinator.apply(plan, 'stop_target');
    await expect(candidate(staged, 'stopped')).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
    await coordinator.apply(plan, 'previous_restored', '123999');
    expect((await candidate(host({ ...previous, baasOnlinePublishId: '123999' }), 'restored')).id).toBe('903');
  });

  it('rejects stale control events, unproven attempts and out-of-order cleanup', async () => {
    await expect(new WorkflowRolloutLifecycle(db, { ...auth, confirm: async () => false }).apply(plan, 'online_started'))
      .rejects.toMatchObject({ code: 'ROLLOUT_EVENT_NOT_VERIFIED' });
    await expect(coordinator.apply({ ...plan, expectedRevision: '4' }, 'online_started')).rejects.toMatchObject({ status: 409 });
    await coordinator.apply(plan, 'online_started');
    await expect(coordinator.apply(plan, 'old_traffic_stopped')).rejects.toMatchObject({ status: 409 });
    await expect(coordinator.apply({ ...plan, target: { ...target, baasOnlinePublishId: 'other' } }, 'online_succeeded'))
      .rejects.toMatchObject({ status: 409 });
    await expect(candidate(host({ ...target, baasOnlinePublishId: 'verify' }), 'other')).rejects.toMatchObject({ status: 409 });
    await expect(candidate({ ...host(previous), authorizeNew: async () => ({ permissionId: '42', generation: 'p' }) }, 'missing'))
      .rejects.toMatchObject({ code: 'PROCESS_EVIDENCE_REQUIRED' });
    await expect(new BotWorkflowPermissionRepository(db).updateVersionConfiguration(42, scope.workflowId, {
      version_mode: 'follow', binding_enabled: 1, primary_release_id: null, expected_revision: '6',
    }, async () => true)).rejects.toBeInstanceOf(WorkflowVersionConfigurationConflict);
    const pending = await candidate(host(previous), 'revoked');
    await db.exec('UPDATE bot_workflow_permissions SET can_execute = 0');
    await expect(pending.submit()).rejects.toMatchObject({ status: 403 });
  });

  it('rolls back the ACL write if the durable link cannot be saved; missing publications never activate', async () => {
    await expect(coordinator.apply({ ...plan, target: { ...target, workflowReleaseId: '905' } }, 'online_started'))
      .rejects.toMatchObject({ code: 'BOUND_RELEASE_INVALID' });
    await db.exec(`CREATE TRIGGER reject_insert BEFORE INSERT ON workflow_instance_rollouts BEGIN SELECT RAISE(ABORT, 'blocked'); END`);
    await expect(coordinator.apply(plan, 'online_started')).rejects.toThrow('blocked');
    expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 5 }]);
  });
});

it('accepts a verified stop before the first successful poll without ever exposing V4', async () => {
  await coordinator.apply(plan, 'stop_target');
  expect(await read()).toEqual([{ primary_release_id: 903, previous_release_id: null, binding_revision: 5 }]);
  await expect(candidate(host(previous), 'pending')).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
  await coordinator.apply(plan, 'previous_restored', '123994');
  expect((await candidate(host({ ...previous, baasOnlinePublishId: '123994' }), 'restored')).id).toBe('903');
});

it('a closed rollout can be withdrawn after a no-op save or a later explicit policy change', async () => {
  await coordinator.apply(plan, 'online_succeeded');
  await coordinator.apply(plan, 'old_traffic_stopped');
  const permissions = new BotWorkflowPermissionRepository(db);
  const existing = await permissions.updateVersionConfiguration(42, 'invoice', {
    binding_enabled: 1, version_mode: 'lock', primary_release_id: '904', expected_revision: '7',
  }, async () => true);
  expect(existing?.binding_revision).toBe('7');
  const follow = await permissions.updateVersionConfiguration(42, 'invoice', {
    binding_enabled: 1, version_mode: 'follow', primary_release_id: null, expected_revision: '7',
  }, async () => true);
  expect(follow?.binding_revision).toBe('8');
  await coordinator.apply(plan, 'stop_target');
  await expect(launcher.prepare(host(target), request('withdrawn'))).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
  await coordinator.apply(plan, 'previous_restored', '123995');
  const restored = host({ ...previous, baasOnlinePublishId: '123995' });
  await expect(launcher.prepare(restored, request('new'))).rejects.toMatchObject({ code: 'STABLE_BINDING_REQUIRED' });
  expect(await launcher.prepare({ ...restored, canFollowPublished: async () => true }, request('new')))
    .toEqual({ kind: 'follow', source: 'configured' });
  expect(await read()).toEqual([{ primary_release_id: null, previous_release_id: null, binding_revision: 8 }]);
});

it.each(['rolling','closed'])('rename detaches the old %s plan and allows explicit repair without transferring receipts', async phase => {
  const { getCurrentEnv } = await import('@avernet/clawweb-shared/server/env');
  const env = getCurrentEnv();
  await db.exec('UPDATE bot_workflow_permissions SET env=?', [env]);
  const localPlan = { ...plan, scope: { ...scope, env } };
  await coordinator.apply(localPlan, 'online_started');
  const original = { ...host(previous), env };
  const admitted = await (await candidate(original, 'before-rename')).submit();
  if (phase === 'closed') {
    await coordinator.apply(localPlan, 'online_succeeded');
    await coordinator.apply(localPlan, 'old_traffic_stopped');
  }
  const permissions = new BotWorkflowPermissionRepository(db);
  await permissions.updateWorkflowId('invoice', 'renamed');
  await expect(candidate(original, 'no-grant')).rejects.toMatchObject({ status: 403 });
  expect(await launcher.prepare(original, request('before-rename'))).toEqual({ ...admitted, created: false });
  const [moved] = await permissions.listVersionConfigurations('renamed');
  expect(moved.binding_enabled).toBe(0);
  await permissions.updateVersionConfiguration(42, 'renamed', { binding_enabled: 1, version_mode: 'follow',
    primary_release_id: null, expected_revision: moved.binding_revision }, async () => true);
  const renamed = { ...request('before-rename'), workflowId: 'renamed' };
  await expect(launcher.prepare(original, renamed)).rejects.toMatchObject({ code: 'STABLE_BINDING_REQUIRED' });
  expect(await launcher.prepare({ ...original, canFollowPublished: async () => true }, renamed))
    .toEqual({ kind: 'follow', source: 'configured' });
});

it('preserves a deliberate repin to the same target across a subsequent verified rollback', async () => {
  await coordinator.apply(plan, 'online_succeeded');
  await coordinator.apply(plan, 'old_traffic_stopped');
  const permissions = new BotWorkflowPermissionRepository(db);
  await permissions.updateVersionConfiguration(42, 'invoice', { binding_enabled: 1, version_mode: 'follow',
    primary_release_id: null, expected_revision: '7' }, async () => true);
  await permissions.updateVersionConfiguration(42, 'invoice', { binding_enabled: 1, version_mode: 'lock',
    primary_release_id: '904', expected_revision: '8' }, async () => true);
  await coordinator.apply(plan, 'stop_target');
  await coordinator.apply(plan, 'previous_restored', '123992');
  await expect(candidate(host(target), 'retired-again')).rejects.toMatchObject({ code: 'PROCESS_RETIRED' });
  expect(await read()).toEqual([{ primary_release_id: 904, previous_release_id: null, binding_revision: 9 }]);
});

it.each([true, false])('recovers a verified same-attempt retry into target-only mode (started=%s)', async started => {
  if (started) await coordinator.apply(plan, 'online_started');
  await coordinator.apply(plan, 'stop_target');
  await expect(candidate(host(target), 'denied')).rejects.toMatchObject({ code: 'ROLLOUT_STOPPED' });
  await coordinator.apply(plan, 'online_succeeded');
  await expect(candidate(host(previous), 'old-closed')).rejects.toMatchObject({ code: 'OLD_PROCESS_RETIRED' });
  expect((await candidate(host(target), 'retry-ok')).id).toBe('904');
});

it('a shared definition rename fences old linked grants outside the initiating environment', async () => {
  const { getCurrentEnv } = await import('@avernet/clawweb-shared/server/env');
  const env = getCurrentEnv() === 'pre' ? 'prod' : 'pre';
  await db.exec('UPDATE bot_workflow_permissions SET env=?', [env]);
  const other = { ...host(previous), env };
  await coordinator.apply({ ...plan, scope: { ...scope, env } }, 'online_started');
  const permissions = new BotWorkflowPermissionRepository(db);
  await permissions.updateWorkflowId('invoice', 'renamed');
  await expect(candidate(other, 'old-name')).rejects.toMatchObject({ status: 409 });
  expect((await permissions.listVersionConfigurations('invoice'))[0].binding_enabled).toBe(0);
});


it('supports v174 stable lock and follow without opening the process-aware path on a missing rollout table', async () => {
  const legacy = { ...host(previous), authorizeNew: async () => ({ permissionId: '42', generation: 'legacy' }) };
  await db.exec('DROP TABLE workflow_instance_rollouts');
  const stable = await candidate(legacy, 'pre-v175');
  expect(await stable.submit()).toMatchObject({ created: true, releaseId: '903' });
  await expect(candidate(host(target), 'new-host')).rejects.toMatchObject({ code: 'LAUNCH_UNAVAILABLE' });
  await db.exec(`UPDATE bot_workflow_permissions SET previous_release_id=904`);
  await expect(candidate(legacy, 'dual')).rejects.toMatchObject({ status: 503 });
  await db.exec(`UPDATE bot_workflow_permissions SET version_mode='follow', previous_release_id=NULL, primary_release_id=NULL`);
  expect(await launcher.prepare(legacy, request('follow'))).toEqual({ kind: 'follow', source: 'configured' });
  await expect(launcher.prepare({ ...legacy, admitFollow: true }, request('enrolled'))).rejects.toMatchObject({ status: 503 });
  await db.exec(`UPDATE bot_workflow_permissions SET version_mode=NULL, binding_revision=NULL, binding_enabled=NULL`);
  expect(await launcher.prepare(legacy, request('unset'))).toEqual({ kind: 'follow', source: 'unconfigured' });
  await db.exec('CREATE TABLE workflow_instance_rollouts (permission_id INTEGER)');
  await expect(launcher.prepare(legacy, request('broken'))).rejects.toMatchObject({ status: 503 });
});
