import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { EvolveRepository } from '@avernet/clawevolve/server/repositories/evolve-repository';
import { SessionRecoveryTaskRepository } from '../../../../repositories/repair/session-recovery-task-repository.js';
import { readRecoveryQuotaUsage } from '../../../../repositories/repair/session-recovery-quota-usage.js';
import { nextRecoveryCheck } from '../schedule.js';
import { RECOVERY_SCHEDULE_KEY, usesRecoverySchedule, readRecoveryScheduleRouting, assertRecoveryScheduleRouting } from '../../../../repositories/repair/session-recovery-schedule-migration.js';
import { SessionRecoveryTaskService } from '../task-service.js';
import { logRepairEvent } from '../../common/logging.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

vi.mock('../../common/logging.js', async importOriginal => ({
  ...await importOriginal<typeof import('../../common/logging.js')>(), logRepairEvent: vi.fn(),
}));
const databases: SqliteDatabase[] = [];
afterEach(async () => { vi.restoreAllMocks(); for (const db of databases.splice(0)) await db.close(); });
function task(id: string, bot = 'bot'): RecoveryStoredTask {
  return { schemaVersion: 'session-recovery-task/v1', taskId: id, level: 'approval', status: 'running', phase: 'assess', version: 1,
    controlPlaneEnvironment: 'pre', teamKey: 'default', quotaPool: 'normal',
    request: { event_id: id, delivery_key: id, diagnosis: 'Original operation failed', tc_fault_label: 'TC.MCP.PERMISSION',
      session_key: 'agent:main:session:original', target: { entity_id: 'owner', bot_id: bot, env: 'prod', engine: 'OC' } },
    observationDeadlineAt: null, ownerDeadlineAt: null, plan: null, judgment: null, evidence: [], timeline: [] };
}
async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:')); databases.push(db);
  await runMigrations(db, 'sqlite');
  const objects = new Map<string, Buffer>();
  const artifacts = { putObject: async (key: string, content: Buffer) => { objects.set(key, Buffer.from(content)); return { etag: null }; },
    getObject: async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: 'application/json' }) };
  const tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), artifacts);
  const route = async (all: boolean, bots: unknown[] = []) => {
    await db.exec('DELETE FROM ce_app_config WHERE config_key = ?', [RECOVERY_SCHEDULE_KEY]);
    await db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
      [RECOVERY_SCHEDULE_KEY, JSON.stringify({ all, bots })]);
  };
  const create = async (value: RecoveryStoredTask) => { await tasks.create(value, value.taskId + '-1'); return value; };
  return { db, tasks, route, create };
}

it('uses exact owner/Bot/environment routing and leaves rollout disabled by default', async () => {
  const f = await fixture(); const target = task('x').request.target;
  expect(usesRecoverySchedule(await readRecoveryScheduleRouting(f.db), target)).toBe(false);
  await f.route(false, [{ entity_id: 'owner', bot_id: 'bot', env: 'prod' }]);
  const route = await readRecoveryScheduleRouting(f.db);
  expect(usesRecoverySchedule(route, target)).toBe(true);
  for (const other of [{ ...target, bot_id: 'Bot' }, { ...target, entity_id: 'other' }, { ...target, env: 'pre' as const }])
    expect(usesRecoverySchedule(route, other)).toBe(false);
});

it('dual-writes atomically and deletes a finished task with no execution instead of retaining history', async () => {
  const f = await fixture(); const value = await f.create(task('done'));
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'held', execution_id: null });
  await f.tasks.update(value.taskId, 1, current => ({ ...current, status: 'completed', version: 2 }));
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  expect((await f.tasks.find(value.taskId))?.status).toBe('completed');
  await f.tasks.update(value.taskId, 2, current => ({ ...current, shared: true, version: 3 }));
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
});

it('rolls Task creation back if the schedule write fails', async () => {
  const f = await fixture();
  vi.spyOn(f.tasks.schedule, 'sync').mockRejectedValue(new Error('projection failed'));
  await expect(f.create(task('rollback'))).rejects.toThrow('projection failed');
  expect(await f.tasks.find('rollback')).toBeNull();
});

