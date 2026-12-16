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

async function botTeam(f: Awaited<ReturnType<typeof fixture>>, bot = 'bot', owner = 'owner', entity = owner, env = 'prod', team = '97') {
  await f.db.exec('CREATE TABLE IF NOT EXISTS ac_bots (bot_id TEXT, owner_id TEXT, entity_id TEXT, env TEXT, is_delete INTEGER)');
  await f.db.exec('INSERT INTO ac_bots VALUES (?, ?, ?, ?, 0)', [bot, owner, entity, env]);
  await f.db.exec(`INSERT INTO ce_bot_diagnosis_recovery_config
    (bot_id, entity_id, env, diagnosis_enabled, recovery_enabled, config_json, version, updated_by)
    VALUES (?, ?, ?, 1, 1, ?, 1, 'test')`, [bot, entity, env, JSON.stringify({ team_key: team })]);
  await f.db.exec(`INSERT OR REPLACE INTO ce_app_config (config_key, config_json, enabled, version)
    VALUES ('session_recovery_teams', ?, 1, 1)`, [JSON.stringify({ teams: { '97': { high_protection: true }, default: {} } })]);
}

it('resolves a legacy task from its current trusted Bot team without rewriting it', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool; delete old.teamKey;
  await f.create(old); await botTeam(f);
  const before = await f.db.query('SELECT config_json FROM ce_tasks WHERE task_id = ?', [old.taskId]);
  await f.configure();
  await expect(f.create(task('new', 'high'))).resolves.toBeUndefined();
  expect(await f.count()).toBe(2);
  expect(await f.db.query('SELECT config_json FROM ce_tasks WHERE task_id = ?', [old.taskId])).toEqual(before);
});

it('counts legacy tasks in their resolved pool and never borrows the other pool', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool;
  await f.create(old); await botTeam(f);
  await f.configure({ normal: { bot: 10, total: 1 }, high: { bot: 10, total: 1 } });
  await expect(f.create(task('high-full', 'high', 'other'))).rejects.toMatchObject({ status: 429, reason: 'pool_full' });
  await expect(f.create(task('normal-free', 'normal', 'other'))).resolves.toBeUndefined();
});

it('counts the same Bot across frozen and legacy assignments', async () => {
  const f = await fixture(); await f.create(task('frozen-normal'));
  const old = task('legacy'); delete old.quotaPool; await f.create(old); await botTeam(f);
  await f.configure();
  await expect(f.create(task('third', 'high'))).rejects.toMatchObject({ status: 429, reason: 'bot_full' });
});

it('resolves service directory entities and separates default Bots by Owner and target environment', async () => {
  const f = await fixture();
  await botTeam(f, 'default', 'owner', 'service-entity');
  await botTeam(f, 'default', 'other-owner', 'other-owner', 'prod', 'default');
  await botTeam(f, 'default', 'owner', 'pre-entity', 'pre', 'default');
  const one = task('legacy-service', undefined, 'default'); delete one.quotaPool;
  const two = task('legacy-other-owner', undefined, 'default'); delete two.quotaPool; two.request.target.entity_id = 'other-owner';
  const pre = task('legacy-pre', undefined, 'default'); delete pre.quotaPool; pre.request.target.env = 'pre';
  for (const value of [one, two, pre]) await f.create(value);
  await f.configure({ normal: { bot: 10, total: 2 }, high: { bot: 10, total: 2 } });
  await expect(f.create(task('normal-full', 'normal', 'different'))).rejects.toMatchObject({ reason: 'pool_full' });
  await expect(f.create(task('high-free', 'high', 'different'))).resolves.toBeUndefined();
});

it('keeps exact identity when a case-insensitive index returns a differently cased Bot', async () => {
  const f = await fixture();
  await f.db.exec('CREATE TABLE ac_bots (bot_id TEXT COLLATE NOCASE, owner_id TEXT COLLATE NOCASE, entity_id TEXT, env TEXT COLLATE NOCASE, is_delete INTEGER)');
  await botTeam(f, 'BOT'); const old = task('legacy'); delete old.quotaPool; await f.create(old);
  await f.configure({ normal: { bot: 10, total: 1 }, high: limits.high });
  await expect(f.create(task('normal-full', 'normal', 'other'))).rejects.toMatchObject({ reason: 'pool_full' });
});

