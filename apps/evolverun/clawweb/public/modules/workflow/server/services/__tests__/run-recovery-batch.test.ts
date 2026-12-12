import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import * as migrationRegistry from '@avernet/clawweb-shared/server/db/migrations-registry';
import { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { RunRecoveryBatchRepository } from '../../repositories/run-recovery-batch-repository.js';
import { createRunRecoveryActions, type RecoverySender } from '../run-recovery-action.js';
import { createRunRecoveryBatchBindings } from '../run-recovery-batch/bindings.js';
import { DISPATCH_TIMEOUT_MS, MAX_RECOVERY_ITEMS, OBSERVATION_TIMEOUT_MS } from '../run-recovery-batch/policy.js';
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
const schemas = ['public', 'v165'] as const;
afterEach(async () => { for (const db of databases.splice(0)) await db.close(); });

async function fixture(schema: typeof schemas[number] = 'public') {
  const db = new SqliteDatabase(new Database(':memory:'));
  databases.push(db);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const priorMigrations = schema === 'v165' ? migrationRegistry.collectMigrations().filter(migration => migration.version <= 165) : undefined;
  const cap = priorMigrations && vi.spyOn(migrationRegistry, 'collectMigrations').mockReturnValue(priorMigrations);
  try { await runMigrations(db, 'sqlite'); } finally { cap?.mockRestore(); log.mockRestore(); warn.mockRestore(); }
  const { store, source } = schema === 'v165' ? createRunRecoveryBatchBindings(db, { launchOrigin: 'legacy-no-column' }) : {
    store: new RunRecoveryBatchRepository(db), source: new RunRecoveryBatchSource(db),
  };
  const sender = vi.fn<RecoverySender>(async p => ({ ok: true, messageId: p.messageId,
    sessionId: p.sessionId ?? `agent:main:session:${p.messageId}:user:owner` }));
  const runs = new FlowRunRepository(db, schema === 'v165' ? { captureLaunchOrigin: false, recordLaunchOriginEvent: true } : undefined);
  const actions = createRunRecoveryActions({ flowRunRepo: runs, nodeExecRepo: new NodeExecutionRepository(db), supportsFencedRetry: () => true, sendIntervention: sender });
  let time = EPOCH_MS;
  const worker = (environment = 'test') => new RunRecoveryBatchService({ store, source, actions, environment, enabled: true, now: () => time });
  const service = worker();
  const rangeWorker = () => new RunRecoveryBatchService({ store, source, actions, environment: 'range', enabled: true,
    entireRange: true, now: () => time });
  const openclawActions = createRunRecoveryActions({ flowRunRepo: runs, nodeExecRepo: new NodeExecutionRepository(db),
    resolveSender: async () => sender, deliveryMode: 'openclaw-message' });
  const openclawWorker = () => new RunRecoveryBatchService({ store, source, actions: openclawActions,
    environment: 'openclaw-message-test', enabled: true, entireRange: true, now: () => time });
  async function run(flowId: string, opts: { workflow?: string; status?: string; started?: number; completed?: number; session?: string; sessionKey?: string; parent?: string; omitEvidence?: boolean } = {}) {
    const workflow = opts.workflow ?? WORKFLOW;
    const sessionId = opts.session ?? 'original-session';
    const sessionKey = opts.sessionKey ?? sessionId;
    if (schema === 'v165' && !opts.omitEvidence) {
      expect(await runs.insert({ flowId, workflowId: workflow, status: 'running', triggeredBy: 'workflow',
        startedAt: opts.started ?? EPOCH - 86400, originBotId: BOT, originSessionId: sessionId, originSessionKey: sessionKey,
        parentFlowId: opts.parent, nodeCount: 1, inputJson: '{"message":"run inputs"}', paramsJson: '{"account":"demo-account"}' },
      { engineLaunch: true })).toBe(true);
      if (opts.status !== 'running') {
        expect(await runs.updateCompletion(flowId, { status: opts.status ?? 'failed', completedAt: opts.completed ?? EPOCH - 5 })).toBe(true);
      }
      return;
    }
    await db.exec(`INSERT INTO flow_runs(flow_id, workflow_id, workflow_title, status, node_count, input_json,
      params_json, started_at, completed_at, origin_bot_id, origin_session_id, origin_session_key, parent_flow_id, state_json)
      VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)`, [flowId, workflow, workflow, opts.status ?? 'failed',
      '{"message":"run inputs"}', '{"account":"demo-account"}', opts.started ?? EPOCH - 86400,
      opts.completed ?? EPOCH - 5, BOT, sessionId, sessionKey, opts.parent ?? null,
      JSON.stringify({ workflowId: workflow, originBotId: BOT, originSessionId: sessionId, originSessionKey: sessionKey })]);
  }
  const node = (flowId: string, id = 'content-analysis', status = 'failed') => db.exec(`INSERT INTO node_executions
    (flow_id, workflow_id, node_id, executor_type, status, attempt, started_at) VALUES (?, ?, ?, 'llm', ?, 1, ?)`, [flowId, WORKFLOW, id, status, EPOCH - 6]);
  async function completedRetry(flowId: string, epoch: number, status: string, requestId: string, nodeId = 'content-analysis') {
    const seconds = Math.floor(time / 1000);
    const prior = await runs.findFullByFlowIdStrict(flowId);
    expect(await runs.resumeRecoveryRetry(flowId, epoch, JSON.stringify({ ...JSON.parse(prior!.state_json ?? '{}'),
      retryEpoch: epoch, nodeStates: { [nodeId]: { status: 'pending' } } }),
      { requestId, nodeId })).toBe('resumed');
    await db.exec('UPDATE flow_runs SET completed_at = ?, status = ? WHERE flow_id = ?', [seconds, status, flowId]);
  }
  async function activate(mode: 'rerun' | 'retry' = 'retry') {
    const { previewId } = await service.preview(WORKFLOW, ACTOR, { ...RANGE, mode });
    await service.tick();
    expect(sender).not.toHaveBeenCalled();
    await service.activate(WORKFLOW, ACTOR, previewId);
    return () => service.get(WORKFLOW, previewId);
  }
  return { run, node, completedRetry, activate, tick: () => service.tick(), step: (ms: number) => { time += ms; },
    service, store, source, sender, worker, rangeWorker, openclawWorker, db };
}

it.each(schemas)('%s previews by completion time, freezes eligibility, and never dispatches while previewing', async schema => {
  const f = await fixture(schema);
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

it.each(schemas)('%s serializes a competing worker claim and only retries a correlated failed generation', async schema => {
  const f = await fixture(schema);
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

it.each(schemas)('%s observes a rerun by its new session and targets that Run on a confirmed failure', async schema => {
  const f = await fixture(schema);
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

const uncertainCases = ['unrelated-epoch', 'unrelated-node', 'legacy-retry-event', 'advanced-again',
  'uncertain-receipt', 'ambiguous-rerun', 'rerun-session-backfill', 'rerun-no-provenance'] as const;
it.each(schemas.flatMap(schema => uncertainCases.map(condition => [schema, condition] as const)))('%s does not resend %s', async (schema, condition) => {
  const f = await fixture(schema);
  await f.run('old'); await f.node('old');
  if (condition === 'uncertain-receipt') f.sender.mockRejectedValueOnce(new Error('private adapter payload'));
  const get = await f.activate(condition.includes('rerun') ? 'rerun' : 'retry');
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
  if (condition === 'rerun-no-provenance') {
    await f.run('decoy', { session: f.sender.mock.calls[0][0].messageId, started: EPOCH, completed: EPOCH, omitEvidence: true });
    if (schema === 'public') await f.db.exec(`UPDATE flow_runs SET state_json = NULL WHERE flow_id = 'decoy'`);
  }
  f.step(OBSERVATION_TIMEOUT_MS + 1);
  for (let i = 0; i < 3; i++) await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', currentRound: 1, items: [{ status: 'unknown' }] });
  expect(f.sender).toHaveBeenCalledTimes(1);
  expect(JSON.stringify(await get())).not.toContain('private adapter payload');
});

it.each(schemas)('%s stops undispatched work and reconciles a stalled dispatch without resending', async schema => {
  const f = await fixture(schema);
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


it.each(schemas)('%s correlates a TeClaw receipt only when it matches the stored launch session', async schema => {
  const f = await fixture(schema);
  await f.run('old');
  const get = await f.activate('rerun');
  f.sender.mockImplementationOnce(async p => ({ ok: true, messageId: p.messageId,
    sessionId: `agent:main:default:${p.messageId}:user:owner` }));
  await f.tick();
  const id = f.sender.mock.calls[0][0].messageId;
  const key = `agent:main:default:${id}:user:owner`;
  await f.run('new', { session: id, sessionKey: key, started: EPOCH, completed: EPOCH, status: 'succeeded' });
  await f.tick(); await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', items: [{ status: 'succeeded', newFlowId: 'new' }] });
});

it('v165 keeps a strong fingerprint on the existing run columns and never selects the missing column', async () => {
  const f = await fixture('v165');
  await expect(f.db.query('SELECT launch_origin_json FROM flow_runs LIMIT 0')).rejects.toThrow(/no such column/);
  expect(await new RunRecoveryBatchRepository(f.db).ensureAvailable()).toBe(false);
  const query = vi.spyOn(f.db, 'query');
  await f.run('old');
  const initial = await f.source.sourceFingerprint(WORKFLOW, 'old');
  expect(initial).toMatch(/^[0-9a-f]{64}$/);
  const changes = {
    input_json: '{"message":"other"}', params_json: '{"account":"other"}', credentials_json: '{"STAGE":"verify"}',
    state_json: JSON.stringify({ originBotId: BOT }), origin_bot_id: 'another:owner', origin_session_id: 'another-session',
    origin_session_key: 'another-key', triggered_by: 'fixture', env: 'preview', tag: 'different',
    engine: 'different', plugin_version: '2', workflow_version: '2', workflow_deploy_number: 2,
  };
  for (const [column, value] of Object.entries(changes)) {
    const [before] = await f.db.query<Record<string, unknown>>(`SELECT ${column} FROM flow_runs WHERE flow_id = 'old'`);
    await f.db.exec(`UPDATE flow_runs SET ${column} = ? WHERE flow_id = 'old'`, [value]);
    expect(await f.source.sourceFingerprint(WORKFLOW, 'old'), column).not.toBe(initial);
    await f.db.exec(`UPDATE flow_runs SET ${column} = ? WHERE flow_id = 'old'`, [before[column]]);
  }
  expect(await f.source.sourceFingerprint(WORKFLOW, 'old')).toBe(initial);
  const get = await f.activate('rerun');
  await f.db.exec(`UPDATE flow_runs SET params_json = ? WHERE flow_id = 'old'`, ['{"account":"redirected"}']);
  await f.tick();
  expect((await get()).items).toMatchObject([{ status: 'skipped' }]);
  expect(f.sender).not.toHaveBeenCalled();
  expect(query.mock.calls.map(([sql]) => sql).join('\n')).not.toContain('launch_origin_json');
});

it('public still freezes the v166 launch snapshot', async () => {
  const f = await fixture();
  await f.run('old');
  const get = await f.activate('rerun');
  await f.db.exec(`UPDATE flow_runs SET launch_origin_json = ? WHERE flow_id = 'old'`, [JSON.stringify({
    botId: BOT, sessionId: 'original-session', sessionKey: 'original-session',
  })]);
  await f.tick();
  expect((await get()).items).toMatchObject([{ status: 'skipped' }]);
  expect(f.sender).not.toHaveBeenCalled();
});


it('v165 rechecks launch inputs after the durable dispatch claim', async () => {
  const f = await fixture('v165');
  await f.run('original');
  const get = await f.activate('rerun');
  const save = f.store.save.bind(f.store);
  vi.spyOn(f.store, 'save').mockImplementationOnce(async (...args) => {
    expect(args[1].items[0].status).toBe('dispatching');
    const claimed = await save(...args);
    await f.db.exec('UPDATE flow_runs SET params_json = ? WHERE flow_id = ?', ['{"account":"changed"}', 'original']);
    return claimed;
  });
  await f.tick(); await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', items: [{ status: 'skipped' }] });
  expect(f.sender).not.toHaveBeenCalled();
});

it('v165 does not accept a marked trial run even with a matching rerun session', async () => {
  const f = await fixture('v165');
  await f.run('original');
  const get = await f.activate('rerun');
  await f.tick();
  const session = f.sender.mock.calls[0][0].messageId;
  await f.run('trial-run', { status: 'succeeded', session, started: EPOCH, completed: EPOCH });
  await f.db.exec(`INSERT INTO workflow_repair_release_records (record_id, workflow_id, task_id, revision, record_kind,
    state_version, request_key, request_digest, body_json, created_at_ms, updated_at_ms)
    VALUES ('trial-run', ?, 'task', 1, 'trial_run', 1, 'request', 'digest', '{}', ?, ?)`, [WORKFLOW, EPOCH_MS, EPOCH_MS]);
  await f.tick(); await f.tick();
  expect(await get()).toMatchObject({ status: 'completed', items: [{ status: 'unknown', newFlowId: null }] });
  expect(f.sender).toHaveBeenCalledTimes(1);
});

it('v165 only correlates receipt aliases bound to the attempt message ID', async () => {
  const f = await fixture('v165');
  await f.run('old');
  const get = await f.activate('rerun');
  await f.tick();
  const { batchId } = await get();
  const attempt = (await f.store.find(`test:${WORKFLOW}`, batchId))!.batch.items[0].attempt!;
  const receipt = '9cb86fb1-4cab-4c41-8172-f432de7211e3';
  const plan = `agent:main:session:${receipt}:user:owner`;
  await f.run('unrelated', { session: receipt, started: EPOCH, completed: EPOCH, status: 'succeeded' });
  await expect(f.source.observe('rerun', WORKFLOW, { ...attempt, sessionId: plan, messageId: receipt }, null))
    .resolves.toEqual({ state: 'unknown', newFlowId: null });
  await expect(f.source.observe('rerun', WORKFLOW, { ...attempt, sessionId: plan }, null))
    .resolves.toEqual({ state: 'pending', newFlowId: null });
});

const wholeRange = { ...RANGE, maxRounds: 1, executionScope: 'range' } as const;

it.each(['retry', 'rerun'] as const)('OpenClaw batch %s sends once per eligible item, without observing the run', async mode => {
  const f = await fixture('v165');
  await f.run('older'); await f.node('older');
  for (let i = 0; i < MAX_RECOVERY_ITEMS - 1; i++) await f.run(`skip-${i}`, { omitEvidence: true });
  await f.run('original'); await f.node('original');
  const recovery = f.openclawWorker();
  const observe = vi.spyOn(f.source, 'observe');
  expect(await recovery.capabilities()).toEqual({ allowed: true, singleRoundOnly: true, entireRange: true, deliveryMode: 'openclaw-message' });
  await expect(recovery.preview(WORKFLOW, ACTOR, { ...RANGE, mode })).rejects.toMatchObject({ code: 'RECOVERY_MANUAL_ONLY' });
  const { previewId } = await recovery.preview(WORKFLOW, ACTOR, { ...wholeRange, mode });
  await recovery.activate(WORKFLOW, ACTOR, previewId);
  await f.rangeWorker().tick();
  expect(f.sender).not.toHaveBeenCalled();
  await Promise.all([recovery.tick(), f.openclawWorker().tick()]);
  expect(f.sender).toHaveBeenCalledOnce();
  expect(f.sender.mock.calls[0][0]).toMatchObject({ botId: BOT,
    ...(mode === 'retry' ? { sessionId: 'original-session', message: '/workflow retry --flowId original --node content-analysis' }
      : { sessionId: null, message: '/workflow run monthly-review --account demo-account "run inputs"' }),
    retryTransientErrors: false, requireExplicitAcknowledgement: true });
  expect((await recovery.get(WORKFLOW, previewId)).items[0]).toMatchObject({ status: 'sent', detail: '已发送', newFlowId: null });
  for (let i = 0; i < 4; i++) await recovery.tick();
  expect(await recovery.get(WORKFLOW, previewId)).toMatchObject({ status: 'completed', currentRound: 1, nextRoundAt: null,
    range: { page: 2, previous: { sent: 1, succeeded: 0, skipped: MAX_RECOVERY_ITEMS - 1 } },
    items: [{ flowId: 'older', status: 'sent', newFlowId: null }] });
  expect(f.sender).toHaveBeenCalledTimes(2);
  expect(observe).not.toHaveBeenCalled();
});

it('does not advance an older awaiting batch with the OpenClaw message worker', async () => {
  const f = await fixture('v165');
  await f.run('original'); await f.node('original');
  const get = await f.activate();
  await f.tick();
  const observe = vi.spyOn(f.source, 'observe');
  await f.openclawWorker().tick();
  expect((await get()).items[0]).toMatchObject({ status: 'awaiting' });
  expect(f.sender).toHaveBeenCalledOnce();
  expect(observe).not.toHaveBeenCalled();
});

it.each(['rejected', 'uncertain'] as const)('OpenClaw batch shows %s delivery separately and never sends it again', async failureKind => {
  const f = await fixture('v165');
  await f.run('original'); await f.node('original');
  const recovery = f.openclawWorker();
  const { previewId } = await recovery.preview(WORKFLOW, ACTOR, wholeRange);
  await recovery.activate(WORKFLOW, ACTOR, previewId);
  f.sender.mockResolvedValueOnce({ ok: false, failureKind });
  await recovery.tick(); await recovery.tick();
  f.step(OBSERVATION_TIMEOUT_MS);
  await recovery.tick();
  expect(await recovery.get(WORKFLOW, previewId)).toMatchObject({ status: 'completed', currentRound: 1, nextRoundAt: null,
    items: [{ status: failureKind === 'rejected' ? 'failed' : 'unknown', newFlowId: null }] });
  expect(f.sender).toHaveBeenCalledOnce();
});

it.each(['retry', 'rerun'] as const)('v165 %s: one confirmation drains three pages without resending or widening the scope', async mode => {
  const f = await fixture('v165');
  const recovery = f.rangeWorker();
  await f.run('older-running', { status: 'running' }); await f.node('older-running');
  await f.run('last-page'); await f.node('last-page');
  // Identical completion timestamps across cursor boundaries; the middle page is entirely ineligible.
  for (let i = 0; i < 2 * MAX_RECOVERY_ITEMS - 1; i++) await f.run(`skip-${i}`, { omitEvidence: true });
  await f.run('first-page'); await f.node('first-page');
  await f.run('case-decoy', { workflow: WORKFLOW.toUpperCase() });
  const input = { ...wholeRange, mode, to: new Date(EPOCH_MS + 600_000).toISOString() };
  expect(await recovery.capabilities()).toMatchObject({ allowed: true, singleRoundOnly: true, entireRange: true });
  await expect(f.service.preview(WORKFLOW, ACTOR, input)).rejects.toMatchObject({ status: 400 });
  await expect(recovery.preview(WORKFLOW, ACTOR, { ...input, maxRounds: 2 })).rejects.toMatchObject({ status: 400 });
  const { executionScope: _executionScope, ...fixedPreview } = input;
  await expect(recovery.preview(WORKFLOW, ACTOR, fixedPreview)).rejects.toMatchObject({ status: 413 });
  const preview = await recovery.preview(WORKFLOW, ACTOR, input);
  const get = () => recovery.get(WORKFLOW, preview.previewId);
  expect(preview).toMatchObject({ range: { hasMore: true } });
  expect(preview.items).toHaveLength(MAX_RECOVERY_ITEMS);
  expect(preview.items.filter(item => item.status === 'ready').map(item => item.flowId)).toEqual(['first-page']);
  await recovery.tick(); expect(f.sender).not.toHaveBeenCalled();
  await expect(recovery.activate(WORKFLOW, 'other-admin', preview.previewId)).rejects.toMatchObject({ status: 404 });
  const confirmed = await Promise.all([recovery.activate(WORKFLOW, ACTOR, preview.previewId),
    f.rangeWorker().activate(WORKFLOW, ACTOR, preview.previewId)]);
  expect(confirmed.map(batch => batch.batchId)).toEqual([preview.previewId, preview.previewId]);
  f.sender.mockRejectedValueOnce(new Error('lost receipt'));
  await Promise.all([recovery.tick(), f.rangeWorker().tick()]);
  expect(f.sender).toHaveBeenCalledTimes(1);
  expect((await get()).items[0]).toMatchObject({ status: 'unknown' });
  f.step(75_000);
  await f.db.exec(`UPDATE flow_runs SET completed_at = ?, status = 'failed' WHERE flow_id = 'older-running'`, [EPOCH + 70]);
  await f.db.exec(`UPDATE flow_runs SET completed_at = ?, retry_epoch = 1 WHERE flow_id = 'first-page'`, [EPOCH - 30]);
  await f.run('new-backdated'); await f.node('new-backdated');
  await Promise.all([recovery.tick(), f.rangeWorker().tick()]);
  expect(await get()).toMatchObject({ status: 'running', currentRound: 1,
    range: { page: 2, hasMore: true, previous: { scanned: MAX_RECOVERY_ITEMS, skipped: MAX_RECOVERY_ITEMS - 1, unknown: 1 } } });
  expect((await get()).items.every(item => item.status === 'skipped')).toBe(true);
  await f.rangeWorker().tick();
  expect(await get()).toMatchObject({ status: 'running', currentRound: 1,
    range: { page: 3, hasMore: false, previous: { scanned: 2 * MAX_RECOVERY_ITEMS, skipped: 2 * MAX_RECOVERY_ITEMS - 1 } },
    items: [{ status: 'queued', flowId: 'last-page' }] });
  await Promise.all([recovery.tick(), f.rangeWorker().tick()]);
  expect(f.sender).toHaveBeenCalledTimes(2);
  const second = f.sender.mock.calls[1][0];
  expect(second.messageId).not.toBe(f.sender.mock.calls[0][0].messageId);
  f.step(5_000);
  if (mode === 'retry') {
    expect(second.message).toContain('--flowId last-page');
    await f.completedRetry('last-page', 1, 'failed', second.messageId);
  } else {
    expect(second.message).toContain('/workflow run monthly-review');
    await f.run('actual-new-run', { session: second.messageId, started: EPOCH + 76, completed: EPOCH + 77 });
  }
  for (let i = 0; i < 4; i++) await f.rangeWorker().tick();
  expect(await get()).toMatchObject({ status: 'completed', currentRound: 1, nextRoundAt: null,
    items: [{ status: 'failed', flowId: 'last-page', newFlowId: mode === 'rerun' ? 'actual-new-run' : null }] });
  expect(f.sender).toHaveBeenCalledTimes(2);
  expect(JSON.stringify(await get())).not.toMatch(/beforeId|original-session|fingerprint/);
});

it('allows confirming an all-skipped first page and stopping while the worker scans the next page', async () => {
  const f = await fixture('v165');
  const recovery = f.rangeWorker();
  await f.run('second-page'); await f.node('second-page');
  for (let i = 0; i < MAX_RECOVERY_ITEMS; i++) await f.run(`skip-${i}`, { omitEvidence: true });
  const preview = await recovery.preview(WORKFLOW, ACTOR, wholeRange);
  expect(preview.range?.hasMore).toBe(true);
  expect(preview.items.every(item => item.status === 'skipped')).toBe(true);
  expect(await recovery.activate(WORKFLOW, ACTOR, preview.previewId)).toMatchObject({ status: 'running' });
  const candidates = f.source.rangeCandidates.bind(f.source);
  let scanned!: () => void;
  let release!: () => void;
  const found = new Promise<void>(resolve => { scanned = resolve; });
  const hold = new Promise<void>(resolve => { release = resolve; });
  vi.spyOn(f.source, 'rangeCandidates').mockImplementationOnce(async (...args) => {
    const result = await candidates(...args);
    scanned();
    await hold;
    return result;
  });
  const pending = recovery.tick();
  await found;
  try {
    expect(await recovery.stop(WORKFLOW, preview.previewId)).toMatchObject({ status: 'stopped' });
  } finally { release(); await pending; }
  await f.rangeWorker().tick();
  expect(await recovery.get(WORKFLOW, preview.previewId)).toMatchObject({ status: 'stopped', range: { page: 1 } });
  expect(f.sender).not.toHaveBeenCalled();
});

it('paginates on exact BIGINT ids above JS safe integers', async () => {
  const f = await fixture('v165');
  await f.run('smaller', { omitEvidence: true }); await f.run('larger', { omitEvidence: true });
  await f.db.exec(`UPDATE flow_runs SET id = 9007199254740992 WHERE flow_id = 'smaller'`);
  await f.db.exec(`UPDATE flow_runs SET id = 9007199254740993 WHERE flow_id = 'larger'`);
  const [first] = await f.source.rangeCandidates(WORKFLOW, EPOCH - 60, EPOCH, 1);
  expect(first).toMatchObject({ id: '9007199254740993', target: { flowId: 'larger' } });
  expect(await f.source.rangeCandidates(WORKFLOW, EPOCH - 60, EPOCH, 1, first.id))
    .toMatchObject([{ id: '9007199254740992', target: { flowId: 'smaller' } }]);
});

it('refuses to send if Stop lands during asynchronous transport preparation', async () => {
  const f = await fixture('v165');
  await f.run('original'); await f.node('original');
  const recovery = f.rangeWorker();
  const { previewId } = await recovery.preview(WORKFLOW, ACTOR, wholeRange);
  await recovery.activate(WORKFLOW, ACTOR, previewId);
  const post = vi.fn();
  let entered!: () => void;
  let release!: () => void;
  const inTransport = new Promise<void>(resolve => { entered = resolve; });
  const hold = new Promise<void>(resolve => { release = resolve; });
  f.sender.mockImplementationOnce(async input => {
    entered();
    await hold;
    if (!input.authorizeSend || !await input.authorizeSend()) return { ok: false, failureKind: 'uncertain' };
    post();
    return { ok: true, messageId: input.messageId, sessionId: input.sessionId! };
  });
  const sending = recovery.tick();
  await inTransport;
  try { await recovery.stop(WORKFLOW, previewId); }
  finally { release(); await sending; }
  await f.rangeWorker().tick();
  expect(post).not.toHaveBeenCalled();
  expect(await recovery.get(WORKFLOW, previewId)).toMatchObject({ status: 'stopped', items: [{ status: 'stopped' }] });
});