it('counts the disjoint old/new sets in one snapshot, sharing pools and Bot limits across control planes', async () => {
  const f = await fixture();
  const migrated = await f.create(task('new'));
  await f.create(task('old', 'legacy'));
  const otherPlane = task('other-plane'); otherPlane.controlPlaneEnvironment = 'prod'; otherPlane.quotaPool = 'high'; await f.create(otherPlane);
  await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'free' WHERE task_id = ?", [migrated.taskId]);
  await f.route(false, [{ entity_id: 'owner', bot_id: 'bot', env: 'prod' }]);
  const route = await readRecoveryScheduleRouting(f.db);
  expect(await readRecoveryQuotaUsage(f.db, migrated.request.target, 'normal', route)).toEqual({ botUsed: 1, poolUsed: 1 });
  expect(await readRecoveryQuotaUsage(f.db, migrated.request.target, 'high', route)).toEqual({ botUsed: 1, poolUsed: 1 });
});

it('does not let capacity backoff postpone an observation or effect window deadline', () => {
  const value = task('timing'); value.status = 'waiting_effect'; value.phase = 'observe';
  value.effectWait = { firstAt: 0, sinceAt: 0, resumes: 0 };
  expect(nextRecoveryCheck(value, 'free', 100_000, { intervalSeconds: 10, windowSeconds: 30, maxResumes: 3 }, 20_000)).toBe(30_000);
  value.status = 'running'; value.observationDeadlineAt = 25_000;
  expect(nextRecoveryCheck(value, 'free', 100_000, null, 20_000)).toBe(25_000);
  value.status = 'waiting_owner'; value.observationDeadlineAt = null;
  expect(nextRecoveryCheck(value, 'free', null, null, 20_000)).toBeNull();
});

it('does not release capacity on an ended execution until the remote job actually exits', async () => {
  const f = await fixture(); const value = task('exit');
  value.execution = { executionId: 'e1', state: 'ended' } as RecoveryStoredTask['execution']; value.executionNo = 1;
  value.status = 'waiting_owner';
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'canceled', 'job')", [value.taskId, 'exec1']);
  const ended = vi.fn(async () => false);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(false);
  expect((await f.tasks.schedule.row(value.taskId))?.capacity_state).toBe('releasing');
  ended.mockResolvedValue(true);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(true);
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'free', next_check_at_ms: null });
});

it('does not release a newer reservation when an old exit check completes late', async () => {
  const f = await fixture(); const value = task('race'); value.status = 'waiting_owner';
  value.execution = { executionId: 'e1', state: 'ended' } as RecoveryStoredTask['execution']; value.executionNo = 1;
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'canceled', 'job')", [value.taskId, 'exec1']);
  expect(await f.tasks.schedule.reconcile(value.taskId, async () => {
    await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'held', execution_id = 'e2', version = version + 1 WHERE task_id = ?", [value.taskId]);
    return true;
  })).toBe(false);
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'held', execution_id: 'e2' });
});

it('keeps a persisted next-round reservation while reconciling its old execution', async () => {
  const f = await fixture(); const value = task('reserved');
  value.execution = { executionId: 'e1', state: 'ended' } as RecoveryStoredTask['execution']; value.executionNo = 1;
  value.effectResumeSlot = { firstExecutionNo: 2 };
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'succeeded')", [value.taskId, 'exec1']);
  expect(await f.tasks.schedule.reconcile(value.taskId, async () => true)).toBe(true);
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'held', execution_id: null, effect_slot_held: 1 });
});

