import Database from 'better-sqlite3';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { EvolveRepository } from '@avernet/clawevolve/server/repositories/evolve-repository';
import { SessionRecoveryTaskRepository } from '../../../../repositories/repair/session-recovery-task-repository.js';
import { SessionRecoveryTaskService } from '../task-service.js';
import { SESSION_RECOVERY_QUOTA_KEY, parseRecoveryQuota } from '../quota.js';
import { recoveryExecutionConfiguration } from '../bot-configuration.js';
import { logRepairEvent } from '../../common/logging.js';
import { notificationBotConfig } from './bot-config-fixture.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

vi.mock('../../common/logging.js', async original => ({ ...await original<typeof import('../../common/logging.js')>(), logRepairEvent: vi.fn() }));
const close: Array<() => Promise<void>> = [];
afterEach(async () => { vi.restoreAllMocks(); for (const end of close.splice(0)) await end(); });
const limits = { normal: { bot: 1, total: 2 }, high: { bot: 2, total: 2 }, admission: { max_waiting: 100, wait_timeout_ms: 10000 } };
function deferred() { let resolve!: () => void; const promise = new Promise<void>(done => { resolve = done; }); return { promise, resolve }; }
function task(id: string, quotaPool: 'high' | 'normal' | undefined = 'normal', bot = 'bot'): RecoveryStoredTask {
  return { schemaVersion: 'session-recovery-task/v1', taskId: id, level: 'approval', status: 'running', phase: 'assess', version: 1,
    controlPlaneEnvironment: 'pre', teamKey: quotaPool === 'high' ? '97' : 'default', quotaPool,
    request: { event_id: id, delivery_key: id, diagnosis: 'Original operation failed', tc_fault_label: 'TC.MCP.PERMISSION',
      session_key: 'agent:main:session:original', target: { entity_id: 'owner', bot_id: bot, env: 'prod', engine: 'OC' } },
    observationDeadlineAt: null, ownerDeadlineAt: null, plan: null, judgment: null, evidence: [], timeline: [] };
}
async function fixture() {
  const directory = mkdtempSync(join(tmpdir(), 'cw-quota-'));
  const raw = new Database(join(directory, 'tasks.sqlite')); raw.pragma('journal_mode = WAL');
  const otherRaw = new Database(join(directory, 'tasks.sqlite')); otherRaw.pragma('journal_mode = WAL');
  const db = new SqliteDatabase(raw), other = new SqliteDatabase(otherRaw);
  await runMigrations(db, 'sqlite');
  const objects = new Map<string, Buffer>();
  const artifacts = { putObject: vi.fn(async (key: string, content: Buffer) => { objects.set(key, Buffer.from(content)); return { etag: null }; }),
    getObject: vi.fn(async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: 'application/json' })) };
  const tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), artifacts);
  const worker = new SessionRecoveryTaskRepository(other, new EvolveRepository(other), artifacts);
  const configure = async (value: unknown = limits, enabled = 1) => {
    await db.exec('DELETE FROM ce_app_config WHERE config_key = ?', [SESSION_RECOVERY_QUOTA_KEY]);
    await db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, ?, 1)',
      [SESSION_RECOVERY_QUOTA_KEY, JSON.stringify(value && typeof value === 'object' ? { admission: limits.admission, ...value } : value), enabled]);
  };
  const count = async () => Number((await db.query<{ n: number }>("SELECT COUNT(*) AS n FROM ce_tasks WHERE task_type = 'session_recovery'"))[0].n);
  close.push(async () => { await db.close(); await other.close(); rmSync(directory, { recursive: true, force: true }); });
  return { db, other, artifacts, tasks, worker, configure, count,
    create: (value: RecoveryStoredTask, store = tasks) => store.create(value, value.taskId + '-1') };
}

it('keeps absent and disabled quota configuration compatible with existing task creation', async () => {
  const f = await fixture();
  await f.create(task('absent'));
  await f.configure({}, 0);
  await f.create(task('disabled'));
  expect(await f.count()).toBe(2);
  expect(await f.db.query('SELECT * FROM clawweb_distributed_locks')).toEqual([]);
});

