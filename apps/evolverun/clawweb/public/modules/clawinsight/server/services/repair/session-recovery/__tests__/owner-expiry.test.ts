import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { EvolveRepository } from '@avernet/clawevolve/server/repositories/evolve-repository';
import { SessionRecoveryTaskRepository } from '../../../../repositories/repair/session-recovery-task-repository.js';
import { SessionRecoveryTaskService } from '../task-service.js';
import { RecoveryOwnerCards } from '../owner-cards.js';
import { SessionRecoveryNotifier } from '../notification.js';
import { expireOwnerWait } from '../owner-expiry.js';
import { nextRecoveryMaintenance } from '../schedule.js';
import { RECOVERY_OWNER_WAIT_MS } from '../owner-wait.js';
import type { RecoveryStoredTask } from '../task-contracts.js';

const databases: SqliteDatabase[] = [];
afterEach(async () => { vi.restoreAllMocks(); for (const db of databases.splice(0)) await db.close(); });
const actor = { userId: 'owner', isAdmin: false };
function waiting(id = 'waiting'): RecoveryStoredTask {
  const deadline = Date.now() - 1;
  return { schemaVersion: 'session-recovery-task/v1', taskId: id, level: 'approval', status: 'waiting_owner', phase: 'assess', version: 1,
    controlPlaneEnvironment: 'pre', teamKey: 'default', quotaPool: 'normal', request: { event_id: id, delivery_key: id,
      diagnosis: 'Original read requires permission', tc_fault_label: null, session_key: 'original',
      target: { entity_id: 'owner', bot_id: 'bot', env: 'prod', engine: 'OC' } }, observationDeadlineAt: null,
    ownerDeadlineAt: deadline, ownerRequest: { requestId: 'request', revision: 1, status: 'pending', reason: 'permission', resumePhase: 'assess',
      createdAtMs: deadline - RECOVERY_OWNER_WAIT_MS, summary: 'Permission needed', instructions: 'Grant read permission', evidence_ids: [] },
    plan: null, judgment: { effect: 'unknown', delivery: 'unconfirmed', response: 'unknown', summary: 'Waiting', evidence_ids: [] }, evidence: [], timeline: [] };
}
async function fixture(now = Date.now) {
  const db = new SqliteDatabase(new Database(':memory:')); databases.push(db); await runMigrations(db, 'sqlite');
  const objects = new Map<string, Buffer>();
  const artifacts = { putObject: vi.fn(async (key: string, content: Buffer) => { objects.set(key, Buffer.from(content)); return { etag: null }; }),
    getObject: vi.fn(async (key: string) => ({ content: objects.get(key)!, etag: null, contentType: 'application/json' })) };
  const tasks = new SessionRecoveryTaskRepository(db, new EvolveRepository(db), artifacts);
  const route = async (all: boolean, bots: unknown[] = []) => {
    await db.exec('DELETE FROM ce_app_config WHERE config_key = ?', ['session_recovery_schedule']);
    await db.exec('INSERT INTO ce_app_config(config_key, config_json, enabled, version) VALUES (?, ?, 1, 1)',
      ['session_recovery_schedule', JSON.stringify({ all, bots })]);
  };
  const create = async (task: RecoveryStoredTask) => { await tasks.create(task, task.taskId + '-1'); return task; };
  const agent = { start: vi.fn(), release: vi.fn(), terminate: vi.fn(), listExecutions: vi.fn(async () => []), effectResumeJobEnded: vi.fn(async () => false) };
  const notifier = { notify: vi.fn(), notifyOwnerRequestExpired: vi.fn(async () => true) };
  const service = new SessionRecoveryTaskService({ controlPlaneEnvironment: 'pre', tasks, agent, notifier,
    reporter: { report: vi.fn() }, observationMs: 60_000, now });
  return { db, tasks, route, create, agent, notifier, service, artifacts };
}
function delivered(task: RecoveryStoredTask) {
  task.timeline.push({ event_id: 'card-create', at_ms: task.ownerRequest!.createdAtMs, kind: 'notification', actor: 'service', summary: 'Sending card',
    payload: { channel: 'owner_card', operation: 'create', state: 'sending', owner_request_id: 'request' } });
  return task;
}