it('queues an existing Owner continuation when full without changing its business state or feedback', async () => {
  const f = await fixture(); const waiting = task('owner-wait'); waiting.status = 'waiting_owner';
  await f.create(waiting);
  await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'free', next_check_at_ms = NULL WHERE task_id = ?", [waiting.taskId]);
  await f.create(task('occupant'));
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    ['session_recovery_quota', JSON.stringify({ normal: { bot: 1, total: 10 }, high: { bot: 1, total: 10 }, admission: { max_waiting: 10, wait_timeout_ms: 1000 } })]);
  await f.route(true);
  const ready = (await f.tasks.update(waiting.taskId, 1, value => ({ ...value, status: 'running', version: 2,
    timeline: [...value.timeline, { event_id: 'owner-confirmed', at_ms: Date.now(), actor: 'owner', kind: 'execution', summary: 'Permission fixed', payload: {} }] })))!;
  const change = (value: RecoveryStoredTask) => ({ ...value, version: value.version + 1,
    execution: { executionId: 'next', state: 'launching' } as RecoveryStoredTask['execution'], executionNo: 1 });
  expect(await f.tasks.reserveExecution(ready, change, 'next')).toBeNull();
  expect(await f.tasks.find(waiting.taskId)).toMatchObject({ status: 'running', version: 2, timeline: ready.timeline });
  const queued = (await f.tasks.schedule.row(waiting.taskId))!;
  expect(queued.capacity_state).toBe('free');
  expect(Number(queued.capacity_retry_at_ms)).toBeGreaterThan(Date.now());
  await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'free' WHERE task_id = 'occupant'");
  await f.db.exec('UPDATE insight_session_recovery_schedule SET capacity_retry_at_ms = 0 WHERE task_id = ?', [waiting.taskId]);
  expect(await f.tasks.reserveExecution(ready, change, 'next')).toMatchObject({ version: 3, execution: { executionId: 'next' } });
  expect(await f.tasks.schedule.row(waiting.taskId)).toMatchObject({ capacity_state: 'held', execution_id: 'next' });
});

it('does not consume an automatic resume attempt or effect slot when no capacity is available', async () => {
  const f = await fixture(); const value = task('effect'); value.status = 'waiting_effect'; value.phase = 'observe';
  value.effectWait = { firstAt: Date.now() - 60_000, sinceAt: Date.now() - 60_000, resumes: 0 };
  await f.create(value);
  await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'free' WHERE task_id = ?", [value.taskId]);
  await f.create(task('occupant'));
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    ['session_recovery_quota', JSON.stringify({ normal: { bot: 1, total: 10 }, high: { bot: 1, total: 10 }, admission: { max_waiting: 10, wait_timeout_ms: 1000 } })]);
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    ['session_recovery_effect_resume_pre', '{"concurrency":2,"intervalSeconds":1}']);
  await f.route(true);
  const config = (await f.tasks.effectResumeConfig('pre'))!;
  expect(await f.tasks.update(value.taskId, 1, current => ({ ...current, version: 2, status: 'running',
    effectWait: { ...current.effectWait!, resumes: 1 }, effectResumeSlot: { firstExecutionNo: 1 } }), { environment: 'pre', config })).toBeNull();
  expect(await f.tasks.find(value.taskId)).toMatchObject({ status: 'waiting_effect', version: 1, effectWait: { resumes: 0 } });
  expect((await f.tasks.schedule.row(value.taskId))?.effect_slot_held).toBe(0);
});

it('uses the due index and never scans Task JSON after full cutover', async () => {
  const f = await fixture(); await f.create(task('due'));
  const dormant = task('dormant'); dormant.status = 'waiting_owner'; await f.create(dormant);
  await f.db.exec("UPDATE insight_session_recovery_schedule SET capacity_state = 'free', next_check_at_ms = NULL WHERE task_id = 'dormant'");
  await f.route(true);
  const queries = vi.spyOn(f.db, 'query');
  const scan = await f.tasks.openMaintenance('pre', async () => true, () => {}, { available: true, config: null });
  expect((await scan.next()).map(value => value.taskId)).toEqual(['due']);
  expect(await scan.next()).toEqual([]);
  const due = queries.mock.calls.find(([sql]) => sql.includes('next_check_at_ms <= ?'))!;
  const plan = await f.db.query<{ detail: string }>('EXPLAIN QUERY PLAN ' + due[0], due[1]);
  expect(plan.some(row => row.detail.includes('idx_repair_schedule_type_due'))).toBe(true);
  expect(plan.some(row => row.detail.includes('TEMP B-TREE'))).toBe(false);
  expect(queries.mock.calls.filter(([sql]) => sql.includes('FROM ce_tasks')).every(([sql]) => sql.includes('task_id = ?'))).toBe(true);
});

