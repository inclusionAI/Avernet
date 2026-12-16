import { generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { rateLimit } from 'express-rate-limit';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { runRecoveryLaunchOriginVersion } from '@avernet/clawweb-shared/server/schema-run-recovery-batch';
import { FlowEventRepository } from '@avernet/workflow/server/repositories/event-repository';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { NodeExecutionRepository } from '@avernet/workflow/server/repositories/node-execution-repository';
import { RECOVERY_LAUNCH_EVENT } from '@avernet/workflow/server/repositories/run-recovery-launch-evidence';
import { createRunRecoveryActions, type RecoverySender } from '@avernet/workflow/server/services/run-recovery-action';
import { createRunRecoveryBatchBindings } from '@avernet/workflow/server/services/run-recovery-batch/bindings';
import { RunRecoveryBatchService } from '@avernet/workflow/server/services/run-recovery-batch/service';
import { createInternalEventsRouter } from '@avernet/workflow/server/routes/internal/events';
import { createInternalNodeExecutionsRouter } from '@avernet/workflow/server/routes/internal/node-executions';
import { createInternalRunsRouter } from '@avernet/workflow/server/routes/internal/runs';
import { createInternalEngineAuth } from '../internal-engine-auth.js';

const BOT = 'review-bot:owner';
const WORKFLOW = 'monthly-review';
const FLOW = 'original-flow';
const NODE = 'content-analysis';
const SESSION_ID = '3d71678a-c6e6-4992-9820-968fd3819e39';
const session = (id: string) => `agent:main:session:${id}:user:owner`;
const STARTED = 1_790_000_000;
const COMPLETE = STARTED + 5;
const KEY = generateKeyPairSync('ed25519');
const UNUSED_FIXTURE_VALUE = randomUUID();
const BODY = {
  flow_id: FLOW, workflow_id: WORKFLOW, status: 'running', triggered_by: 'workflow', started_at: STARTED, node_count: 1,
  origin_bot_id: BOT, origin_session_id: SESSION_ID, origin_session_key: session(SESSION_ID),
  input_json: '{"message":"review input"}', params_json: '{}',
  credentials_json: JSON.stringify({ BOT_ID: 'review-bot', OWNER_ID: 'owner', STAGE: 'verify', EXTRA_METADATA: UNUSED_FIXTURE_VALUE }),
};
const cleanups: Array<() => Promise<void>> = [];
afterEach(async () => { for (const close of cleanups.splice(0).reverse()) await close(); });

async function fixture(mode: 'record' | 'legacy' | 'public' = 'record') {
  const db = new SqliteDatabase(new Database(':memory:'));
  cleanups.push(() => db.close());
  await runMigrations(db, 'sqlite', undefined, mode === 'public' ? {} : { runRecoveryLaunchOrigin: 'omit' });
  const runs = new FlowRunRepository(db, mode === 'public' ? undefined : mode === 'record'
    ? { captureLaunchOrigin: false, recordLaunchOriginEvent: true } : { captureLaunchOrigin: false });
  const nodes = new NodeExecutionRepository(db);
  const events = new FlowEventRepository(db);
  const app = express();
  app.use(express.json());
  const engineRateLimit = rateLimit({ windowMs: 60_000, limit: 20 });
  const engineAuth = createInternalEngineAuth({
    environment: 'prod',
    publicKeyB64: KEY.publicKey.export({ type: 'spki', format: 'der' }).toString('base64'),
  });
  app.use('/api/internal/runs', engineRateLimit, engineAuth, createInternalRunsRouter(runs, nodes));
  app.use('/api/internal/events', engineRateLimit, engineAuth, createInternalEventsRouter(events));
  app.use('/api/internal/node-executions', engineRateLimit, engineAuth, createInternalNodeExecutionsRouter(nodes));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  cleanups.push(() => new Promise<void>(resolve => server.close(() => resolve())));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/internal`;
  async function request(method: 'POST' | 'PUT', path: string, input: unknown, signed = true) {
    const body = JSON.stringify(input);
    const time = String(Date.now());
    return fetch(base + path, { method, body, headers: { 'content-type': 'application/json', ...(signed ? {
      'x-timestamp': time, 'x-signature': sign(null, Buffer.from(`${time}.${body}`), KEY.privateKey).toString('base64'),
    } : {}) } });
  }
  const sender = vi.fn<RecoverySender>(async input => ({ ok: true, messageId: input.messageId,
    sessionId: input.sessionId ?? session(input.messageId) }));
  const reader = mode === 'public' ? runs : new FlowRunRepository(db, { captureLaunchOrigin: false });
  const actions = createRunRecoveryActions({ flowRunRepo: reader, nodeExecRepo: nodes,
    supportsFencedRetry: (bot, stage) => bot === BOT && stage === 'verify', sendIntervention: sender });
  const register = (patch = {}, signed = true) => request('POST', '/runs', { ...BODY, ...patch }, signed);
  const complete = (flowId = FLOW, status = 'failed', at = COMPLETE) => request('PUT', `/runs/${flowId}/completion`,
    { status, completed_at: at, retry_epoch: 0 });
  const failedNode = () => request('POST', '/node-executions', { flow_id: FLOW, workflow_id: WORKFLOW,
    node_id: NODE, status: 'failed', started_at: STARTED, completed_at: COMPLETE });
  const evidence = () => db.query<{ event_id: string; data_json: string }>(
    'SELECT event_id, data_json FROM flow_events WHERE event_type = ?', [RECOVERY_LAUNCH_EVENT]);
  return { db, request, register, complete, failedNode, reader, runs, evidence, events, actions, sender };
}

const retry = { mode: 'retry', nodeId: NODE, expectedEpoch: 0, flowId: FLOW, requestId: 'manual-request' } as const;

it('registers a normal signed engine run without a checkpoint and dispatches single retry to the full original session key', async () => {
  const f = await fixture();
  expect(await f.db.query("SELECT name FROM pragma_table_info('flow_runs') WHERE name = 'launch_origin_json'")).toEqual([]);
  expect(await f.db.query('SELECT version FROM schema_version WHERE version = ?', [runRecoveryLaunchOriginVersion])).toEqual([]);
  expect((await f.register({}, false)).status).toBe(401);
  expect(await f.reader.findFullByFlowIdStrict(FLOW)).toBeNull();
  expect(await f.evidence()).toEqual([]);
  const registration = await f.register({ launch_origin_json: 'injected', recovery_launch_origin_digest: 'injected' });
  expect(registration.status).toBe(201);
  expect((await registration.json()).data).toMatchObject({ state_json: null });
  const [event] = await f.evidence();
  expect(JSON.parse(event.data_json)).toEqual({ digest: expect.stringMatching(/^[a-f0-9]{64}$/) });
  expect(event.data_json).not.toContain(UNUSED_FIXTURE_VALUE);
  expect(event.data_json).not.toMatch(/review-bot|agent:main|review input/);
  expect(await f.events.findByFlowId(FLOW)).toEqual([]);
  expect(await f.runs.findFullByFlowId(FLOW)).not.toHaveProperty('recovery_launch_origin_digest');
  expect((await f.failedNode()).status).toBe(201);
  expect((await f.complete()).status).toBe(200);
  const prepared = await f.actions.prepare(retry);
  expect(f.sender).not.toHaveBeenCalled();
  expect(await f.actions.dispatch(prepared)).toMatchObject({ outcome: 'accepted' });
  expect(f.sender).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ botId: BOT, sessionId: session(SESSION_ID),
    retryTransientErrors: false, message: `/workflow retry --node ${NODE} --flowId ${FLOW} --recovery-epoch 0 --reason cortex-recovery:manual-request` }));
});

it.each(['workflow', 'facade:monthly_review'])('captures the existing pending OpenClaw root registration (%s)', async triggered_by => {
  const f = await fixture();
  const state_json = JSON.stringify({ workflowId: WORKFLOW, recoveryEpoch: 0,
    originBotId: BOT, originSessionId: SESSION_ID, originSessionKey: session(SESSION_ID) });
  const message = 'review input';
  const registration = { status: 'pending', engine: 'openclaw', triggered_by, state_json,
    parent_flow_id: null, root_flow_id: null, params_json: JSON.stringify({ region: 'east' }),
    input_json: JSON.stringify({ command: triggered_by === 'workflow' ? message : '/monthly_review east',
      message, hasMessage: true, fileCount: 0 }) };
  expect((await f.register(registration, false)).status).toBe(401);
  expect(await f.evidence()).toEqual([]);
  const response = await f.register(registration);
  expect(response.status).toBe(201);
  expect((await response.json()).data).toMatchObject({ status: 'pending', engine: 'openclaw', state_json });
  expect(await f.evidence()).toHaveLength(1);
  expect((await f.request('PUT', `/runs/${FLOW}/status`, { status: 'running', retry_epoch: 0 })).status).toBe(200);
  expect((await f.failedNode()).status).toBe(201);
  expect((await f.complete()).status).toBe(200);
  const actions = createRunRecoveryActions({ flowRunRepo: f.reader, nodeExecRepo: new NodeExecutionRepository(f.db),
    deliveryMode: 'openclaw-message', resolveSender: async () => f.sender });
  expect(await actions.dispatch(await actions.prepare(retry))).toMatchObject({ outcome: 'sent' });
  expect(f.sender).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId: session(SESSION_ID),
    message: `/workflow retry --flowId ${FLOW} --node ${NODE}` }));
  const rerun = await actions.prepare({ mode: 'rerun', flowId: FLOW, requestId: 'rerun-request' });
  expect(await actions.dispatch(rerun)).toMatchObject({ outcome: 'sent', sessionId: session('rerun-request') });
  expect(f.sender).toHaveBeenLastCalledWith(expect.objectContaining({ sessionId: null,
    message: `/workflow run ${WORKFLOW} --region east "${message}"` }));
});

it.each([
  { engine: 'teclaw' }, { engine: null }, { triggered_by: 'cli' }, { parent_flow_id: 'parent', root_flow_id: 'parent' },
])('does not widen pending launch evidence to %j', async patch => {
  const f = await fixture();
  expect((await f.register({ status: 'pending', engine: 'openclaw', ...patch })).status).toBe(201);
  expect(await f.evidence()).toEqual([]);
});

it.each(['legacy', 'public'] as const)('does not change pending registration for the %s writer', async mode => {
  const f = await fixture(mode);
  expect((await f.register({ status: 'pending', engine: 'openclaw' })).status).toBe(201);
  expect(await f.evidence()).toEqual([]);
  expect((await f.reader.findFullByFlowIdStrict(FLOW))?.launch_origin_json ?? null).toBeNull();
});

it('observes the actual new run registered without state_json after one manually confirmed rerun', async () => {
  const f = await fixture();
  expect((await f.register()).status).toBe(201);
  expect((await f.complete()).status).toBe(200);
  const { store, source } = createRunRecoveryBatchBindings(f.db, { launchOrigin: 'legacy-no-column' });
  const now = (COMPLETE + 3) * 1000;
  const batch = new RunRecoveryBatchService({ store, source, actions: f.actions, environment: 'fixture', enabled: true, now: () => now });
  const preview = await batch.preview(WORKFLOW, 'owner', { mode: 'rerun', maxRounds: 1, intervalSeconds: 60,
    from: new Date(STARTED * 1000).toISOString(), to: new Date(now).toISOString() });
  await batch.tick();
  expect(f.sender).not.toHaveBeenCalled();
  await batch.activate(WORKFLOW, 'owner', preview.previewId);
  await batch.tick();
  expect(f.sender).toHaveBeenCalledTimes(1);
  const [{ messageId, sessionId }] = f.sender.mock.calls[0];
  expect(sessionId).toBeNull();
  expect((await f.register({ flow_id: 'new-flow', started_at: now / 1000,
    origin_session_id: messageId, origin_session_key: session(messageId) })).status).toBe(201);
  expect((await f.complete('new-flow', 'succeeded', now / 1000)).status).toBe(200);
  await batch.tick();
  await batch.tick();
  expect(await batch.get(WORKFLOW, preview.previewId)).toMatchObject({ status: 'completed', currentRound: 1,
    items: [{ status: 'succeeded', flowId: FLOW, newFlowId: 'new-flow' }] });
  expect(f.sender).toHaveBeenCalledTimes(1);
});

it.each(['legacy', 'record'] as const)('cannot create or change trusted launch evidence through ordinary writes (%s)', async mode => {
  const f = await fixture(mode);
  expect((await f.register()).status).toBe(201);
  const before = await f.evidence();
  const forgedKey = 'different-session';
  expect(await f.runs.updateSessionInfo(FLOW, { originSessionId: forgedKey, originSessionKey: forgedKey })).toBe(true);
  const response = await f.request('PUT', `/runs/${FLOW}/state`, { state_json: JSON.stringify({ workflowId: WORKFLOW,
    originBotId: BOT, originSessionId: forgedKey, originSessionKey: forgedKey, recovery_launch_origin_digest: 'injected' }) });
  expect(response.status).toBe(200);
  const payload = { flow_id: FLOW, workflow_id: WORKFLOW, data_json: '{"digest":"forged"}' };
  expect((await f.request('POST', '/events', { ...payload, event_id: 'generic', event_type: RECOVERY_LAUNCH_EVENT })).ok).toBe(false);
  expect((await f.request('POST', '/events', { ...payload, event_id: 'CORTEX-LAUNCH-ORIGIN:V1:forged', event_type: 'node_progress' })).ok).toBe(false);
  // A replayed registration reconciles the existing row as a read-back: it reconciles
  // the row as it exists after the ordinary session rewrite instead of failing the
  // duplicate, and it must stay a no-op for launch evidence. The evidence equality
  // below owns that invariant; the reconciliation writes neither row nor event.
  const replay = await f.register({ origin_session_id: forgedKey, origin_session_key: forgedKey });
  expect(replay.status).toBe(200);
  expect(await f.evidence()).toEqual(before);
  // The ORIGINAL registration message re-delivered after the session rewrite
  // reconciles the same way: its origin tuple drifted from the rewritten
  // columns, but origin is mutable state, never replay identity.
  const originalReplay = await f.register();
  expect(originalReplay.status).toBe(200);
  expect(await f.evidence()).toEqual(before);
  expect((await f.failedNode()).status).toBe(201);
  expect((await f.complete()).status).toBe(200);
  expect(await f.evidence()).toEqual(before);
  await expect(f.actions.prepare(retry)).rejects.toMatchObject({ code: 'invalid_source' });
  expect(f.sender).not.toHaveBeenCalled();
});

it('fails registration atomically if its event cannot be written', async () => {
  const f = await fixture();
  await f.db.exec(`CREATE TRIGGER reject_launch_record BEFORE INSERT ON flow_events
    WHEN NEW.event_type = '${RECOVERY_LAUNCH_EVENT}' BEGIN SELECT RAISE(ABORT, 'event rejected'); END`);
  expect((await f.register()).status).toBe(500);
  expect(await f.runs.findFullByFlowId(FLOW)).toBeNull();
  expect(await f.evidence()).toEqual([]);
  await f.db.exec('DROP TRIGGER reject_launch_record');
  expect((await f.register()).status).toBe(201);
  expect(await f.evidence()).toHaveLength(1);
});

it('keeps a unique violation from the launch evidence write a write failure, not a replay', async () => {
  const f = await fixture();
  await f.db.exec('CREATE TABLE dup_probe (k TEXT UNIQUE)');
  await f.db.exec(`INSERT INTO dup_probe VALUES ('taken')`);
  // A unique-key error raised INSIDE the registration transaction but not by
  // the flow_runs INSERT must keep the write-failure classification: only
  // the flow_runs INSERT is the duplicate-registration idempotence point.
  await f.db.exec(`CREATE TRIGGER evidence_unique_probe BEFORE INSERT ON flow_events
    WHEN NEW.event_type = '${RECOVERY_LAUNCH_EVENT}' BEGIN INSERT INTO dup_probe VALUES ('taken'); END`);
  expect((await f.register()).status).toBe(500);
  expect(await f.runs.findFullByFlowId(FLOW)).toBeNull();
  expect(await f.evidence()).toEqual([]);
  await f.db.exec('DROP TRIGGER evidence_unique_probe');
  expect((await f.register()).status).toBe(201);
  expect(await f.evidence()).toHaveLength(1);
});

it('does not let an old event authorize a later incarnation of the same flow ID', async () => {
  const f = await fixture();
  expect((await f.register()).status).toBe(201);
  const original = await f.reader.findFullByFlowIdStrict(FLOW);
  expect(original?.recovery_launch_origin_digest).toMatch(/^[a-f0-9]{64}$/);
  await f.db.exec('DELETE FROM flow_runs WHERE flow_id = ?', [FLOW]); // Simulate an orphaned event after retention.
  const legacy = new FlowRunRepository(f.db, { captureLaunchOrigin: false });
  expect(await legacy.insert({ flowId: FLOW, workflowId: WORKFLOW, status: 'running', startedAt: STARTED,
    originBotId: BOT, originSessionId: SESSION_ID, originSessionKey: session(SESSION_ID) }, { engineLaunch: true })).toBe(true);
  const replacement = await f.reader.findFullByFlowIdStrict(FLOW);
  expect(replacement?.id).not.toBe(original?.id);
  expect(replacement?.recovery_launch_origin_digest).toBeNull();
  expect(await f.evidence()).toHaveLength(1);
});

it('leaves public registration on its v166 launch column', async () => {
  const f = await fixture('public');
  expect((await f.register()).status).toBe(201);
  expect(await f.evidence()).toEqual([]);
  const run = await f.reader.findFullByFlowIdStrict(FLOW);
  expect(JSON.parse(run!.launch_origin_json!)).toEqual({ botId: BOT, sessionId: SESSION_ID, sessionKey: session(SESSION_ID) });
  expect(run).not.toHaveProperty('recovery_launch_origin_digest');
});