it('commits permission expiry before rejecting a late callback and preserves its recovery judgment', async () => {
  const f = await fixture(); await f.route(true); await f.create(waiting());
  await expect(f.service.confirmOwner('waiting', 'request', actor)).rejects.toMatchObject({ status: 409, code: 'recovery_owner_wait_expired' });
  expect(await f.tasks.find('waiting')).toMatchObject({ status: 'canceled', completionReason: 'owner_timeout', ownerRequest: { status: 'expired' }, judgment: { effect: 'unknown' } });
  expect(f.agent.start).not.toHaveBeenCalled(); expect(f.agent.terminate).toHaveBeenCalledOnce();
  await expect(f.service.confirmOwner('waiting', 'request', actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });
  expect((await f.tasks.find('waiting'))!.timeline.filter(item => item.kind === 'termination')).toHaveLength(1);
});

it.each(['off', 'other_bot', 'wrong_environment'])('keeps legacy Owner feedback valid when routing is %s', async mode => {
  const f = await fixture();
  await f.route(false, mode === 'off' ? [] : [{ entity_id: 'owner', bot_id: mode === 'other_bot' ? 'other' : 'bot', env: 'pre' }]);
  await f.create(waiting()); await f.service.confirmOwner('waiting', 'request', actor);
  expect(await f.tasks.find('waiting')).toMatchObject({ status: 'running', ownerRequest: { status: 'confirmed' }, ownerDeadlineAt: null });
});

it('fails closed for an unbackfilled routed wait instead of accepting or inventing a deadline', async () => {
  const f = await fixture(); await f.route(true); const task = waiting(); task.ownerDeadlineAt = null; await f.create(task);
  await expect(f.service.confirmOwner(task.taskId, 'request', actor)).rejects.toMatchObject({ code: 'recovery_schedule_unavailable' });
  expect(await f.tasks.find(task.taskId)).toMatchObject({ version: 1, status: 'waiting_owner', ownerDeadlineAt: null });
});

it('expires at the exact deadline and never expires a confirmed receipt or a newer request prematurely', () => {
  const task = waiting(); task.ownerDeadlineAt = 1000;
  expect(expireOwnerWait(task, 999, true)).toBeUndefined();
  expect(expireOwnerWait(task, 1000, true)).toMatchObject({ status: 'canceled', ownerRequest: { status: 'expired' } });
  expect(expireOwnerWait({ ...task, status: 'running', ownerRequest: { ...task.ownerRequest!, status: 'confirmed' } }, 2000, true)).toBeUndefined();
  expect(expireOwnerWait({ ...task, ownerDeadlineAt: 3000 }, 2000, true)).toBeUndefined();
});

it('expires plan approval without changing an earlier confirmed permission receipt', async () => {
  const f = await fixture(); await f.route(true); const task = waiting('plan'); task.phase = 'apply'; task.ownerRequest!.status = 'confirmed';
  task.plan = { digest: 'digest', approvedAt: null, summary: 'Fix', basis: 'Confirmed fault', scope: 'Local', verification: 'Read succeeds', actions: [], owner_cooperation: [] };
  await f.create(task);
  await expect(f.service.decide(task.taskId, 'digest', true, actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });
  expect(await f.tasks.find(task.taskId)).toMatchObject({ status: 'canceled', completionReason: 'owner_timeout', ownerRequest: { status: 'confirmed' }, plan: { approvedAt: null } });
  expect(f.agent.start).not.toHaveBeenCalled(); expect(f.notifier.notifyOwnerRequestExpired).not.toHaveBeenCalled();
});