it('rejects a route switch between counting and the reservation commit', async () => {
  const f = await fixture(); const value = await f.create(task('switch'));
  const stale = await readRecoveryScheduleRouting(f.db);
  await f.route(true);
  await expect(f.db.transaction(tx => assertRecoveryScheduleRouting(stale, tx, true))).rejects.toMatchObject({ code: 'recovery_schedule_conflict' });
  expect(await f.tasks.find(value.taskId)).toMatchObject({ version: 1 });
});

it('retains capacity through the bounded retry after the previous AIS exits', async () => {
  const f = await fixture(); const value = task('retry');
  value.execution = { executionId: 'e1', state: 'ended', jobId: 'job' } as RecoveryStoredTask['execution']; value.executionNo = 1;
  value.executionRetry = { executionId: 'e1', retryAt: Date.now() + 20_000, failures: 1 };
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', 'job')", [value.taskId, 'retry-AIS-1']);
  expect(await f.tasks.schedule.reconcile(value.taskId, async () => true)).toBe(true);
  expect((await f.tasks.schedule.row(value.taskId))?.capacity_state).toBe('held');
});

it('keeps synthetic lease failures occupied when the remote execution is not confirmed ended', async () => {
  const f = await fixture(); const value = task('expired'); value.status = 'waiting_owner';
  value.execution = { executionId: 'e1', state: 'ended', jobId: 'job' } as RecoveryStoredTask['execution']; value.executionNo = 1;
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id, error_code) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', 'job', 'AGENT_LEASE_EXPIRED')", [value.taskId, 'expired-AIS-1']);
  const ended = vi.fn(async () => false);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(false);
  expect(ended).toHaveBeenCalledWith('job');
  expect((await f.tasks.schedule.row(value.taskId))?.capacity_state).toBe('releasing');
});

it.each(['not_sent', 'unknown'] as const)('distinguishes a dispatch %s from a missing remote receipt', async dispatchState => {
  const f = await fixture(); const value = task('dispatch');
  value.execution = { executionId: 'e1', state: 'ended', jobId: null, dispatchState } as RecoveryStoredTask['execution']; value.executionNo = 1;
  await f.create(value);
  await f.tasks.update(value.taskId, 1, current => ({ ...current, version: 2, status: 'failed' }));
  const ended = vi.fn(async () => true);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(dispatchState === 'not_sent');
  expect(ended).not.toHaveBeenCalled();
  if (dispatchState === 'not_sent') expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  else expect((await f.tasks.schedule.row(value.taskId))?.capacity_state).toBe('releasing');
});

it.each([
  { reason: 'ticket still valid', invalidatedAt: null },
  { reason: 'active execution', state: 'running' },
  { reason: 'known execution job', jobId: 'job' },
  { reason: 'known Step job', stepJob: 'job' },
  { reason: 'different execution', stepExecution: 'e2' },
  { reason: 'other failure', code: 'AGENT_LEASE_EXPIRED' },
] as const)('does not waive the exit check for $reason', async scenario => {
  const f = await fixture();
  await f.route(true);
  const value = task('dispatch-guard');
  const { invalidatedAt, state, jobId, stepJob, stepExecution, code } = {
    invalidatedAt: 10, state: 'ended', jobId: null, stepJob: null, stepExecution: 'e1', code: 'AIS_DISPATCH_FAILED', ...scenario,
  };
  value.executionNo = 1;
  value.execution = { executionId: 'e1', dispatchState: 'unknown', state, invalidatedAt, jobId } as RecoveryStoredTask['execution'];
  value.executionRetry = { executionId: 'e1', retryAt: Date.now() - 1, failures: 1 };
  await f.create(value);
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id, error_code, ext_json) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', ?, ?, ?)",
    [value.taskId, 'dispatch-guard-AIS-1', stepJob, code, JSON.stringify({ executionId: stepExecution })]);
  const ended = vi.fn(async () => false);
  expect(await f.tasks.reconcileExecution(value.taskId, ended)).toBe(false);
  expect(ended.mock.calls).toEqual(stepJob ? [[stepJob]] : []);
});

