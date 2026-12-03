import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { RunRecoveryBatchRepository } from '../../repositories/run-recovery-batch-repository.js';
import { createRunRecoveryActions, type RunRecoveryDependencies } from '../run-recovery-action.js';
import { DISPATCH_TIMEOUT_MS, OBSERVATION_TIMEOUT_MS } from '../run-recovery-batch/policy.js';
import { RunRecoveryBatchSource } from '../run-recovery-batch/source.js';
import { RunRecoveryBatchService } from '../run-recovery-batch/service.js';

const WORKFLOW = 'monthly-review';
const ACTOR = 'reviewer';
const BOT = 'review-bot:owner';
const EPOCH_MS = Date.parse('2026-12-02T02:00:00Z');
const EPOCH = EPOCH_MS / 1000;
const RANGE = { from: new Date(EPOCH_MS - 60_000).toISOString(), to: new Date(EPOCH_MS).toISOString(),
  mode: 'retry', maxRounds: 3, intervalSeconds: 60 } as const;
const databases: SqliteDatabase[] = [];
afterEach(async () => { for (const db of databases.splice(0)) await db.close(); });

async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:'));
  databases.push(db);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite'); } finally { log.mockRestore(); warn.mockRestore(); }
  const store = new RunRecoveryBatchRepository(db);
  const source = new RunRecoveryBatchSource(db);
  type Sender = RunRecoveryDependencies['sendIntervention'];
  const sender = vi.fn<Sender>(async p => ({ ok: true, messageId: p.messageId,
    sessionId: p.sessionId ?? `agent:main:session:${p.messageId}:user:owner` }));
  const actions = createRunRecoveryActions({ flowRunRepo: new FlowRunRepository(db), nodeExecRepo: new NodeExecutionRepository(db), supportsFencedRetry: () => true, sendIntervention: sender });
  let time = EPOCH_MS;
  const worker = (environment = 'test') => new RunRecoveryBatchService({ store, source, actions, environment, enabled: true, now: () => time });
  const service = worker();
  async function run(flowId: string, opts: { workflow?: string; status?: string; started?: number; completed?: number; session?: string; parent?: string } = {}) {
    const workflow = opts.workflow ?? WORKFLOW;
    await db.exec(`INSERT INTO flow_runs(flow_id, workflow_id, workflow_title, status, node_count, input_json,
      params_json, started_at, completed_at, origin_bot_id, origin_session_id, origin_session_key, parent_flow_id, state_json)
      VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, [flowId, workflow, workflow, opts.status ?? 'failed',
      '{"message":"run inputs"}', '{"account":"demo-account"}', opts.started ?? EPOCH - 86400,
      opts.completed ?? EPOCH - 5, BOT, opts.session ?? 'original-session', opts.session ?? 'original-session', opts.parent ?? null,
      JSON.stringify({ workflowId: workflow, originBotId: BOT, originSessionId: opts.session ?? 'original-session' })]);
  }
  const node = (flowId: string, id = 'content-analysis', status = 'failed') => db.exec(`INSERT INTO node_executions
    (flow_id, workflow_id, node_id, executor_type, status, attempt, started_at) VALUES (?, ?, ?, 'llm', ?, 1, ?)`, [flowId, WORKFLOW, id, status, EPOCH - 6]);
  async function completedRetry(flowId: string, epoch: number, status: string, requestId: string, nodeId = 'content-analysis') {
    const seconds = Math.floor(time / 1000);
    const runs = new FlowRunRepository(db);
    const prior = await runs.findFullByFlowIdStrict(flowId);
    expect(await runs.resumeRecoveryRetry(flowId, epoch, JSON.stringify({ ...JSON.parse(prior!.state_json!),
      retryEpoch: epoch, nodeStates: { [nodeId]: { status: 'pending' } } }),
      { requestId, nodeId })).toBe('resumed');
    await db.exec('UPDATE flow_runs SET completed_at = ?, status = ? WHERE flow_id = ?', [seconds, status, flowId]);
  }
  async function activate(mode: 'rerun' | 'retry' = 'retry') {
    const { previewId } = await service.preview(WORKFLOW, ACTOR, { ...RANGE, mode });
    await service.activate(WORKFLOW, ACTOR, previewId);
    return () => service.get(WORKFLOW, previewId);
  }
  return { run, node, completedRetry, activate, tick: () => service.tick(), step: (ms: number) => { time += ms; }, service, store, sender, worker, db };
}

it('previews by completion time, freezes eligibility, and never dispatches while previewing', async () => {
  const f = await fixture();
  await f.run('match'); await f.node('match');
  await f.run('ambiguous'); await f.node('ambiguous'); await f.node('ambiguous', 'other-failure');
  await f.run('old-status'); await f.node('old-status'); await f.node('old-status', 'content-analysis', 'succeeded');
  await f.db.exec(`UPDATE node_executions SET started_at = ?, attempt = 2 WHERE flow_id = 'old-status' AND status = 'failed'`, [EPOCH - 7]);
  expect(await new NodeExecutionRepository(f.db).findLatestByFlowId('old-status', 'execution-time')).toMatchObject([{ status: 'succeeded', attempt: 1 }]);
  await f.run('child', { parent: 'match' }); await f.node('child');
  await f.run('out-of-scope', { workflow: 'different-workflow' });
  await f.run('started-in-window', { started: EPOCH - 50, completed: EPOCH + 1 });
  await f.run('succeeded', { status: 'succeeded' });
  const preview = await f.service.preview(WORKFLOW, ACTOR, RANGE);

  expect(Object.fromEntries(preview.items.map(({ flowId, status }) => [flowId, status]))).toEqual({
    match: 'ready', ambiguous: 'skipped', 'old-status': 'skipped', child: 'skipped',
  });
  expect(preview.items.find(item => item.flowId === 'ambiguous')?.detail).toContain('运行详情');
  expect(JSON.stringify(preview)).not.toMatch(/original-session|demo-account|fingerprint/);
  await f.tick(); expect(f.sender).not.toHaveBeenCalled();
  await expect(f.service.activate(WORKFLOW, 'another-admin', preview.previewId)).rejects.toMatchObject({ status: 404 });
  await expect(f.worker('other').activate(WORKFLOW, ACTOR, preview.previewId)).rejects.toMatchObject({ status: 404 });
  await f.run('arrived-after-preview'); await f.node('arrived-after-preview');
  await f.db.exec(`UPDATE flow_runs SET origin_session_id = 'different-route' WHERE flow_id = 'match'`);
  await f.service.activate(WORKFLOW, ACTOR, preview.previewId);
  await f.tick(); await f.tick();
  expect(await f.service.get(WORKFLOW, preview.previewId)).toMatchObject({ status: 'completed' });
  expect(f.sender).not.toHaveBeenCalled();
});

it('separates latest persisted node from the latest by execution time', async () => {
  const f = await fixture();
  await f.run('different-order');
  await f.node('different-order', 'content-analysis', 'failed');
  await f.node('different-order', 'content-analysis', 'succeeded');
  await f.db.exec(`UPDATE node_executions SET started_at = ?, attempt = 12
    WHERE flow_id = 'different-order' AND status = 'failed'`, [EPOCH - 5]);
  const nodes = new NodeExecutionRepository(f.db);
  expect(await nodes.findLatestByFlowId('different-order')).toMatchObject([{ status: 'succeeded', attempt: 1 }]);
  expect(await nodes.findLatestByFlowId('different-order', 'execution-time')).toMatchObject([{ status: 'failed', attempt: 12 }]);
});

it('serializes a competing worker claim and only retries a correlated failed generation', async () => {
  const f = await fixture();
  await f.run('original'); await f.node('original');
  const get = await f.activate();
  await Promise.all([f.tick(), f.worker().tick()]);
  expect(f.sender).toHaveBeenCalledTimes(1);
  const attempt = f.sender.mock.calls[0][0];
  expect(attempt).toMatchObject({ botId: BOT, sessionId: 'original-session', retryTransientErrors: false,
    message: `/workflow retry --node content-analysis --flowId original --recovery-epoch 0 --reason cortex-recovery:${attempt.messageId}` });
  expect(await get()).toMatchObject({ currentRound: 1, items: [{ status: 'awaiting', newFlowId: null }] });
  f.step(5000);
  await f.completedRetry('original', 1, 'failed', attempt.messageId);
  await f.tick(); await f.tick();
  expect(await get()).toMatchObject({ currentRound: 1, nextRoundAt: EPOCH_MS + 65_000, items: [{ status: 'failed' }] });
  f.step(60_000);
  await f.tick(); await f.tick();
  expect(f.sender).toHaveBeenCalledTimes(2);
  const second = f.sender.mock.calls[1][0];
  expect(second.messageId).not.toBe(attempt.messageId);
  expect(second.message).toContain(`--flowId original --recovery-epoch 1 --reason cortex-recovery:${second.messageId}`);
  f.step(5000);
  await f.completedRetry('original', 2, 'succeeded', second.messageId);
  await f.tick(); await f.tick();
  const batch = await get();
  expect(batch).toMatchObject({ status: 'completed', currentRound: 2, items: [{ status: 'succeeded', flowId: 'original' }] });
  expect(batch.items[0]).not.toHaveProperty('history');
  expect((await f.store.find('test:monthly-review', batch.batchId))?.batch.items[0].history)
    .toMatchObject([{ round: 1, status: 'failed', attempt: { requestId: attempt.messageId } }]);
});

it('observes a rerun by its new session and targets that Run on a confirmed failure', async () => {
  const f = await fixture();
  await f.run('old');
  const get = await f.activate('rerun');
  await f.tick();
  const send = f.sender.mock.calls[0][0];
  expect(send).toMatchObject({ sessionId: null, message: '/workflow run monthly-review --account demo-account "run inputs"' });
  await f.run('mismatched', { session: send.messageId, workflow: 'foreign', started: EPOCH });
  await f.run(send.messageId, { session: 'different-session', started: EPOCH });
  await f.tick();
  expect((await get()).items[0]).toMatchObject({ status: 'awaiting', newFlowId: null });
  f.step(5000);
  await f.run('actual-run', { session: send.messageId, started: EPOCH + 2, completed: EPOCH + 3 });
  await f.tick(); await f.tick();
  expect((await get()).items[0]).toMatchObject({ status: 'failed', flowId: 'old', newFlowId: 'actual-run' });
  f.step(60_000);
  await f.tick(); await f.tick();
  expect(f.sender).toHaveBeenCalledTimes(2);
  const batch = await get();
  expect((await f.store.find('test:monthly-review', batch.batchId))?.batch.items[0].attempt?.target.flowId).toBe('actual-run');
});

it.each(['unrelated-epoch', 'unrelated-node', 'legacy-retry-event', 'advanced-again', 'uncertain-receipt', 'ambiguous-rerun', 'rerun-session-backfill'] as const)('does not resend %s', async condition => {
  const f = await fixture();
  await f.run('old'); await f.node('old');
  if (condition === 'uncertain-receipt') f.sender.mockRejectedValueOnce(new Error('private adapter payload'));
  const get = await f.activate(condition === 'ambiguous-rerun' || condition === 'rerun-session-backfill' ? 'rerun' : 'retry');
  await f.tick();
  if (condition === 'unrelated-epoch') await f.completedRetry('old', 1, 'failed', 'unrelated-reason');
  if (condition === 'unrelated-node') {
    await f.node('old', 'other-node');
    await f.completedRetry('old', 1, 'failed', f.sender.mock.calls[0][0].messageId, 'other-node');
  }
  if (condition === 'advanced-again') {
    await f.completedRetry('old', 1, 'failed', f.sender.mock.calls[0][0].messageId);
    await f.completedRetry('old', 2, 'failed', 'different-request');
  }
  if (condition === 'legacy-retry-event') {
    await f.db.exec(`UPDATE flow_runs SET retry_epoch = 1 WHERE flow_id = 'old'`);
    await f.db.exec(`INSERT INTO flow_events (event_id, flow_id, workflow_id, node_id, event_type, time, data_json)
      VALUES ('legacy', 'old', ?, 'content-analysis', 'node_manual_retry', ?, ?)`, [WORKFLOW, EPOCH,
      JSON.stringify({ reason: `cortex-recovery:${f.sender.mock.calls[0][0].messageId}` })]);
  }
  if (condition === 'ambiguous-rerun') {
    const session = f.sender.mock.calls[0][0].messageId;
    await f.run('one', { session, started: EPOCH }); await f.run('two', { session, started: EPOCH });
  }
  if (condition === 'rerun-session-backfill') {
    await f.run('decoy', { session: 'unrelated', started: EPOCH, completed: EPOCH });
    await f.db.exec(`UPDATE flow_runs SET origin_session_id = ?, origin_session_key = ? WHERE flow_id = 'decoy'`,
      Array(2).fill(f.sender.mock.calls[0][0].messageId));
  }
  f.step(OBSERVATION_TIMEOUT_MS + 1);
  for (let i = 0; i < 3; i++) await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', currentRound: 1, items: [{ status: 'unknown' }] });
  expect(f.sender).toHaveBeenCalledTimes(1);
  expect(JSON.stringify(await get())).not.toContain('private adapter payload');
});

it('stops undispatched work and reconciles a stalled dispatch without resending', async () => {
  const f = await fixture();
  await f.run('a'); await f.node('a'); await f.run('b'); await f.node('b');
  const get = await f.activate();
  let entered!: () => void;
  let release!: () => void;
  const sent = new Promise<void>(resolve => { entered = resolve; });
  const hold = new Promise<void>(resolve => { release = resolve; });
  f.sender.mockImplementationOnce(async p => { entered(); await hold; return { ok: true, messageId: p.messageId, sessionId: p.sessionId! }; });
  const pending = f.tick();
  await sent;
  try {
    const { batchId } = await get();
    expect(await f.service.stop(WORKFLOW, batchId)).toMatchObject({ stopRequested: true, items: [{ status: 'dispatching' }, { status: 'stopped' }] });
    f.step(DISPATCH_TIMEOUT_MS);
    await f.worker().tick(); await f.worker().tick();
  } finally { release(); await pending; }
  expect(await get()).toMatchObject({ status: 'stopped', items: [{ status: 'unknown' }, { status: 'stopped' }] });
  expect(f.sender).toHaveBeenCalledTimes(1);
});

it('rejects invalid ranges and refuses oversized windows before preparing any command', async () => {
  const f = await fixture();
  await expect(f.service.preview(WORKFLOW, ACTOR, { ...RANGE, from: '2026-11-31T00:00:00Z' })).rejects.toMatchObject({ status: 400 });
  await expect(f.service.preview(WORKFLOW, ACTOR, { ...RANGE, maxRounds: 4 })).rejects.toMatchObject({ status: 400 });
  for (let i = 0; i < 201; i++) await f.run(`run-${i}`);
  await expect(f.service.preview(WORKFLOW, ACTOR, RANGE)).rejects.toMatchObject({ status: 413 });
  expect(f.sender).not.toHaveBeenCalled();
});


it('correlates a TeClaw receipt only when it matches the stored launch session', async () => {
  const f = await fixture();
  await f.run('old');
  const get = await f.activate('rerun');
  f.sender.mockImplementationOnce(async p => ({ ok: true, messageId: p.messageId,
    sessionId: `agent:main:default:${p.messageId}:user:owner` }));
  await f.tick();
  const id = f.sender.mock.calls[0][0].messageId;
  const key = `agent:main:default:${id}:user:owner`;
  await f.run('new', { session: id, started: EPOCH, completed: EPOCH, status: 'succeeded' });
  await f.db.exec(`UPDATE flow_runs SET origin_session_key = ?, state_json = ? WHERE flow_id = 'new'`,
    [key, JSON.stringify({ originBotId: BOT, originSessionId: id, originSessionKey: key })]);
  await f.tick(); await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', items: [{ status: 'succeeded', newFlowId: 'new' }] });
});