it('acknowledges the original permission confirmation after its subsequent plan expires', async () => {
  let now = Date.now();
  const f = await fixture(() => now); await f.route(true);
  const task = waiting('plan-replay'); task.ownerDeadlineAt = Date.now() + RECOVERY_OWNER_WAIT_MS; await f.create(task);
  await f.service.confirmOwner(task.taskId, 'request', actor);
  await vi.waitFor(() => expect(f.agent.start).toHaveBeenCalledOnce());
  const confirmed = (await f.tasks.find(task.taskId))!;
  const ready = (await f.tasks.update(task.taskId, confirmed.version, value => ({
    ...value, version: value.version + 1, phase: 'plan', requiresFreshObservation: false,
  })))!;
  await f.service.plan(task.taskId, ready.version, {
    summary: 'Fix', basis: 'Confirmed fault', scope: 'Local', verification: 'Read succeeds', actions: [], owner_cooperation: [],
  });
  const pending = (await f.tasks.find(task.taskId))!;
  now = pending.ownerDeadlineAt!;
  await expect(f.service.decide(task.taskId, pending.plan!.digest, true, actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });

  const expired = (await f.tasks.find(task.taskId))!;
  expect(expired).toMatchObject({ completionReason: 'owner_timeout', ownerRequest: { requestId: 'request', status: 'confirmed' } });
  const dispatch = vi.spyOn(f.service as unknown as { start(task: RecoveryStoredTask): Promise<void> }, 'start');
  f.agent.start.mockClear();
  await expect(f.service.confirmOwner(task.taskId, 'request', actor)).resolves.toBeUndefined();
  await new Promise(resolve => setImmediate(resolve));
  expect(dispatch).not.toHaveBeenCalled();
  expect(f.agent.start).not.toHaveBeenCalled();
  expect(await f.tasks.find(task.taskId)).toMatchObject({ version: expired.version, ownerRequest: expired.ownerRequest });
});

it('acknowledges a historical permission receipt after a newer permission request expires', async () => {
  const f = await fixture(); await f.route(true);
  const task = waiting();
  task.ownerRequest!.requestId = 'newer';
  task.timeline.push({ event_id: 'prior-confirmation', at_ms: 1, kind: 'owner_decision', actor: 'owner',
    summary: 'Permission granted', payload: { owner_request_id: 'original', phase: 'assess' } });
  await f.create(task);
  await expect(f.service.confirmOwner(task.taskId, 'newer', actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });

  await expect(f.service.confirmOwner(task.taskId, 'original', { userId: 'stranger', isAdmin: false })).rejects.toMatchObject({ status: 403 });
  await expect(f.service.confirmOwner(task.taskId, 'original', actor)).resolves.toBeUndefined();
  await expect(f.service.confirmOwner(task.taskId, 'newer', actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });
  await expect(f.service.confirmOwner(task.taskId, 'unknown', actor)).rejects.toMatchObject({ code: 'recovery_owner_request_conflict' });
  expect(f.agent.start).not.toHaveBeenCalled();
});

it('serializes confirmation and maintenance expiry without restarting an expired Task', async () => {
  const f = await fixture(); await f.route(true); await f.create(waiting());
  await f.service.maintenance();
  expect(await f.tasks.find('waiting')).toMatchObject({ status: 'canceled', completionReason: 'owner_timeout' });
  await expect(f.service.confirmOwner('waiting', 'request', actor)).rejects.toMatchObject({ code: 'recovery_owner_wait_expired' });
  expect(f.agent.start).not.toHaveBeenCalled();
});

it('keeps terminal cleanup after route removal, retrying an existing card across service restarts', async () => {
  const f = await fixture(); await f.route(true); const task = delivered(waiting());
  const expired = expireOwnerWait(task, Date.now(), true)!; await f.create(expired); await f.route(false);
  f.notifier.notifyOwnerRequestExpired.mockRejectedValueOnce(new Error('Transport unavailable'));
  const cards = () => new RecoveryOwnerCards({ tasks: f.tasks, notifier: f.notifier, controlPlaneEnvironment: 'pre', now: Date.now, afterSent: vi.fn() });
  await expect(cards().syncExpired(task.taskId, 'request')).rejects.toThrow('Transport unavailable');
  expect(await f.tasks.schedule.row(task.taskId)).toMatchObject({ maintenance_kind: 'cleanup' });
  const now = Date.now() + 60_000;
  const restarted = new RecoveryOwnerCards({ tasks: f.tasks, notifier: f.notifier, controlPlaneEnvironment: 'pre', now: () => now, afterSent: vi.fn() });
  await restarted.syncExpired(task.taskId, 'request');
  expect(f.notifier.notifyOwnerRequestExpired).toHaveBeenCalledTimes(2);
  expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toBeUndefined();
  expect(await f.tasks.schedule.row(task.taskId)).toBeUndefined();
});