it('checks Bot and pool capacity separately and reserves high-pool task capacity', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: 1, total: 1 }, high: { bot: 2, total: 1 } });
  await f.create(task('normal-one'));
  await expect(f.create(task('normal-bot-full'))).rejects.toMatchObject({ status: 429, code: 'recovery_quota_exceeded' });
  await expect(f.create(task('normal-pool-full', 'normal', 'other-bot'))).rejects.toMatchObject({ status: 429 });
  await f.create(task('high-one', 'high'));
  expect(await f.count()).toBe(2);
  expect(await f.db.query('SELECT * FROM clawweb_distributed_locks')).toEqual([]);
  expect(f.artifacts.putObject).toHaveBeenCalledTimes(4);
});

it.each(['pending', 'running', 'waiting_owner', 'waiting_effect'])('counts unfinished %s tasks', async status => {
  const f = await fixture(); await f.configure(); await f.create(task('existing'));
  await f.db.exec('UPDATE ce_tasks SET status = ? WHERE task_id = ?', [status, 'existing']);
  await expect(f.create(task('next'))).rejects.toMatchObject({ status: 429 });
});

it('keeps an AIS retry wait in capacity without creating a second occupancy for the same task', async () => {
  const f = await fixture(); await f.configure();
  const value = task('retrying'); value.executionRetry = { failures: 1, retryAt: Date.now() + 60_000 };
  await f.create(value);
  await expect(f.create(task('new-diagnosis'))).rejects.toMatchObject({ status: 429 });
  expect(await f.count()).toBe(1);
});

it.each(['completed', 'failed', 'canceled', 'settling'])('releases business-task quota for %s', async status => {
  const f = await fixture(); await f.configure(); await f.create(task('ended'));
  await f.db.exec('UPDATE ce_tasks SET status = ? WHERE task_id = ?', [status, 'ended']);
  await f.create(task('next')); expect(await f.count()).toBe(2);
});

it('counts a Bot across frozen pools after promotion and preserves both task assignments', async () => {
  const f = await fixture(); await f.configure();
  await f.create(task('old-normal'));
  await f.create(task('new-high', 'high'));
  await expect(f.create(task('third', 'high'))).rejects.toMatchObject({ status: 429 });
  const first = (await f.tasks.find('old-normal'))!;
  await f.tasks.update(first.taskId, first.version, value => ({ ...value, version: value.version + 1 }));
  expect((await f.tasks.find('old-normal'))?.quotaPool).toBe('normal');
  expect((await f.tasks.find('new-high'))?.quotaPool).toBe('high');
});

it('keeps target environment and Owner in the Bot key while sharing pool totals', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: 1, total: 3 }, high: limits.high });
  await f.create(task('prod'));
  const pre = task('pre'); pre.request.target.env = 'pre'; await f.create(pre);
  const otherOwner = task('other-owner'); otherOwner.request.target.entity_id = 'another-owner'; await f.create(otherOwner);
  await expect(f.create(task('same-prod'))).rejects.toMatchObject({ status: 429 });
  await expect(f.create(task('pool', 'normal', 'unoccupied-bot'))).rejects.toMatchObject({ status: 429 });
});

it('aggregates different Caller/instance sessions under the same Bot capacity', async () => {
  const f = await fixture(); await f.configure();
  const one = task('instance-one'); one.request.target.runtime_identity = { stage: 'online', deviceUuid: 'DEVICE-' + '1'.repeat(32) };
  const two = task('instance-two'); two.request.target.runtime_identity = { stage: 'online', deviceUuid: 'DEVICE-' + '2'.repeat(32) };
  two.request.session_key = 'agent:main:session:another-caller';
  await f.create(one); await expect(f.create(two)).rejects.toMatchObject({ status: 429 });
});

it('does not ignore or guess a missing historical pool when quotas are enabled', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool;
  await f.create(old); await f.configure();
  await expect(f.create(task('new'))).rejects.toMatchObject({ status: 503, code: 'recovery_quota_pool_unclassified' });
  expect(await f.count()).toBe(1);
});

it('refuses new tasks for invalid enabled quota configuration and supports zero capacity', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: '1', total: 1 }, high: limits.high });
  await expect(f.create(task('invalid'))).rejects.toMatchObject({ status: 503 });
  await f.configure({ normal: { bot: 0, total: 0 }, high: limits.high });
  await expect(f.create(task('closed'))).rejects.toMatchObject({ status: 429 });
  expect(await f.count()).toBe(0);
  expect(() => parseRecoveryQuota(JSON.stringify({ ...limits, unknown: true }))).toThrow();
});

function holdNextArtifact(f: Awaited<ReturnType<typeof fixture>>) {
  const entered = deferred(), release = deferred(), original = f.artifacts.putObject.getMockImplementation()!;
  f.artifacts.putObject.mockImplementationOnce(async (key, content) => { entered.resolve(); await release.promise; return original(key, content); });
  return { entered, release };
}