it('rechecks current legacy Bot teams without moving already frozen task assignments', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool; await f.create(old); await botTeam(f);
  await f.configure({ normal: { bot: 10, total: 1 }, high: { bot: 10, total: 1 } });
  await expect(f.create(task('high-full', 'high', 'other'))).rejects.toMatchObject({ reason: 'pool_full' });
  await f.db.exec(`UPDATE ce_bot_diagnosis_recovery_config SET config_json = ?`, [JSON.stringify({ team_key: 'default' })]);
  await expect(f.create(task('normal-full', 'normal', 'other'))).rejects.toMatchObject({ reason: 'pool_full' });
  await expect(f.create(task('now-high-free', 'high', 'other'))).resolves.toBeUndefined();
});

it('preserves frozen pools even when current team configuration is unavailable', async () => {
  const f = await fixture(); await f.create(task('frozen')); await f.configure();
  const query = vi.spyOn(f.db, 'query');
  await expect(f.create(task('other', 'normal', 'other'))).resolves.toBeUndefined();
  expect(query.mock.calls.some(([sql]) => sql.includes('ac_bots') || sql.includes('ce_bot_diagnosis_recovery_config'))).toBe(false);
});

it('uses the existing legacy team roster only when new Bot team configuration is absent', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool; await f.create(old);
  await botTeam(f); await f.db.exec('DELETE FROM ce_bot_diagnosis_recovery_config');
  await f.db.exec(`INSERT INTO ce_app_config (config_key, config_json, enabled, version)
    VALUES ('session_recovery_handbooks', ?, 1, 1)`, [JSON.stringify({ bot_teams: [
      { env: 'prod', bot_id: 'bot', owner_id: 'owner', team_key: '97' }], team_routes: { '97': {} } })]);
  await f.configure({ normal: { bot: 10, total: 1 }, high: { bot: 10, total: 1 } });
  await expect(f.create(task('high-full', 'high', 'other'))).rejects.toMatchObject({ reason: 'pool_full' });
  await expect(f.create(task('normal-free', 'normal', 'other'))).resolves.toBeUndefined();
});

it('uses the built-in default team for an unconfigured legacy Bot', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool; await f.create(old);
  await f.db.exec('CREATE TABLE ac_bots (bot_id TEXT, owner_id TEXT, entity_id TEXT, env TEXT, is_delete INTEGER)');
  await f.configure({ normal: { bot: 10, total: 1 }, high: limits.high });
  await expect(f.create(task('normal-full', 'normal', 'other'))).rejects.toMatchObject({ reason: 'pool_full' });
});

it('treats an explicit JSON null as an absent legacy pool', async () => {
  const f = await fixture(); await f.create(task('legacy'));
  await f.db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.quotaPool', NULL) WHERE task_id = 'legacy'");
  await botTeam(f); await f.configure();
  await expect(f.create(task('high-free', 'high'))).resolves.toBeUndefined();
});

it('does not reinterpret an invalid frozen pool as a legacy task', async () => {
  const f = await fixture(); await f.create(task('invalid-pool'));
  await f.db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.quotaPool', 'unknown') WHERE task_id = 'invalid-pool'");
  await f.configure(); const query = vi.spyOn(f.db, 'query');
  await expect(f.create(task('new'))).rejects.toMatchObject({ code: 'recovery_quota_pool_unclassified' });
  expect(query.mock.calls.some(([sql]) => sql.includes('ac_bots'))).toBe(false);
});

it('propagates legacy team reads and invalid policy instead of silently assigning normal', async () => {
  const f = await fixture(); const old = task('legacy'); delete old.quotaPool; await f.create(old);
  await botTeam(f); await f.configure();
  await f.db.exec(`UPDATE ce_app_config SET config_json = ? WHERE config_key = 'session_recovery_teams'`,
    [JSON.stringify({ teams: { '97': { high_protection: 'true' } } })]);
  await expect(f.create(task('invalid-policy'))).rejects.toMatchObject({ code: 'recovery_configuration_invalid' });
  const original = f.db.query.bind(f.db), unavailable = new Error('Bot configuration unavailable');
  vi.spyOn(f.db, 'query').mockImplementation((sql, params) => sql.includes('ac_bots') ? Promise.reject(unavailable) : original(sql, params));
  await expect(f.create(task('unavailable'))).rejects.toBe(unavailable);
  expect(await f.count()).toBe(1); expect(f.artifacts.putObject).toHaveBeenCalledTimes(2);
});