it('uses a short field update preserving artifact references and rejects no-op or stale card work', async () => {
  const f = await fixture(); const expired = expireOwnerWait(delivered(waiting()), Date.now(), true)!; await f.create(expired);
  f.artifacts.getObject.mockClear(); f.artifacts.putObject.mockClear();
  const [before] = await f.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', [expired.taskId]);
  expect(await f.tasks.updateOwnerCardExpiry(expired.taskId, 'stale', () => undefined)).toBe(false);
  expect(await f.tasks.updateOwnerCardExpiry(expired.taskId, 'request', current => ({ ...current!, attempts: 1, nextAttemptAt: 999 }))).toBe(true);
  const [after] = await f.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', [expired.taskId]);
  expect(JSON.parse(after.config_json).detailsRef).toEqual(JSON.parse(before.config_json).detailsRef);
  expect(f.artifacts.getObject).not.toHaveBeenCalled(); expect(f.artifacts.putObject).not.toHaveBeenCalled();
});

it('updates only disabled button fields, without consulting current notification switches or sending a new card', async () => {
  const sender = { sendNotification: vi.fn(), sendCard: vi.fn(), updateCard: vi.fn() }; const config = { get: vi.fn(() => { throw new Error('Must not read'); }) };
  const notifier = new SessionRecoveryNotifier(sender, 'https://cw.example.test', config as never, 'pre');
  expect(await notifier.notifyOwnerRequestExpired('task')).toBe(true);
  expect(sender.updateCard).toHaveBeenCalledWith({ outTrackId: 'sr-owner:pre:task', cardParamMap: { confirm_enabled: 'false', confirm_status: 'disabled', confirm_label: '自愈已过期' } });
  expect(config.get).not.toHaveBeenCalled(); expect(sender.sendCard).not.toHaveBeenCalled();
});

it('does not discard remaining AIS and slot obligations after a card update succeeds', () => {
  const task = expireOwnerWait(delivered(waiting()), Date.now(), true)!;
  task.execution = { executionId: 'exec', state: 'ended' } as RecoveryStoredTask['execution']; task.effectResumeSlot = { firstExecutionNo: 1, lastExecutionNo: 1 };
  delete task.ownerCardExpiryUpdate;
  expect(nextRecoveryMaintenance(task, 'releasing', null, null, 1000)).toEqual({ at: 31000, kind: 'cleanup' });
});


it('does not starve normal starts or terminal cleanup behind more than one round of Owner expiries', async () => {
  const f = await fixture(); await f.route(true);
  // Bypass the one-time policy refresh: this exercises the due queues themselves.
  await f.service.maintenance();
  for (let i = 0; i < 125; i++) await f.create(waiting(`a-owner-${String(i).padStart(3, '0')}`));
  const normal = waiting('z-normal'); normal.status = 'running'; normal.ownerDeadlineAt = null; delete normal.ownerRequest; await f.create(normal);
  const terminal = delivered(waiting('z-cleanup')); await f.create(terminal);
  await f.tasks.update(terminal.taskId, terminal.version, value => expireOwnerWait(value, Date.now(), true)!);
  await f.service.maintenance();
  expect(f.agent.start).toHaveBeenCalledWith(expect.objectContaining({ taskId: 'z-normal' }));
  expect(f.notifier.notifyOwnerRequestExpired).toHaveBeenCalledWith('z-cleanup');
  const remaining = await f.db.query<{ count: number }>("SELECT COUNT(*) AS count FROM insight_session_recovery_schedule WHERE maintenance_kind = 'owner_expiry'");
  expect(remaining[0].count).toBeGreaterThan(0);
  expect(remaining[0].count).toBeLessThan(125);
});