it.each([true, false])('retains exit evidence across generations when the first Step exists=%s', async registered => {
  const f = await fixture(); const value = task('generations');
  value.execution = { executionId: 'e1', state: 'ended', jobId: null, dispatchState: 'not_sent' } as RecoveryStoredTask['execution'];
  value.executionNo = 1;
  value.executionRetry = { executionId: 'e1', retryAt: Date.now() - 1, failures: 1 };
  await f.create(value);
  if (registered) await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, error_code, ext_json) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', 'AIS_DISPATCH_FAILED', ?)",
    [value.taskId, 'generations-AIS-1', JSON.stringify({ executionId: 'e1' })]);
  const ended = vi.fn(async () => false);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(true);
  await f.route(true);
  const next = (await f.tasks.reserveExecution(value, current => ({ ...current, version: 2, executionNo: 2, executionRetry: undefined,
    execution: { executionId: 'e2', state: 'running', jobId: 'job2', dispatchState: 'submitted' } as RecoveryStoredTask['execution'] }), 'e2'))!;
  expect(next.execution?.executionId).toBe('e2');
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id, ext_json) VALUES (?, ?, -2, 'agent_execution', 'recovery', 'failed', 'job2', ?)",
    [value.taskId, 'generations-AIS-2', JSON.stringify({ executionId: 'e2' })]);
  await f.tasks.update(value.taskId, 2, current => ({ ...current, version: 3, status: 'waiting_owner',
    execution: { ...current.execution!, state: 'ended' } }));
  ended.mockResolvedValue(true);
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(true);
  expect(ended.mock.calls).toEqual([['job2']]);
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ capacity_state: 'free', next_check_at_ms: null });
  // The provider can forget old jobs; the confirmed per-execution evidence remains authoritative.
  ended.mockClear(); ended.mockResolvedValue(false);
  const ready = (await f.tasks.update(value.taskId, 3, current => ({ ...current, version: 4, status: 'running' })))!;
  expect(await f.tasks.schedule.reconcile(value.taskId, ended)).toBe(true);
  expect(ended).not.toHaveBeenCalled();
  expect(await f.tasks.reserveExecution(ready, current => ({ ...current, version: 5, executionNo: 3,
    execution: { executionId: 'e3', state: 'dispatching', dispatchState: 'not_sent' } as RecoveryStoredTask['execution'] }), 'e3'))
    .toMatchObject({ execution: { executionId: 'e3' } });
});

it('gives the gray due queue its own budget after a slow legacy pass', async () => {
  const f = await fixture(); await f.create(task('gray')); await f.create(task('legacy', 'other'));
  await f.route(false, [{ entity_id: 'owner', bot_id: 'bot', env: 'prod' }]);
  const now = Date.now(); const clock = vi.spyOn(Date, 'now').mockReturnValue(now);
  const scan = await f.tasks.openMaintenance('pre', async () => true, () => {}, { available: true, config: null });
  expect((await scan.next()).map(value => value.taskId)).toEqual(['legacy']);
  clock.mockReturnValue(now + 70_000);
  expect((await scan.next()).map(value => value.taskId)).toEqual(['gray']);
  expect(await scan.next()).toEqual([]);
});

it('allows terminal cleanup with an effect slot even when the effect policy is invalid', async () => {
  const f = await fixture(); const value = task('stop-invalid-policy');
  value.effectResumeSlot = { firstExecutionNo: 1, lastExecutionNo: 1 };
  value.executionNo = 1;
  value.execution = { executionId: 'e1', state: 'running' } as RecoveryStoredTask['execution'];
  await f.create(value);
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    ['session_recovery_effect_resume_pre', '{invalid']);
  const stopped = await f.tasks.update(value.taskId, 1, current => ({ ...current, status: 'canceled', version: 2 }));
  expect(stopped?.status).toBe('canceled');
  expect((await f.tasks.find(value.taskId))?.status).toBe('canceled');
  expect(await f.tasks.schedule.row(value.taskId)).toMatchObject({ effect_slot_held: 1 });
  expect(Number((await f.tasks.schedule.row(value.taskId))?.next_check_at_ms)).toBeGreaterThan(0);
});