it('returns queue_full without Task/Step or extra OSS when a process has no waiting space', async () => {
  const f = await fixture(); await f.configure({ ...limits, admission: { max_waiting: 0, wait_timeout_ms: 10000 } });
  const held = holdNextArtifact(f), active = f.create(task('active', 'normal', 'active-bot'));
  await held.entered.promise;
  try {
    await expect(f.create(task('busy'))).rejects.toMatchObject({ status: 503, code: 'recovery_quota_busy', reason: 'queue_full' });
    expect(await f.count()).toBe(0); expect(await f.db.query('SELECT step_id FROM ce_steps')).toEqual([]);
    expect(f.artifacts.putObject).toHaveBeenCalledOnce();
  } finally { held.release.resolve(); await active; }
});

it('shares one process worker across stores and control-plane environments for the final slot', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: 20, total: 1 }, high: limits.high });
  const results = await Promise.allSettled(Array.from({ length: 12 }, (_, i) => {
    const value = task('concurrent-' + i); value.controlPlaneEnvironment = i % 2 ? 'prod' : 'pre';
    return f.create(value, i % 2 ? f.worker : f.tasks);
  }));
  expect(results.filter(r => r.status === 'fulfilled')).toHaveLength(1);
  for (const result of results) if (result.status === 'rejected')
    expect(result.reason.code).toBe('recovery_quota_exceeded');
  expect(await f.count()).toBe(1);
  expect(await f.db.query('SELECT step_id FROM ce_steps')).toHaveLength(1);
});

it('deduplicates from database request data while OSS is unavailable and capacity is full', async () => {
  const f = await fixture(); await f.configure();
  const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(async () => []) };
  const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks, agent,
    notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 3_600_000 });
  const request = task('event').request, actor = { userId: 'owner', isAdmin: false };
  const first = await service.create(request, actor);
  await new Promise(resolve => setImmediate(resolve));
  f.artifacts.getObject.mockRejectedValue(new Error('OSS unavailable'));
  await f.configure({ normal: { bot: 0, total: 0 }, high: limits.high });
  const calls = f.artifacts.getObject.mock.calls.length;
  expect(await service.create({ ...request, trace_id: 'new-evidence-hint' }, actor)).toEqual(first);
  await expect(service.create({ ...request, diagnosis: 'Different original request' }, actor)).rejects.toMatchObject({ status: 409 });
  expect(f.artifacts.getObject.mock.calls).toHaveLength(calls);
  expect(agent.start).toHaveBeenCalledOnce(); expect(await f.count()).toBe(1); service.dispose();
});

it('resolves high protection from team config without coupling it to handbook availability', async () => {
  const bots = notificationBotConfig('{"team_key":"97"}');
  const request = task('team').request; request.target.bot_id = 'bot';
  const app = { findByKey: vi.fn(async (key: string) => key === 'session_recovery_teams'
    ? { enabled: 1, config_json: '{"teams":{"97":{"high_protection":true}}}' } : null) };
  expect(await recoveryExecutionConfiguration(request, app, bots)).toMatchObject({ teamKey: '97', quotaPool: 'high', modelApiKeyRef: null });
  app.findByKey.mockImplementation(async key => key === 'session_recovery_teams'
    ? { enabled: 1, config_json: '{"teams":{"97":{"high_protection":false}}}' } : null);
  expect(await recoveryExecutionConfiguration(request, app, bots)).toMatchObject({ teamKey: '97', quotaPool: 'normal' });
  app.findByKey.mockImplementation(async key => key === 'session_recovery_teams'
    ? { enabled: 1, config_json: '{"teams":{"97":{"high_protection":"true"}}}' } : null);
  await expect(recoveryExecutionConfiguration(request, app, bots)).rejects.toMatchObject({ status: 503 });
});