it('honors current route at commit and rechecks the lease after artifact loading', async () => {
  const f = await fixture(); await f.route(true); await f.create(waiting());
  const [original] = await f.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', ['waiting']);
  await expect(f.tasks.update('waiting', 1, value => expireOwnerWait(value, Date.now(), true)!, undefined,
    { ownerWait: true, assertLease: () => { throw new Error('Lease lost'); } })).rejects.toThrow('Lease lost');
  const [after] = await f.db.query<{ config_json: string }>('SELECT config_json FROM ce_tasks WHERE task_id = ?', ['waiting']);
  expect(after.config_json).toBe(original.config_json);
});

it('clears expiry cleanup when the first create expires after its sending event but before dispatch', async () => {
  const f = await fixture(); await f.route(true);
  const task = waiting();
  let now = task.ownerDeadlineAt! - 1;
  await f.create(task);
  const append = f.tasks.appendNotification.bind(f.tasks);
  vi.spyOn(f.tasks, 'appendNotification').mockImplementation(async (taskId, event) => {
    const recorded = await append(taskId, event);
    if (event.payload.state === 'sending') {
      now = task.ownerDeadlineAt!;
      const expired = await f.tasks.update(taskId, task.version, value => expireOwnerWait(value, now, true)!);
      expect(expired?.ownerCardExpiryUpdate).toMatchObject({ requestId: 'request', attempts: 0 });
      expect(await f.tasks.schedule.row(taskId)).toMatchObject({ maintenance_kind: 'cleanup' });
    }
    return recorded;
  });
  const notifyOwnerRequest = vi.fn(async () => true);
  const cards = new RecoveryOwnerCards({ tasks: f.tasks, notifier: { ...f.notifier, notifyOwnerRequest },
    controlPlaneEnvironment: 'pre', now: () => now, afterSent: vi.fn() });
  cards.schedule(task);

  await vi.waitFor(async () => {
    const expired = (await f.tasks.find(task.taskId))!;
    const sending = expired.timeline.find(event => event.payload.state === 'sending');
    expect(sending).toBeDefined();
    expect(expired.timeline.find(event => event.event_id === `${sending!.event_id}-result`)).toMatchObject({
      payload: { operation: 'create', dispatched: false },
    });
    expect(expired.ownerCardExpiryUpdate).toBeUndefined();
    expect(await f.tasks.schedule.row(task.taskId)).toBeUndefined();
  });
  expect(notifyOwnerRequest).not.toHaveBeenCalled();
  expect(f.notifier.notifyOwnerRequestExpired).not.toHaveBeenCalled();
});

it('clears a cleanup row if a worker stopped after recording definite non-dispatch', async () => {
  const f = await fixture();
  const expired = expireOwnerWait(delivered(waiting()), Date.now(), true)!;
  await f.create(expired);
  await f.tasks.appendNotification(expired.taskId, { ...expired.timeline[0], event_id: 'card-create-result',
    payload: { ...expired.timeline[0].payload, state: 'unconfirmed', dispatched: false } });
  const cards = new RecoveryOwnerCards({ tasks: f.tasks, notifier: f.notifier,
    controlPlaneEnvironment: 'pre', now: Date.now, afterSent: vi.fn() });
  await cards.syncExpired(expired.taskId, 'request');

  expect(f.notifier.notifyOwnerRequestExpired).not.toHaveBeenCalled();
  expect((await f.tasks.find(expired.taskId))!.ownerCardExpiryUpdate).toBeUndefined();
  expect(await f.tasks.schedule.row(expired.taskId)).toBeUndefined();
});