it('batches distinct legacy Bots and reads each shared policy once per check', async () => {
  const f = await fixture();
  for (let i = 0; i < 101; i++) {
    const bot = 'legacy-' + i, old = task(bot, 'normal', bot); delete old.quotaPool;
    await f.create(old); await botTeam(f, bot);
  }
  await f.configure({ normal: { bot: 9999, total: 9999 }, high: { bot: 9999, total: 101 } });
  const query = vi.spyOn(f.db, 'query');
  await expect(f.create(task('full', 'high', 'new-bot'))).rejects.toMatchObject({ reason: 'pool_full' });
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM ac_bots'))).toHaveLength(2);
  expect(query.mock.calls.filter(([sql]) => sql.includes('FROM ce_bot_diagnosis_recovery_config'))).toHaveLength(2);
  for (const key of ['session_recovery_teams', 'session_recovery_handbooks'])
    expect(query.mock.calls.filter(([sql, params]) => sql.includes('FROM ce_app_config') && params?.[0] === key)).toHaveLength(1);
  expect(await f.count()).toBe(101);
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

it('counts only self-healing reservations on a shared schedule', async () => {
  const f = await fixture();
  await f.configure({ normal: { bot: 1, total: 1 }, high: limits.high });
  await f.db.exec("INSERT INTO insight_session_recovery_schedule(task_id,task_type,owner_id,bot_id,target_env,control_plane_env,quota_pool,capacity_state) VALUES ('other','runtime_repair','owner','bot','prod','pre',NULL,'held')");
  await f.db.exec("INSERT INTO ce_app_config(config_key,config_json,enabled,version) VALUES ('session_recovery_schedule',?,1,1)",[JSON.stringify({all:true,bots:[]})]);
  await f.create(task('diagnosis'));
  await expect(f.create(task('diagnosis-b'))).rejects.toMatchObject({ status: 429 });
  expect(await f.count()).toBe(1);
});

import { SessionRecoveryAdmissionRepository } from '../../../../repositories/repair/session-recovery-admission-repository.js';
import { RecoveryCreationQueue } from '../creation-queue.js';
it('rechecks the final slot inside the committing transaction across independent creation queues',async()=>{
  const f=await fixture(); await f.configure();
  const release=deferred(); let waiting=0;
  const prepare=async()=>{if(++waiting===2) release.resolve();await release.promise};
  const results=await Promise.allSettled([f.db,f.other].map(async(db,i)=>{
    await db.exec('PRAGMA busy_timeout=0');
    const store=new SessionRecoveryAdmissionRepository(db,new RecoveryCreationQueue());
    const value=task('independent-'+i);
    return store.create(value,async tx=>{
      await tx.exec("INSERT INTO ce_tasks(task_id,task_type,user_id,bot_id,status,config_json,task_name,created_by) VALUES(?, 'session_recovery','owner','bot','running',?,'test','test')",[value.taskId,JSON.stringify(value)]);
    },prepare);
  }));
  expect(results.filter(item=>item.status==='fulfilled')).toHaveLength(1);
  expect(results.find(item=>item.status==='rejected')).toMatchObject({reason:{status:429,reason:"bot_full"}});
  expect(await f.count()).toBe(1);
});

function reserve(f: Awaited<ReturnType<typeof fixture>>, value: RecoveryStoredTask) {
  return f.tasks.reserveExecution(value, current => ({ ...current, version: current.version + 1,
    timeline: [...current.timeline, { event_id: 'start', at_ms: Date.now(), actor: 'service', kind: 'execution', summary: '启动执行', payload: {} }],
    execution: { executionId: 'exec', state: 'launching' } as RecoveryStoredTask['execution'], executionNo: 1 }), 'exec');
}
it.each(['held', 'free'] as const)('admits another Bot while %s reservation is blocked on OSS reads and writes', async state => {
  const f = await fixture();
  await f.configure({ ...limits, admission: { max_waiting: 0, wait_timeout_ms: 1000 } });
  await f.other.exec('PRAGMA busy_timeout=0');
  await f.db.exec("INSERT INTO ce_app_config(config_key,config_json,enabled,version) VALUES ('session_recovery_schedule',?,1,1)",
    [JSON.stringify({all:true,bots:[]})]);
  const value = task('slow');
  await f.create(value);
  await f.db.exec('UPDATE insight_session_recovery_schedule SET capacity_state=? WHERE task_id=?',[state,value.taskId]);
  const entered = deferred(), release = deferred(), read = f.artifacts.getObject.getMockImplementation()!;
  f.artifacts.getObject.mockImplementationOnce(async key => { entered.resolve(); await release.promise; return read(key); });
  const pending = reserve(f, value);
  await entered.promise;
  const write = holdNextArtifact(f);
  try {
    // Release the read, then pause the phase report upload. No capacity transaction may span either wait.
    await f.other.exec("UPDATE ce_app_config SET version=version+1 WHERE config_key='session_recovery_quota'");
    release.resolve();
    await write.entered.promise;
    await f.create(task('other', 'normal', 'other-bot'), f.worker);
    expect(await f.count()).toBe(2);
  } finally {
    release.resolve(); write.release.resolve();
    expect(await pending).toMatchObject({ version: 2, execution: { executionId: 'exec' } });
  }
});
it('does not overwrite a newer unversioned phase audit while preparing a reservation', async () => {
  const f = await fixture();
  await f.configure();
  await f.other.exec('PRAGMA busy_timeout=0');
  await f.db.exec("INSERT INTO ce_app_config(config_key,config_json,enabled,version) VALUES ('session_recovery_schedule',?,1,1)",
    [JSON.stringify({all:true,bots:[]})]);
  const value = task('audit');
  await f.create(value);
  const write = holdNextArtifact(f);
  const pending = reserve(f, value);
  await write.entered.promise;
  try {
    await f.worker.appendNotification(value.taskId, { kind:'notification', event_id:'notice', actor:'service', at_ms:Date.now(), summary:'已通知', payload:{} });
  } finally { write.release.resolve(); await pending; }
  expect(await pending).toBeNull();
  const current = await f.tasks.find(value.taskId);
  expect(current?.version).toBe(1);
  expect(current?.timeline.map(event => event.event_id)).toEqual(['notice']);
});

it('avoids the global quota transaction for a held reservation and revalidates the local slot', async () => {
  const f = await fixture();
  await f.configure();
  await f.db.exec("INSERT INTO ce_app_config(config_key,config_json,enabled,version) VALUES ('session_recovery_schedule',?,1,1)",
    [JSON.stringify({all:true,bots:[]})]);
  const value = task('existing');
  await f.create(value);
  const query = vi.spyOn(SqliteDatabase.prototype, 'query');
  expect(await reserve(f,value)).toMatchObject({ version: 2 });
  const reads = query.mock.calls.filter(([sql,args])=>sql.includes('FROM ce_app_config') && args?.[0] === SESSION_RECOVERY_QUOTA_KEY);
  expect(reads).toHaveLength(1); // Queue configuration only.
});

it('does not claim a released slot from a stale held snapshot', async () => {
  const f = await fixture();
  await f.configure();
  await f.db.exec("INSERT INTO ce_app_config(config_key,config_json,enabled,version) VALUES ('session_recovery_schedule',?,1,1)",
    [JSON.stringify({all:true,bots:[]})]);
  const value = task('released');
  await f.create(value);
  const query = f.db.query.bind(f.db);
  vi.spyOn(f.db, 'query').mockImplementation(async (sql, args) => {
    const result = await query(sql,args);
    if (sql.startsWith('SELECT * FROM insight_session_recovery_schedule WHERE task_id')) {
      await f.other.exec("UPDATE insight_session_recovery_schedule SET capacity_state='free' WHERE task_id=?", [value.taskId]);
    }
    return result;
  });
  expect(await reserve(f,value)).toBeNull();
  expect((await f.worker.find(value.taskId))?.version).toBe(1);
  expect((await f.worker.schedule.row(value.taskId))?.capacity_state).toBe('free');
});