it.each(['absent', 'disabled', 'enabled'] as const)('counts new high/normal tasks once with quota %s', async mode => {
  const f = await fixture();
  if (mode === 'disabled') await f.configure({}, 0);
  if (mode === 'enabled') await f.configure({ normal: { bot: 2, total: 2 }, high: { bot: 2, total: 2 } });
  const app = { findByKey: vi.fn(async (key: string) => key === 'session_recovery_teams'
    ? { enabled: 1, config_json: JSON.stringify({ teams: { '97': { high_protection: true }, default: {} } }) } : null) };
  const start = vi.mocked(logRepairEvent).mock.calls.length;
  for (const pool of ['high', 'normal'] as const) {
    const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(async () => []) };
    const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks, agent,
      handbookConfig: app, botConfigurations: notificationBotConfig(JSON.stringify({ team_key: pool === 'high' ? '97' : 'default' })),
      notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 3_600_000 });
    try {
      const request = task('metric-' + pool, pool).request, actor = { userId: 'owner', isAdmin: false };
      const created = await service.create(request, actor);
      expect(await service.create({ ...request, trace_id: 'duplicate-evidence' }, actor)).toEqual(created);
      await new Promise(resolve => setImmediate(resolve));
    } finally { service.dispose(); }
  }
  const created = vi.mocked(logRepairEvent).mock.calls.slice(start)
    .filter(([, job, event]) => job === 'session_recovery_task' && event === 'created').map(([, , , fields]) => fields);
  expect(created).toHaveLength(2);
  expect(created).toEqual(expect.arrayContaining([
    expect.objectContaining({ pool: 'high', teamKey: '97', ownerId: 'owner', botId: 'bot', count: 1 }),
    expect.objectContaining({ pool: 'normal', teamKey: 'default', ownerId: 'owner', botId: 'bot', count: 1 }),
  ]));
  expect(created.reduce((sum, fields) => sum + fields!.count!, 0)).toBe(await f.count());
  if (mode !== 'enabled') expect(await f.db.query('SELECT * FROM clawweb_distributed_locks')).toEqual([]);
});

it.each(['high', 'normal'] as const)('counts each %s capacity/busy rejection once with its reason', async pool => {
  const f = await fixture(); await f.configure({ normal: { bot: 1, total: 1 }, high: { bot: 1, total: 1 },
    admission: { max_waiting: 0, wait_timeout_ms: 10000 } });
  const start = vi.mocked(logRepairEvent).mock.calls.length;
  await f.create(task('occupied', pool));
  await expect(f.create(task('bot-full', pool))).rejects.toMatchObject({ status: 429 });
  await expect(f.create(task('pool-full', pool, 'other-bot'))).rejects.toMatchObject({ status: 429 });
  const held = holdNextArtifact(f), otherPool = pool === 'normal' ? 'high' : 'normal';
  const active = f.create(task('active-other-pool', otherPool, 'active-bot')); await held.entered.promise;
  try { await expect(f.create(task('busy', pool))).rejects.toMatchObject({ status: 503, reason: 'queue_full' }); }
  finally { held.release.resolve(); await active; }
  const counted = vi.mocked(logRepairEvent).mock.calls.slice(start)
    .filter(([, job, , fields]) => job === 'session_recovery_quota' && fields?.count === 1);
  expect(counted.map(([, , event, fields]) => [event, fields?.pool, fields?.reason])).toEqual([
    ['rejected', pool, 'bot_full'], ['rejected', pool, 'pool_full'], ['busy', pool, 'queue_full'],
  ]);
  expect(await f.count()).toBe(2);
});


it('allows concurrent requests to create one after another when capacity is available', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: 20, total: 20 }, high: limits.high });
  await Promise.all(Array.from({ length: 12 }, (_, i) => f.create(task('spare-' + i), i % 2 ? f.worker : f.tasks)));
  expect(await f.count()).toBe(12);
  expect(await f.db.query('SELECT * FROM clawweb_distributed_locks')).toEqual([]);
});

it('does not resolve a runtime target, write OSS or start AIS when quota is full', async () => {
  const f = await fixture(); await f.configure({ ...limits, normal: { bot: 0, total: 0 } });
  const resolveTarget = vi.fn(async () => { throw new Error('must not resolve'); }), start = vi.fn();
  const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks,
    agent: { start, release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(async () => []) },
    resolveTarget, notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 3600000 });
  try {
    await expect(service.create(task('denied').request, { userId: 'owner', isAdmin: false })).rejects.toMatchObject({ status: 429 });
    expect(resolveTarget).not.toHaveBeenCalled(); expect(f.artifacts.putObject).not.toHaveBeenCalled(); expect(start).not.toHaveBeenCalled();
  } finally { service.dispose(); }
});