it.each([false, true])('restores a terminal card update after a slow stale create completes (history unavailable: %s)', async historyUnavailable => {
  const f = await fixture(); await f.route(true); const task = waiting(); task.ownerDeadlineAt = Date.now() + RECOVERY_OWNER_WAIT_MS; await f.create(task);
  let resolveSend!: () => void; let started!: () => void;
  let cardEnabled = false;
  const sending = new Promise<void>(resolve => { started = resolve; });
  const notifier = { notify: vi.fn(), notifyOwnerRequest: vi.fn(async () => { started(); await new Promise<void>(resolve => { resolveSend = resolve; }); cardEnabled = true; return true; }),
    notifyOwnerRequestExpired: vi.fn(async () => { cardEnabled = false; return true; }) };
  let currentTime = Date.now();
  const cards = new RecoveryOwnerCards({ tasks: f.tasks, notifier, controlPlaneEnvironment: 'pre', now: () => currentTime, afterSent: vi.fn() });
  cards.schedule(task); await sending;
  const current = (await f.tasks.find(task.taskId))!;
  currentTime = current.ownerDeadlineAt!;
  await f.tasks.update(task.taskId, current.version, value => expireOwnerWait(value, currentTime, true)!);
  await cards.syncExpired(task.taskId, 'request');
  expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toBeUndefined();
  const updateExpiry = f.tasks.updateOwnerCardExpiry.bind(f.tasks);
  const historyFailure = vi.fn(async () => { throw new Error('Card history temporarily unavailable'); });
  if (historyUnavailable) {
    vi.spyOn(f.tasks, 'updateOwnerCardExpiry').mockImplementation((taskId, requestId, change) =>
      updateExpiry(taskId, requestId, (pending, cardMayExist) => change(pending,
        () => historyFailure.mock.calls.length ? cardMayExist() : historyFailure())));
  }
  resolveSend();
  await vi.waitFor(() => expect(notifier.notifyOwnerRequestExpired).toHaveBeenCalledTimes(2));
  await vi.waitFor(async () => expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toBeUndefined());
  expect((await f.tasks.find(task.taskId))!.ownerRequest!.status).toBe('expired');
  expect(cardEnabled).toBe(false);
  expect(historyFailure).toHaveBeenCalledTimes(historyUnavailable ? 1 : 0);
  expect(await f.tasks.schedule.row(task.taskId)).toBeUndefined();
});


it('keeps a newer gray-card obligation when an older successful update receipt arrives late', async () => {
  const f = await fixture(); const task = waiting(); task.ownerDeadlineAt = Date.now() + 1000; await f.create(task);
  let now = Date.now(), enabled = true, finishCreate!: () => void, finishGray!: () => void;
  let createStarted!: () => void, grayStarted!: () => void;
  const creating = new Promise<void>(resolve => { createStarted = resolve; });
  const graying = new Promise<void>(resolve => { grayStarted = resolve; });
  const notifier = { notify: vi.fn(), notifyOwnerRequest: vi.fn(async () => {
    createStarted(); await new Promise<void>(resolve => { finishCreate = resolve; }); enabled = true; return true;
  }), notifyOwnerRequestExpired: vi.fn(async () => {
    const attempt = notifier.notifyOwnerRequestExpired.mock.calls.length;
    if (attempt === 2) throw new Error('New generation update failed');
    enabled = false;
    if (attempt === 1) { grayStarted(); await new Promise<void>(resolve => { finishGray = resolve; }); }
    return true;
  }) };
  const cards = new RecoveryOwnerCards({ tasks: f.tasks, notifier, controlPlaneEnvironment: 'pre', now: () => now, afterSent: vi.fn() });
  cards.schedule(task); await creating;
  const current = (await f.tasks.find(task.taskId))!; now = current.ownerDeadlineAt!;
  await f.tasks.update(task.taskId, current.version, value => expireOwnerWait(value, now, true)!);
  const oldUpdate = cards.syncExpired(task.taskId, 'request'); await graying;
  finishCreate();
  await vi.waitFor(() => expect(notifier.notifyOwnerRequestExpired).toHaveBeenCalledTimes(2));
  await vi.waitFor(async () => expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toMatchObject({ generation: 1, attempts: 2 }));
  finishGray(); await oldUpdate;
  expect(enabled).toBe(true);
  expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toMatchObject({ generation: 1, attempts: 2 });
  expect(await f.tasks.schedule.row(task.taskId)).toBeDefined();
  now += 60_000;
  await new RecoveryOwnerCards({ tasks: f.tasks, notifier, controlPlaneEnvironment: 'pre', now: () => now, afterSent: vi.fn() }).syncExpired(task.taskId, 'request');
  expect(enabled).toBe(false); expect((await f.tasks.find(task.taskId))!.ownerCardExpiryUpdate).toBeUndefined();
});