it.each(['effect', 'quota'] as const)('keeps terminal exit and slot cleanup running with invalid %s configuration', async kind => {
  const now = Date.now(); const clock = vi.spyOn(Date, 'now').mockReturnValue(now);
  const f = await fixture();
  const waiting = task('a-waiting'); waiting.status = 'waiting_effect'; waiting.phase = 'observe';
  waiting.effectWait = { firstAt: Date.now() - 60_000, sinceAt: Date.now() - 60_000, resumes: 0 };
  await f.create(waiting);
  const value = task('z-terminal'); value.executionNo = 1; value.effectResumeSlot = { firstExecutionNo: 1, lastExecutionNo: 1 };
  value.execution = { executionId: 'e1', state: 'ended', jobId: 'job' } as RecoveryStoredTask['execution'];
  await f.create(value);
  await f.tasks.update(value.taskId, 1, current => ({ ...current, version: 2, status: 'canceled' }));
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', 'job')", [value.taskId, value.taskId + '-AIS-1']);
  await f.route(true);
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
    [kind === 'effect' ? 'session_recovery_effect_resume_pre' : 'session_recovery_quota', '{invalid']);
  await f.db.exec('UPDATE insight_session_recovery_schedule SET next_check_at_ms = 0');
  const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(), effectResumeJobEnded: vi.fn(async () => true) };
  const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks, agent,
    notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 60_000 });
  await service.maintenance();
  clock.mockReturnValue(now + 120_000);
  await service.maintenance();
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  expect(await f.tasks.find(value.taskId)).toMatchObject({ status: 'canceled' });
  expect((await f.tasks.find(value.taskId))?.effectResumeSlot).toBeUndefined();
  expect(agent.start).not.toHaveBeenCalled();
  expect(vi.mocked(logRepairEvent).mock.calls.some(([, , event]) => event === (kind === 'effect' ? 'effect_resume_config_unavailable' : 'quota_config_unavailable'))).toBe(true);
  if (kind === 'quota') await expect(f.create(task('must-reject'))).rejects.toMatchObject({ code: 'recovery_quota_configuration_invalid' });
});

it('preserves legacy maintenance when quota configuration is invalid and routing is off', async () => {
  const f = await fixture(); await f.create(task('legacy-maintenance'));
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)', ['session_recovery_quota', '{invalid']);
  const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn() };
  await new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks, agent,
    notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 60_000 }).maintenance();
  expect(agent.start).toHaveBeenCalledOnce();
});


it('cleans up terminal tasks in the same round despite a backlog of policy-dependent failures', async () => {
  const f = await fixture();
  for (let i = 0; i < 101; i++) {
    const waiting = task(`a-${String(i).padStart(3, '0')}`);
    waiting.status = 'waiting_effect'; waiting.phase = 'observe';
    waiting.effectWait = { firstAt: 0, sinceAt: 0, resumes: 0 };
    await f.create(waiting);
  }
  const value = task('z-cleanup'); value.executionNo = 1;
  value.execution = { executionId: 'e1', state: 'ended', jobId: 'ended-job' } as RecoveryStoredTask['execution'];
  await f.create(value);
  await f.tasks.update(value.taskId, 1, current => ({ ...current, version: 2, status: 'canceled' }));
  await f.db.exec("INSERT INTO ce_steps (task_id, step_id, step_no, step_type, command, status, bot_run_id) VALUES (?, ?, -1, 'agent_execution', 'recovery', 'failed', 'ended-job')", [value.taskId, value.taskId + '-AIS-1']);
  await f.route(true);
  await f.db.exec('INSERT INTO ce_app_config (config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)', ['session_recovery_effect_resume_pre', '{invalid']);
  await f.db.exec('UPDATE insight_session_recovery_schedule SET next_check_at_ms = 0');
  const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(), effectResumeJobEnded: vi.fn(async () => true) };
  const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks: f.tasks, agent,
    notifier: { notify: vi.fn() }, reporter: { report: vi.fn() }, observationMs: 60_000 });
  await service.maintenance();
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  await service.maintenance();
  expect(await f.tasks.schedule.row(value.taskId)).toBeUndefined();
  expect(await f.tasks.find('a-000')).toMatchObject({ status: 'waiting_effect', effectWait: { resumes: 0 } });
  expect(agent.start).not.toHaveBeenCalled();
});