it('checks fresh capacity for queued requests and does not retain them until a pool slot is released', async () => {
  const f = await fixture(); await f.configure({ normal: { bot: 3, total: 1 }, high: limits.high });
  const held = holdNextArtifact(f), first = f.create(task('first')); await held.entered.promise;
  const second = f.create(task('second')), third = f.create(task('third'));
  const results = Promise.allSettled([second, third]);
  held.release.resolve(); await first;
  for (const result of await results) {
    expect(result.status).toBe('rejected');
    if (result.status === 'rejected') expect(result.reason).toMatchObject({ reason: 'pool_full', status: 429 });
  }
  expect(await f.count()).toBe(1); expect(f.artifacts.putObject).toHaveBeenCalledTimes(2);
});

it('removes expired and canceled waiting creations without later target or artifact work', async () => {
  const f = await fixture(); await f.configure({ ...limits, normal: { bot: 5, total: 5 },
    admission: { max_waiting: 2, wait_timeout_ms: 30 } });
  const held = holdNextArtifact(f), first = f.create(task('first')); await held.entered.promise;
  const prepare = vi.fn(async () => {}), controller = new AbortController();
  const expired = f.tasks.createPrepared(task('expired'), 'expired-1', prepare);
  const canceled = f.worker.createPrepared(task('canceled'), 'canceled-1', prepare, controller.signal);
  const expiredResult = expect(expired).rejects.toMatchObject({ reason: 'queue_timeout' });
  const canceledResult = expect(canceled).rejects.toMatchObject({ code: 'recovery_creation_canceled' });
  await new Promise(resolve => setImmediate(resolve)); controller.abort();
  try { await Promise.all([expiredResult, canceledResult]); expect(prepare).not.toHaveBeenCalled(); }
  finally { held.release.resolve(); await first; }
  await f.create(task('after'));
  expect(await f.count()).toBe(2); expect(prepare).not.toHaveBeenCalled(); expect(f.artifacts.putObject).toHaveBeenCalledTimes(4);
});

it('deduplicates after waiting without duplicate creation or capacity rejection counts', async () => {
  const f = await fixture(); await f.configure();
  const held = holdNextArtifact(f), value = task('same'), first = f.create(value); await held.entered.promise;
  const start = vi.mocked(logRepairEvent).mock.calls.length, duplicate = f.create(value, f.worker);
  held.release.resolve(); await Promise.all([first, duplicate]);
  expect(await f.count()).toBe(1); expect(f.artifacts.putObject).toHaveBeenCalledTimes(2);
  expect(vi.mocked(logRepairEvent).mock.calls.slice(start).filter(([, job, , fields]) => job === 'session_recovery_quota' && fields?.count === 1)).toEqual([]);
});

it('requires explicit valid queue settings when quotas are enabled', () => {
  expect(() => parseRecoveryQuota(JSON.stringify({ normal: limits.normal, high: limits.high }))).toThrow();
  for (const admission of [{ max_waiting: -1, wait_timeout_ms: 1 }, { max_waiting: 1, wait_timeout_ms: 0 },
    { max_waiting: 1, wait_timeout_ms: 2147483648 }, { max_waiting: 1, wait_timeout_ms: 1, extra: true }])
    expect(() => parseRecoveryQuota(JSON.stringify({ ...limits, admission }))).toThrow();
  expect(parseRecoveryQuota(JSON.stringify({ ...limits, admission: { max_waiting: 0, wait_timeout_ms: 1 } })).admission.max_waiting).toBe(0);
});


it('does not log an admission or capacity rejection when the final duplicate lookup fails', async () => {
  const f = await fixture(); await f.configure({ ...limits, admission: { max_waiting: 0, wait_timeout_ms: 10000 } });
  const held = holdNextArtifact(f), first = f.create(task('active')); await held.entered.promise;
  const failure = new Error('identity lookup unavailable'), original = f.db.query.bind(f.db);
  vi.spyOn(f.db, 'query').mockImplementation(async (sql, params) => {
    if (sql.startsWith('SELECT task_type, config_json') && params?.[0] === 'lookup-failed') throw failure;
    return original(sql, params);
  });
  const start = vi.mocked(logRepairEvent).mock.calls.length;
  try { await expect(f.create(task('lookup-failed'))).rejects.toBe(failure); }
  finally { held.release.resolve(); await first; }
  const events = vi.mocked(logRepairEvent).mock.calls.slice(start).filter(([, , , fields]) => fields?.taskId === 'lookup-failed');
  expect(events).toHaveLength(1);
  expect(events[0]).toEqual(['session-recovery', 'session_recovery_quota', 'admission_failed', expect.objectContaining({ outcome: 'failed' })]);
  expect(events[0][3]).not.toHaveProperty('count');
});