it('distinguishes each definitely unsent create from an earlier possibly delivered card', () => {
  const task = delivered(waiting());
  task.timeline.push({ event_id: 'card-create-result', at_ms: Date.now(), kind: 'notification', actor: 'service', summary: 'Notifications disabled',
    payload: { channel: 'owner_card', operation: 'create', state: 'disabled' } });
  expect(expireOwnerWait(task, Date.now(), true)!.ownerCardExpiryUpdate).toBeUndefined();
  task.timeline.unshift({ ...task.timeline[0], event_id: 'earlier-uncertain-create' });
  expect(expireOwnerWait(task, Date.now(), true)!.ownerCardExpiryUpdate).toMatchObject({ attempts: 0 });
});

it('bounds slow candidate preparation between operations and preserves other queues progress', async () => {
  const f = await fixture(); await f.route(true);
  for (let i = 0; i < 20; i++) {
    const task = waiting(`slow-${i}`); task.executionNo = 1;
    task.execution = { executionId: `e-${i}`, state: 'ended', jobId: `job-${i}` } as RecoveryStoredTask['execution']; await f.create(task);
    await f.db.exec("INSERT INTO ce_steps (task_id,step_id,step_no,step_type,command,status,bot_run_id) VALUES (?,?,-1,'agent_execution','recovery','failed',?)",
      [task.taskId, `step-${i}`, `job-${i}`]);
  }
  const normal = waiting('normal'); normal.status = 'running'; delete normal.ownerRequest; normal.ownerDeadlineAt = null; await f.create(normal);
  const terminal = delivered(waiting('cleanup')); await f.create(terminal);
  await f.tasks.update(terminal.taskId, 1, value => expireOwnerWait(value, Date.now(), true)!);
  let now = Date.now() + 1; const originalNow = now;
  vi.spyOn(Date, 'now').mockImplementation(() => now);
  f.agent.effectResumeJobEnded.mockImplementation(async () => { now += 4000; return false; });
  await f.service.maintenance();
  expect(f.agent.start).toHaveBeenCalledWith(expect.objectContaining({ taskId: 'normal' }));
  expect(f.notifier.notifyOwnerRequestExpired).toHaveBeenCalledWith('cleanup');
  expect(f.agent.effectResumeJobEnded.mock.calls.length).toBeLessThanOrEqual(4);
  expect(now - originalNow).toBeLessThanOrEqual(20_000);
  const pending = await f.db.query<{ count: number }>("SELECT COUNT(*) AS count FROM insight_session_recovery_schedule WHERE maintenance_kind='owner_expiry'");
  expect(pending[0].count).toBeGreaterThan(0);
});


it('does not create a missing confirmed permission card when a later plan expires', async () => {
  const f = await fixture(); const task = waiting(); task.phase = 'apply'; task.ownerRequest!.status = 'confirmed';
  task.plan = { digest: 'plan', approvedAt: null, summary: 'Fix', basis: 'Fault', scope: 'Local', verification: 'Read succeeds', actions: [], owner_cooperation: [] };
  const expired = expireOwnerWait(task, Date.now(), true)!; await f.create(expired);
  const notifyOwnerRequest = vi.fn(async () => true);
  const cards = new RecoveryOwnerCards({ tasks: f.tasks, notifier: { ...f.notifier, notifyOwnerRequest }, controlPlaneEnvironment: 'pre', now: Date.now, afterSent: vi.fn() });
  cards.schedule(expired); await new Promise(resolve => setImmediate(resolve)); await new Promise(resolve => setImmediate(resolve));
  expect(notifyOwnerRequest).not.toHaveBeenCalled();
  expect(f.notifier.notifyOwnerRequestExpired).not.toHaveBeenCalled();
});
