import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createHash, generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { once } from 'node:events';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { rateLimit } from 'express-rate-limit';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { NodeExecutionRepository } from '@avernet/workflow/server/repositories/node-execution-repository';
import { createInternalNodeExecutionsRouter } from '@avernet/workflow/server/routes/internal/node-executions';
import { RunRecoveryBatchRepository } from '@avernet/workflow/server/repositories/run-recovery-batch-repository';
import { createRunRecoveryActions } from '@avernet/workflow/server/services/run-recovery-action';
import { RunRecoveryBatchSource } from '@avernet/workflow/server/services/run-recovery-batch/source';
import type { ClawWebLifecycle } from '../bootstrap.js';

const state = vi.hoisted(() => ({ db: null as IDatabase | null, publicKeyB64: '' }));
vi.mock('@avernet/clawweb-shared/server/db', async original => ({
  ...await original<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
  resolveSignatureConfig: () => ({ publicKeyB64: state.publicKeyB64 }),
  resolveFlowControlConfig: () => ({ enabled: true,
    queueGuard: { enabled: true, maxQueueSize: 20, maxEnqueuePerFlow: 1, activeStatuses: ['waiting'] } }),
}));
// Isolate engines/providers, not the real HTTP routers, permissions or migrated storage.
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return { createInsightRuntime: () => ({ service: {} }), createInsightManagementRuntime: () => ({ router: Router() }), createInsightRouter: () => Router(), createSessionRecoveryRouter: () => Router() };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';

const keys = generateKeyPairSync('ed25519');
const publicKeyB64 = keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
const insert = { flow_id: 'engine-parent', workflow_id: 'parent-workflow', status: 'running', started_at: 1, state_json: '{}' };
const permission = { botId: 'engine', botOwnerId: 'owner', workflowId: 'child-workflow', permission: 'execute' };
let raw: Database.Database;
let lifecycle: ClawWebLifecycle | void;
let base: string;
function signed(body?: unknown) {
  const timestamp = String(Date.now());
  return { 'X-Timestamp': timestamp, 'X-Signature': sign(null, Buffer.from(`${timestamp}.${body === undefined ? '' : JSON.stringify(body)}`), keys.privateKey).toString('base64') };
}
async function start(environment: 'dev' | 'pre' | 'prod', key = '', options: Parameters<typeof createClawWebBootstrap>[0] = {}) {
  state.publicKeyB64 = key;
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap(options).start({ environment, profile: 'public', config: {}, configSources: [] });
  if (!server!.listening) await once(server!, 'listening');
  base = `http://127.0.0.1:${(server!.address() as { port: number }).port}/api/internal`;
}
function post(path: string, body: unknown, headers: Record<string, string> = {}) {
  return fetch(base + path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) });
}
beforeEach(async () => {
  state.publicKeyB64 = ''; raw = new Database(':memory:'); state.db = new SqliteDatabase(raw);
  vi.stubEnv('PORT', '0');
  await runMigrations(state.db, 'sqlite');
  raw.exec(`INSERT INTO bot_workflow_permissions (bot_id,bot_owner_id,workflow_id,env,can_view,can_execute,can_edit)
    VALUES ('engine','owner','child-workflow','dev',1,1,0);`);
});
afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  if (state.db) await state.db.close(); state.db = null;
  vi.restoreAllMocks(); vi.unstubAllEnvs();
});

it('mounts only the requested internal routers for unsigned dev socket-loopback clients', async () => {
  await start('dev');
  expect((await post('/runs', insert)).status).toBe(201);
  expect(raw.prepare('SELECT status FROM flow_runs WHERE flow_id=?').get('engine-parent')).toEqual({ status: 'running' });
  const group = await fetch(base + '/runs/engine-parent/fanouts/group'); expect(group.status).toBe(200);
  expect(await group.json()).toMatchObject({ success: true, data: { group: null, parentStatus: 'running' } });
  const permissions = await post('/bot-workflow-permissions/check', permission); expect(permissions.status).toBe(200);
  expect(await permissions.json()).toEqual({ allowed: true, hasRecords: true });
  const reads = await post('/reads/workflows', { botOwnerId: 'owner', botId: 'engine' });
  expect(reads.status).toBe(200);
  expect(await reads.json()).toEqual({ success: true, data: [] });
  expect((await fetch(base + '/workflows')).status).toBe(404);
  expect((await fetch(base + '/scheduled-triggers/due')).status).toBe(404);
});
it.each(['pre', 'prod'] as const)('rejects all engine requests without a configured key in %s, even from loopback', async environment => {
  await start(environment);
  expect((await post('/runs', insert)).status).toBe(503);
  expect((await post('/bot-workflow-permissions/check', permission)).status).toBe(503);
  expect((await fetch(base + '/runs/engine-parent')).status).toBe(503);
  expect(raw.prepare('SELECT COUNT(*) AS count FROM flow_runs').get()).toEqual({ count: 0 });
});
it.each(['dev', 'prod'] as const)('requires real signatures on both mounted routers when a key is configured in %s', async environment => {
  await start(environment, publicKeyB64);
  expect((await post('/runs', insert, { 'X-User-Id': 'admin', 'X-Forwarded-For': '127.0.0.1' })).status).toBe(401);
  expect((await post('/bot-workflow-permissions/check', permission)).status).toBe(401);
  expect((await post('/reads/workflows', { botOwnerId: 'owner', botId: 'engine' })).status).toBe(401);
  expect((await post('/runs', { ...insert, status: 'failed' }, signed(insert))).status).toBe(401);
  expect(raw.prepare('SELECT COUNT(*) AS count FROM flow_runs').get()).toEqual({ count: 0 });
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  const read = await fetch(base + '/runs/engine-parent/fanouts/group', { headers: signed() });
  expect(read.status).toBe(200); expect(await read.json()).toMatchObject({ success: true, data: { parentStatus: 'running' } });
  const check = await post('/bot-workflow-permissions/check', permission, signed(permission));
  expect(check.status).toBe(200); expect(await check.json()).toEqual({ allowed: true, hasRecords: true });
  const reads = { botOwnerId: 'owner', botId: 'engine' };
  const readList = await post('/reads/workflows', reads, signed(reads));
  expect(readList.status).toBe(200); expect(await readList.json()).toEqual({ success: true, data: [] });
});
it('does not fall back to unsigned dev mode when the configured public key is invalid', async () => {
  await start('dev', 'not-an-ed25519-key');
  expect((await post('/runs', insert)).status).toBe(503);
  expect((await post('/bot-workflow-permissions/check', permission)).status).toBe(503);
  expect(raw.prepare('SELECT COUNT(*) AS count FROM flow_runs').get()).toEqual({ count: 0 });
});

const WORKFLOW = 'fixture-workflow';
const BOT = 'fixture-bot:owner';
const ID = '74313981-7237-45c3-a949-a899b959afc2';
const KEY = `agent:main:session:${ID}:user:owner`;
const NODE = 'review';
const FLOW = 'taskguard-run';
const STARTED = 1_796_176_800;
const PARAMS = { account: '00042' };
const LAUNCH = {
  flow_id: FLOW, workflow_id: WORKFLOW, status: 'running', triggered_by: 'workflow', started_at: STARTED,
  origin_bot_id: BOT, origin_session_id: ID, origin_session_key: KEY,
  credentials_json: JSON.stringify({ BOT_ID: "fixture-bot", OWNER_ID: "owner", BOT_TYPE: "service", STAGE: "verify" }),
  input_json: '{"command":"review this fixture","message":"review this fixture","fileCount":0,"hasMessage":true}',
  params_json: JSON.stringify(PARAMS),
};
const FINISHED = {
  status: 'failed', retry_epoch: 0, completed_at: STARTED + 1,
  input_json: JSON.stringify({ message: 'review this fixture', params: PARAMS, fileCount: 0 }),
};

async function recoveryFixture() {
  await start('prod', publicKeyB64);
  const db = state.db!;
  const runs = new FlowRunRepository(db);
  const nodes = new NodeExecutionRepository(db);
  // Use the production route mounted by the bootstrap, with the TaskGuard
  // wire shape covered independently in TaskGuard's own package tests.
  const request = (method: 'GET' | 'POST' | 'PUT', path: string, body?: unknown, authenticate = true) =>
    fetch(`${base}/runs${path}`, { method, headers: {
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...(authenticate ? signed(body) : {}),
    }, body: body === undefined ? undefined : JSON.stringify(body) });
  const register = () => request('POST', '', LAUNCH);
  const complete = (body = FINISHED) => request('PUT', `/${FLOW}/completion`, body);
  const sender = vi.fn();
  const actions = createRunRecoveryActions({ flowRunRepo: runs, nodeExecRepo: nodes,
    supportsFencedRetry: () => true, sendIntervention: sender });
  return { db, runs, nodes, request, register, complete, actions, sender };
}

it('captures launch origin on real signed TaskGuard registration without copying the credential-bearing native checkpoint', async () => {
  const f = await recoveryFixture();
  expect((await f.request('POST', '', LAUNCH, false)).status).toBe(401);
  expect(await f.runs.findFullByFlowIdStrict(FLOW)).toBeNull();
  expect((await f.register()).status).toBe(201);
  const captured = await f.runs.findFullByFlowIdStrict(FLOW);
  expect(captured).toMatchObject({ state_json: null, params_json: JSON.stringify(PARAMS),
    launch_origin_json: JSON.stringify({ botId: BOT, sessionId: ID, sessionKey: KEY }) });
  const read = await f.request('GET', `/${FLOW}`);
  expect(read.ok).toBe(true);
  const { data } = await read.json();
  expect(data).toMatchObject({ flow_id: FLOW });
  expect(data).not.toHaveProperty('launch_origin_json');

  expect(await f.nodes.insert({ flowId: FLOW, workflowId: WORKFLOW, nodeId: NODE, status: 'failed', attempt: 1,
    startedAt: STARTED, completedAt: STARTED + 1 })).toBeGreaterThan(0);
  expect((await f.complete()).status).toBe(200);
  const recovery = { requestId: 'operator-request', nodeId: NODE };
  const retry = { ...recovery, mode: 'retry', flowId: FLOW, expectedEpoch: 0 } as const;
  await expect(f.actions.prepare(retry)).resolves.toMatchObject({ botId: BOT, sessionId: KEY, lifecycleStage: 'verify' });
  const retryRequest = { flow_id: FLOW, retry_epoch: 1,
    state_json: JSON.stringify({ workflowId: WORKFLOW, retryEpoch: 1 }), recovery };
  expect((await f.request('PUT', `/${FLOW}/recovery-retry-resume`, retryRequest, false)).status).toBe(401);
  expect((await f.request('PUT', `/${FLOW}/recovery-retry-resume`, retryRequest)).status).toBe(200);
  expect((await f.complete({ ...FINISHED, retry_epoch: 1, completed_at: STARTED + 2 })).status).toBe(200);
  expect((await f.runs.findFullByFlowIdStrict(FLOW))?.launch_origin_json).toBe(captured?.launch_origin_json);
  await expect(f.actions.prepare({ ...retry, expectedEpoch: 1 })).resolves.toMatchObject({ sessionId: KEY });

  expect(await f.runs.updateSessionInfo(FLOW, { originSessionId: 'changed', originSessionKey: 'changed' })).toBe(true);
  await expect(f.actions.prepare({ ...retry, expectedEpoch: 1 })).rejects.toMatchObject({ code: 'invalid_source' });
  expect(await f.runs.updateSessionInfo(FLOW, { originBotId: 'different-bot:owner' })).toBe(true);
  await expect(f.actions.prepare({ mode: 'rerun', flowId: FLOW, requestId: 'rerun' })).rejects.toMatchObject({ code: 'invalid_source' });
  expect((await f.runs.findFullByFlowIdStrict(FLOW))?.launch_origin_json).toBe(captured?.launch_origin_json);
  expect(f.sender).not.toHaveBeenCalled();
});

it('correlates a newly failed rerun using the origin captured at engine registration, not a patched session or a hand-seeded checkpoint', async () => {
  const f = await recoveryFixture();
  const source = new RunRecoveryBatchSource(f.db);
  const attempt = { requestId: ID, messageId: ID, sessionId: KEY, startedAt: STARTED * 1000,
    checkedAt: STARTED * 1000, botId: BOT, target: { flowId: 'original-run', completedAt: STARTED - 1, epoch: 0 } };
  expect((await f.register()).status).toBe(201);
  expect(await source.observe('rerun', WORKFLOW, attempt, null)).toMatchObject({ state: 'pending', newFlowId: FLOW });
  expect((await f.complete()).status).toBe(200);
  expect(await source.observe('rerun', WORKFLOW, attempt, null)).toEqual({ state: 'failed', newFlowId: FLOW,
    target: { flowId: FLOW, completedAt: FINISHED.completed_at, epoch: 0 } });
  await expect(f.actions.prepare({ mode: 'rerun', flowId: FLOW, requestId: 'second-round' })).resolves.toMatchObject({ botId: BOT });

  const before = await source.sourceFingerprint(WORKFLOW, FLOW);
  expect(before).toEqual(expect.any(String));
  // Simulate a row without launch evidence while keeping the same mutable columns.
  await f.db.exec('UPDATE flow_runs SET launch_origin_json = NULL WHERE flow_id = ?', [FLOW]);
  expect(await source.sourceFingerprint(WORKFLOW, FLOW)).not.toBe(before);
  expect(await source.observe('rerun', WORKFLOW, attempt, null)).toEqual({ state: 'unknown', newFlowId: null });
});

it('supports ordinary registration and legacy single rerun when the database lacks v166, without fabricating session evidence', async () => {
  const f = await recoveryFixture();
  await f.db.exec('ALTER TABLE flow_runs DROP COLUMN launch_origin_json');
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  expect((await f.register()).status).toBe(201);
  expect(warn).toHaveBeenCalledWith('[db] Run recovery launch origin unavailable: apply the flow_runs migration');
  expect((await f.complete()).status).toBe(200);
  await expect(new RunRecoveryBatchRepository(f.db).ensureAvailable()).resolves.toBe(false);
  await expect(f.actions.prepare({ mode: 'rerun', flowId: FLOW, requestId: 'rerun' })).resolves.toMatchObject({ botId: BOT });
  await expect(f.actions.prepare({ mode: 'retry', flowId: FLOW, requestId: 'retry', nodeId: NODE, expectedEpoch: 0 }))
    .rejects.toMatchObject({ code: 'invalid_source' });
});

const fixtureId = randomUUID();
const blockBody = { retry_epoch: 0, dispatch_token: fixtureId };
const blockPath = '/node-executions/engine-parent/work/1/result-save-blocked';
const dispatchPath = '/node-executions/engine-parent/work/1/result-save-dispatch';
const dispatchBody = { ...blockBody, workflow_id: insert.workflow_id, executor_type: 'embedded-agent' };
function putBlock(body: unknown, headers: Record<string, string> = {}, path = blockPath) {
  return fetch(base + path, { method: 'PUT', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) });
}

it('shares the socket-peer auth quota between ordinary and strict engine routes without counting completed signed traffic', async () => {
  await start('prod', publicKeyB64);
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  // This signed 400 reaches the application but must not consume the auth budget.
  expect((await putBlock({}, signed({}))).status).toBe(400);
  const dispatched = await putBlock(dispatchBody, signed(dispatchBody), dispatchPath);
  expect(dispatched.status).toBe(200);
  expect(await dispatched.json()).toEqual({ success: true, data: { outcome: 'applied' } });
  const nodes = new NodeExecutionRepository(state.db!);
  const before = await nodes.findByFlowId(insert.flow_id);
  expect(before).toMatchObject([{ status: 'running' }]);

  // Fill 119 slots on an ordinary route, then the 120th on the strict route.
  for (let i = 0; i < 119; i++) {
    const denied = await fetch(base + '/runs/engine-parent');
    expect(denied.status, `ordinary denial ${i + 1}`).toBe(401);
    await denied.arrayBuffer();
  }
  expect((await putBlock(blockBody)).status).toBe(401);

  // The next request could block the running node if it reached the handler.
  const limited = await putBlock(blockBody, {
    ...signed(blockBody), 'X-Forwarded-For': '198.51.100.24', 'X-Real-IP': '198.51.100.24', Forwarded: 'for=198.51.100.24',
  });
  expect(limited.status).toBe(429);
  expect(limited.headers.get('cache-control')).toBe('private, no-store');
  const retryAfter = Number(limited.headers.get('retry-after'));
  expect(retryAfter).toBeGreaterThan(0);
  expect(retryAfter).toBeLessThanOrEqual(60);
  expect(await limited.json()).toEqual({ success: false, error: 'Too Many Requests', message: expect.any(String) });
  expect(await nodes.findByFlowId(insert.flow_id)).toEqual(before);
});

it('rate-limits Guardian RSI episode ingestion before signature authorization', async () => {
  await start('prod', publicKeyB64);
  const path = '/workflows/guardian-rsi/repair-episodes';
  let lastStatus = 0;
  for (let i = 0; i < 120; i++) {
    const response = await post(path, {});
    lastStatus = response.status;
    await response.arrayBuffer();
  }
  expect(lastStatus).toBe(401);

  const limited = await post(path, {});
  expect(limited.status).toBe(429);
  expect(limited.headers.get('cache-control')).toBe('private, no-store');
  expect(await limited.json()).toEqual({ success: false, error: 'Too Many Requests', message: expect.any(String) });
  expect(raw.prepare("SELECT COUNT(*) AS count FROM workflow_healing_outcomes WHERE action = 'repair_episode'").get()).toEqual({ count: 0 });
});

it('mounts the signed result-save block write, rejects bad requests, and returns its top-level outcomes', async () => {
  await start('prod', publicKeyB64);
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  const nodes = new NodeExecutionRepository(state.db!);
  const id = await nodes.insert({ flowId: insert.flow_id, workflowId: insert.workflow_id, nodeId: 'work', status: 'running',
    attempt: 1, startedAt: 1, outputJson: '{"preserve":true}', tokenUsageJson: '{"total":10}',
    systemContextJson: JSON.stringify({ resultSaveDispatchToken: fixtureId }) });
  const before = await nodes.findById(id);
  expect((await putBlock(blockBody)).status).toBe(401);
  expect((await putBlock({ ...blockBody, retry_epoch: 1 }, signed(blockBody))).status).toBe(401);
  for (const body of [{ dispatch_token: fixtureId }, { retry_epoch: 0 }, { ...blockBody, retry_epoch: -1 },
    { ...blockBody, retry_epoch: 1.5 }, { ...blockBody, retry_epoch: '0' }, { ...blockBody, dispatch_token: 'not-a-uuid' },
    { ...blockBody, status: 'failed' }, []]) {
    expect((await putBlock(body, signed(body))).status).toBe(400);
  }
  for (const attempt of ['0', '1oops', '9007199254740992']) {
    const path = blockPath.replace('/1/', `/${attempt}/`);
    expect((await putBlock(blockBody, signed(blockBody), path)).status).toBe(400);
  }
  expect((await fetch(base + blockPath, { method: 'PUT', headers: { 'Content-Type': 'application/json', ...signed(blockBody) },
    body: '{malformed' })).status).toBe(400);
  const missing = await putBlock(blockBody, signed(blockBody), blockPath.replace('/work/', '/sibling/'));
  expect(missing.status).toBe(200);
  expect(await missing.json()).toEqual({ outcome: 'not_found' });
  const conflictBody = { ...blockBody, retry_epoch: 1 };
  const conflict = await putBlock(conflictBody, signed(conflictBody));
  expect(conflict.status).toBe(200);
  expect(await conflict.json()).toEqual({ outcome: 'conflict' });
  expect(await nodes.findById(id)).toEqual(before);

  const applied = await putBlock(blockBody, signed(blockBody));
  expect(applied.status).toBe(200);
  expect(await applied.json()).toEqual({ outcome: 'applied' });
  expect(await nodes.findById(id)).toMatchObject({ status: 'blocked', version: 2, output_json: '{"preserve":true}',
    token_usage_json: '{"total":10}', completed_at: null });
  const replay = await putBlock(blockBody, signed(blockBody));
  expect(replay.status).toBe(200);
  expect(await replay.json()).toEqual({ outcome: 'already_applied' });
  expect((await post('/node-executions', {}, signed({}))).status).toBe(404);
  expect((await putBlock(blockBody, signed(blockBody), blockPath.replace('result-save-blocked', 'completion'))).status).toBe(404);
});

it('does not allow unsigned public-host loopback requests for result-save block even in dev', async () => {
  await start('dev');
  expect((await putBlock(blockBody)).status).toBe(503);
  expect((await putBlock(dispatchBody, {}, dispatchPath)).status).toBe(503);
  expect((await putBlock(blockBody, {}, blockPath.replace('blocked', 'failed'))).status).toBe(503);
});


it.each([false, true])('shared node router independently requires its configured signature (key configured: %s)', async configured => {
  state.publicKeyB64 = configured ? publicKeyB64 : '';
  const app = express();
  app.use(express.json());
  // Deliberately omit enclosing host authentication, as on a keyless legacy host.
  app.use('/api/internal/node-executions', createInternalNodeExecutionsRouter(null));
  const server = await new Promise<Server>(resolve => { const listener = app.listen(0, '127.0.0.1', () => resolve(listener)); });
  try {
    base = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/internal`;
    expect((await putBlock(blockBody)).status).toBe(configured ? 401 : 503);
    const signedResponse = await putBlock(blockBody, signed(blockBody));
    expect(signedResponse.status).toBe(configured ? 200 : 503);
    if (configured) expect(await signedResponse.json()).toEqual({ outcome: 'unsupported' });
    expect((await putBlock(dispatchBody, {}, dispatchPath)).status).toBe(configured ? 401 : 503);
    const dispatch = await putBlock(dispatchBody, signed(dispatchBody), dispatchPath);
    expect(dispatch.status).toBe(configured ? 200 : 503);
    if (configured) expect(await dispatch.json()).toEqual({ success: true, data: { outcome: 'unsupported' } });
    const failedPath = blockPath.replace('blocked', 'failed');
    expect((await putBlock(blockBody, {}, failedPath)).status).toBe(configured ? 401 : 503);
    const failed = await putBlock(blockBody, signed(blockBody), failedPath);
    expect(failed.status).toBe(configured ? 200 : 503);
    if (configured) expect(await failed.json()).toEqual({ outcome: 'unsupported' });
  } finally {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
});

it('authenticates and validates dispatch, persists UI metadata, and preserves the distinct dispatch and block envelopes', async () => {
  await start('prod', publicKeyB64);
  const putDispatch = (body: unknown, path = dispatchPath) => putBlock(body, signed(body), path);
  expect((await putBlock(dispatchBody, {}, dispatchPath)).status).toBe(401);
  expect((await putBlock({ ...dispatchBody, node_title: 'tampered' }, signed(dispatchBody), dispatchPath)).status).toBe(401);
  for (const invalid of [blockBody, { ...dispatchBody, workflow_id: '' }, { ...dispatchBody, executor_type: 42 },
    { ...dispatchBody, retry_epoch: '0' }, { ...dispatchBody, dispatch_token: 'invalid' }, { ...dispatchBody, status: 'running' },
    { ...dispatchBody, system_context_json: {} }, { ...dispatchBody, system_context_json: '[]' },
    { ...dispatchBody, system_context_json: '{bad' }, { ...dispatchBody, progress_message: 42 }, { ...dispatchBody, node_title: 'n'.repeat(256) }]) {
    expect((await putDispatch(invalid)).status).toBe(400);
  }
  expect((await putDispatch(dispatchBody, dispatchPath.replace('/1/', '/0/'))).status).toBe(400);
  const missing = await putDispatch(dispatchBody);
  expect(missing.status).toBe(200);
  expect(await missing.json()).toEqual({ success: true, data: { outcome: 'not_found' } });
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  const body = { ...dispatchBody, node_title: 'Work', progress_message: 'Preparing', input_json: '{"in":1}',
    session_key: 'session-key', session_id: 'session-id', embedded_session_key: 'a'.repeat(513), resolved_prompt: 'Resolved',
    system_context_json: JSON.stringify({ ui: true, resultSaveRetryEpoch: 99, resultSaveDispatchToken: 'forged' }) };
  const applied = await putDispatch(body);
  expect(applied.status).toBe(200);
  expect(await applied.json()).toEqual({ success: true, data: { outcome: 'applied' } });
  const rows = await new NodeExecutionRepository(state.db!).findByFlowId(insert.flow_id);
  expect(rows).toMatchObject([{ status: 'running', node_title: 'Work', progress_message: 'Preparing', input_json: '{"in":1}',
    session_key: 'session-key', session_id: 'session-id', embedded_session_key: 'a'.repeat(512), resolved_prompt: 'Resolved',
    system_context_json: JSON.stringify({ ui: true, resultSaveRetryEpoch: 0, resultSaveDispatchToken: fixtureId, resultSaveDispatchPrepared: true }) }]);
  expect(await (await putDispatch(dispatchBody)).json()).toEqual({ success: true, data: { outcome: 'already_applied' } });
  expect(await (await putDispatch({ ...dispatchBody, retry_epoch: 1 })).json()).toEqual({ success: true, data: { outcome: 'conflict' } });
  expect(await (await putBlock(blockBody, signed(blockBody))).json()).toEqual({ outcome: 'applied' });
  expect(await (await putDispatch(dispatchBody)).json()).toEqual({ success: true, data: { outcome: 'conflict' } });
});

it('returns a sanitized HTTP 500 instead of an unsupported receipt when dispatch persistence fails', async () => {
  await start('prod', publicKeyB64);
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  raw.exec("CREATE TRIGGER fail_dispatch BEFORE INSERT ON node_executions BEGIN SELECT RAISE(ABORT, 'private driver text'); END");
  const response = await putBlock(dispatchBody, signed(dispatchBody), dispatchPath);
  expect(response.status).toBe(500);
  expect(await response.json()).toEqual({ success: false, error: 'Internal Server Error', message: 'Result-save dispatch persistence failed' });
});

it('requires signature for terminal failure and atomically commits exact sibling FAILED projections and run FAILED over real HTTP', async () => {
  await start('prod', publicKeyB64);
  const failedPath = dispatchPath.replace('result-save-dispatch', 'result-save-failed');
  const siblingPath = dispatchPath.replace('/work/1/', '/other/2/');
  const other = randomUUID();
  const targets = [{ node_id: 'work', attempt: 1, dispatch_token: fixtureId }, { node_id: 'other', attempt: 2, dispatch_token: other }];
  const reason = '节点执行结果未能确认保存；本次流程已失败，为避免重复执行，请先核对本次执行。';
  const stateJson = JSON.stringify({ workflowId: insert.workflow_id, recoveryEpoch: 0, activeNodes: [], nodeStates:
    Object.fromEntries(targets.map(t => [t.node_id, { status: 'failed', attempts: t.attempt, executionId: 'native', waitKind: 'recovery-result-save', error: reason }])) });
  const body = { ...blockBody, targets, state_json: stateJson };
  expect((await putBlock(body, {}, failedPath)).status).toBe(401);
  expect((await putBlock({ ...body, state_json: '{}' }, signed(body), failedPath)).status).toBe(401);
  for (const invalid of [{ ...body, targets: [] }, { ...body, targets: [targets[1]] }, { ...body, targets: [targets[0], targets[0]] },
    { ...body, state_json: '{broken' }, { ...body, targets: [targets[0], { ...targets[1], attempt: '2' }] }]) {
    expect((await putBlock(invalid, signed(invalid), failedPath)).status).toBe(400);
  }
  expect(await (await putBlock(body, signed(body), failedPath)).json()).toEqual({ outcome: 'not_found' });
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  expect(await (await putBlock(dispatchBody, signed(dispatchBody), dispatchPath)).json()).toEqual({ success: true, data: { outcome: 'applied' } });
  const siblingBody = { ...dispatchBody, dispatch_token: other };
  expect(await (await putBlock(siblingBody, signed(siblingBody), siblingPath)).json()).toEqual({ success: true, data: { outcome: 'applied' } });
  const wrong = { ...body, targets: [targets[0], { ...targets[1], dispatch_token: fixtureId }] };
  expect(await (await putBlock(wrong, signed(wrong), failedPath)).json()).toEqual({ outcome: 'conflict' });
  expect(raw.prepare('SELECT status FROM node_executions ORDER BY id').all()).toEqual([{ status: 'running' }, { status: 'running' }]);
  expect(raw.prepare('SELECT status FROM flow_runs WHERE flow_id=?').get(insert.flow_id)).toEqual({ status: 'running' });
  const applied = await putBlock(body, signed(body), failedPath);
  expect(applied.status).toBe(200); expect(await applied.json()).toEqual({ outcome: 'applied' });
  const parent = raw.prepare('SELECT status, result_json, state_json, failed_count, completed_at FROM flow_runs WHERE flow_id=?').get(insert.flow_id) as Record<string, unknown>;
  expect(parent).toMatchObject({ status: 'failed', state_json: stateJson, failed_count: 2, completed_at: expect.any(Number) });
  const attempts = [{ nodeId: 'other', attempt: 2, dispatchToken: other }, { nodeId: 'work', attempt: 1, dispatchToken: fixtureId }];
  const failureId = createHash('sha256').update(JSON.stringify({ flowId: insert.flow_id, retryEpoch: 0, attempts }), 'utf8').digest('hex');
  expect(JSON.parse(String(parent.result_json))).toEqual({ reason: 'result_save_failed', resultSaveUnconfirmed: true,
    error: reason, retryEpoch: 0, failureId, attempts });
  expect(raw.prepare('SELECT status, error_text, completed_at, version FROM node_executions ORDER BY id').all()).toEqual(
    Array(2).fill({ status: 'failed', error_text: reason, completed_at: parent.completed_at, version: 2 }));
  expect(await (await putBlock(body, signed(body), failedPath)).json()).toEqual({ outcome: 'already_applied' });
  const retryBody = { retry_epoch: 1 };
  expect((await putBlock(retryBody, signed(retryBody), '/runs/engine-parent/retry-resume')).status).toBe(409);
});

it('keeps legacy approval callbacks in a waiting run compatible on the real shared completion router, but enforces exact prepared proof', async () => {
  state.publicKeyB64 = publicKeyB64;
  const runs = new FlowRunRepository(state.db!);
  expect(await runs.insert({ flowId: insert.flow_id, workflowId: insert.workflow_id, status: 'waiting', startedAt: 1 })).toBe(true);
  const app = express(); app.use(express.json());
  app.use('/api/internal/node-executions', rateLimit({ windowMs: 60_000, limit: 20 }),
    createRequiredInternalEngineSignature(publicKeyB64), createInternalNodeExecutionsRouter(new NodeExecutionRepository(state.db!)));
  const server = await new Promise<Server>(resolve => { const listener = app.listen(0, '127.0.0.1', () => resolve(listener)); });
  try {
    base = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/internal`;
    const legacyContext = { resultSaveDispatchToken: fixtureId, resultSaveRetryEpoch: 0, start: true };
    for (const [node, context] of [['approval', legacyContext], ['human-old', null]] as const) {
      const start = { flow_id: insert.flow_id, node_id: node, workflow_id: insert.workflow_id, attempt: 1,
        executor_type: 'human', status: 'running', system_context_json: context ? JSON.stringify(context) : null };
      expect((await post('/node-executions', start, signed(start))).status).toBe(201);
      const result = { status: 'succeeded', completed_at: 5, system_context_json: JSON.stringify({ callback: true }) };
      const response = await putBlock(result, signed(result), blockPath.replace('/work/', `/${node}/`).replace('result-save-blocked','completion'));
      expect(response.status).toBe(200);
      const row = raw.prepare('SELECT status,system_context_json FROM node_executions WHERE node_id=?').get(node) as Record<string, unknown>;
      expect(row.status).toBe('succeeded');
      expect(JSON.parse(String(row.system_context_json))).toEqual({ ...context, callback: true });
    }
    expect(await (await putBlock(dispatchBody, signed(dispatchBody), dispatchPath)).json()).toEqual({ success: true, data: { outcome: 'applied' } });
    const preparedCompletion = dispatchPath.replace('result-save-dispatch', 'completion');
    const tokenless = { status: 'succeeded', completed_at: 5 };
    expect((await putBlock(tokenless, signed(tokenless), preparedCompletion)).status).toBe(404);
    expect(raw.prepare("SELECT status FROM node_executions WHERE node_id='work'").get()).toEqual({ status: 'running' });
    const proof = { ...tokenless, system_context_json: JSON.stringify({ resultSaveDispatchToken: fixtureId, resultSaveRetryEpoch: 0 }) };
    expect((await putBlock(proof, signed(proof), preparedCompletion)).status).toBe(200);
    const row = raw.prepare("SELECT status,system_context_json FROM node_executions WHERE node_id='work'").get() as Record<string, unknown>;
    expect(row.status).toBe('succeeded');
    expect(JSON.parse(String(row.system_context_json))).toMatchObject({ resultSaveDispatchPrepared: true });
  } finally {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
});

const launchInput = { workflowId: 'child-workflow', launchKey: 'message.17:tool.2', requestHash: 'a'.repeat(64) };
it('does not infer Bot authority from a valid engine signature or an unsigned dev socket', async () => {
  await start('dev', publicKeyB64);
  expect((await post('/workflow-launch/prepare', launchInput)).status).toBe(401);
  const unavailable = await post('/workflow-launch/prepare', launchInput, signed(launchInput));
  expect(unavailable.status).toBe(503);
  expect(unavailable.headers.get('cache-control')).toContain('no-store');
  expect((await post('/bot-workflow-permissions/check', permission, signed(permission))).status).toBe(200);
});

it('admits the exact locked V3 instead of active V8; signed replay cannot create another task', async () => {
  const grant = raw.prepare('SELECT CAST(id AS TEXT) AS id FROM bot_workflow_permissions WHERE bot_id=?').get('engine') as { id: string };
  const workflowId = launchInput.workflowId;
  const spec = { id: workflowId, title: 'Fixed', nodes: [{ id: 'done', title: 'Done', phase: 'p1', dependsOn: [], executor: { type: 'done' } }] };
  const deploy = raw.prepare(`INSERT INTO workflow_deploy_history
    (id,pack_id,workflow_id,deploy_number,version,tag_name,action,spec_json,is_active)
    VALUES (?, 'sample', ?, ?, ?, ?, 'deploy', ?, ?)`);
  for (const version of [3, 8]) deploy.run(900 + version, workflowId, version + 10, version,
    `deploy/${workflowId}/#${version + 10}`, JSON.stringify(spec), version === 8 ? 1 : 0);
  raw.exec(`UPDATE bot_workflow_permissions SET binding_enabled=1, version_mode='lock', primary_release_id=903, binding_revision=5`);
  await start('dev', publicKeyB64, { resolveWorkflowLaunchHost: async () => ({
    tenantId: 't', env: 'dev', ownerId: 'owner', botId: 'engine', authorizeReceipt: async () => true,
    authorizeNew: async () => ({ permissionId: grant.id, generation: 'p1' }), resolveCommit: async () => 'f'.repeat(40),
  }) });
  const call = (op: string, body: object) => post(`/workflow-launch/${op}`, body, signed(body));
  for (const body of [{ ...launchInput, ownerId: 'owner' }, { ...launchInput, releaseId: '908' },
    { ...launchInput, requestHash: 'bad' }, { ...launchInput, launchKey: [] }]) {
    expect((await call('prepare', body)).status).toBe(400);
  }
  const prepared = await call('prepare', launchInput);
  expect(prepared.status).toBe(200);
  const candidate = await prepared.json();
  expect(candidate).toMatchObject({ kind: 'candidate', bindingRevision: '5', release: { workflowId, releaseId: '903', version: 3, deployNumber: 13 } });
  const ordered = { id: workflowId, nodes: [{ dependsOn: [], executor: { type: 'done' }, id: 'done', phase: 'p1', title: 'Done' }], title: 'Fixed' };
  const workflowDigest = `sha256:${createHash('sha256').update(JSON.stringify(ordered) + '\n').digest('hex')}`;
  const digests = { workflowDigest, packDigest: `sha256:${'4'.repeat(64)}` };
  const input = { ...launchInput, candidateHash: candidate.candidateHash, ...digests };
  const receipt = await (await call('admit', input)).json();
  expect(receipt).toMatchObject({ kind: 'admitted', created: true, releaseId: '903', flowId: null });
  const flowId = 'engine-fixed';
  const bind = { ...launchInput, admissionId: receipt.admissionId, flowId };
  expect((await call('bind', bind)).status).toBe(409);
  const workflowPin = { workflowId, publishedWorkflowId: workflowId, releaseId: '903', workflowVersion: 3, deployNumber: 13,
    source: 'deploy-history', packId: 'sample', tagName: `deploy/${workflowId}/#13`, publishedCommit: 'f'.repeat(40), ...digests };
  const stateJson = JSON.stringify({ workflowId, workflowVersion: 3, workflowSnapshot: spec, runRegistration: 'pending', workflowPin,
    workflowAdmission: { admissionId: receipt.admissionId, releaseId: '903', bindingRevision: '5' } });
  const run = { ...insert, flow_id: flowId, workflow_id: workflowId, status: 'pending', workflow_version: 3,
    workflow_deploy_number: 13, state_json: stateJson };
  expect((await post('/runs', run, signed(run))).status).toBe(201);
  const bound = { ...receipt, created: false, flowId };
  expect(await (await call('bind', bind)).json()).toEqual(bound);
  raw.exec('UPDATE bot_workflow_permissions SET primary_release_id=908,binding_revision=6');
  expect(await (await call('admit', input)).json()).toEqual(bound);
  expect(await (await call('prepare', launchInput)).json()).toEqual(bound);
  expect((await call('prepare', { ...launchInput, requestHash: 'b'.repeat(64) })).status).toBe(409);
  expect((await (await call('prepare', { ...launchInput, launchKey: 'new-event' })).json()).release.version).toBe(8);
});

it('wires the same optional zero-table authority into signed resolve and Run registration', async () => {
  const workflowId = launchInput.workflowId;
  const spec = { id: workflowId, nodes: [{ executor: { type: 'done' }, id: 'done' }], title: 'Fixed' };
  const specJson = JSON.stringify(spec);
  raw.exec('DROP TABLE workflow_launch_admissions; DROP TABLE workflow_instance_rollouts');
  raw.prepare(`INSERT INTO workflow_deploy_history (id,pack_id,workflow_id,deploy_number,version,tag_name,action,spec_json,is_active)
      VALUES (903,'sample',?,13,3,?,'deploy',?,1)`).run(workflowId, `deploy/${workflowId}/#13`, specJson);
  raw.exec("UPDATE bot_workflow_permissions SET binding_enabled=1,version_mode='lock',primary_release_id=903,binding_revision=5");
  const grant = raw.prepare('SELECT CAST(id AS TEXT) AS id FROM bot_workflow_permissions WHERE bot_id=?').get('engine') as { id: string };
  const authorizeBoundRun = vi.fn(async () => ({ permissionId: grant.id, generation: 'process-1', side: 'primary' as const }));
  const authorizeNew = vi.fn(async () => { throw new Error('historical gate must not be used'); });
  const resolveHost = vi.fn(async () => ({ tenantId: 't', env: 'dev', ownerId: 'owner', botId: 'engine',
    authorizeReceipt: async () => false, authorizeNew, authorizeBoundRun, resolveCommit: async () => 'f'.repeat(40) }));
  await start('dev', publicKeyB64, { resolveWorkflowLaunchHost: resolveHost, launchProtocol: 'registration' });
  const check = { ...permission, includeLaunchPolicy: true };
  const checkPolicy = async () => (await post('/bot-workflow-permissions/check', check, signed(check))).json();
  const managed = { allowed: true, hasRecords: true, launchPolicy: 'managed', launchProtocol: 'registration' };
  expect(await checkPolicy()).toEqual(managed);
  raw.exec('UPDATE bot_workflow_permissions SET binding_enabled=0');
  expect(await checkPolicy()).toEqual({ ...managed, allowed: false });
  raw.exec('UPDATE bot_workflow_permissions SET binding_enabled=1');
  expect((await post('/bot-workflow-permissions/check', check)).status).toBe(401);
  expect((await (await post('/bot-workflow-permissions/check', permission, signed(permission))).json())).toEqual({ allowed: true, hasRecords: true });
  expect(resolveHost).not.toHaveBeenCalled();
  expect(authorizeBoundRun).not.toHaveBeenCalled();
  const resolved = await post('/workflow-launch/resolve', launchInput, signed(launchInput));
  expect(resolved.status).toBe(200);
  const candidate = await resolved.json();
  expect(candidate).toMatchObject({ kind: 'candidate', release: { releaseId: '903', version: 3, deployNumber: 13 } });
  const workflowDigest = `sha256:${createHash('sha256').update(`${specJson}\n`).digest('hex')}`;
  const packDigest = `sha256:${'4'.repeat(64)}`;
  const run = { ...insert, flow_id: 'bound-public-run', workflow_id: workflowId, status: 'pending', workflow_version: 3,
    workflow_deploy_number: 13, workflowLaunch: { ...launchInput, candidateHash: candidate.candidateHash, workflowDigest, packDigest },
    state_json: JSON.stringify({ workflowId, workflowVersion: 3, workflowSnapshot: spec, runRegistration: 'pending',
      workflowPin: { workflowId, publishedWorkflowId: workflowId, releaseId: '903', workflowVersion: 3, deployNumber: 13,
        source: 'deploy-history', packId: 'sample', tagName: `deploy/${workflowId}/#13`, publishedCommit: 'f'.repeat(40), workflowDigest, packDigest } }),
  };
  expect((await post('/runs', run)).status).toBe(401);
  const registered = await post('/runs', run, signed(run));
  expect(registered.status).toBe(201);
  expect((await registered.json()).data.workflowLaunch).toEqual(run.workflowLaunch);
  expect((await post('/runs', run, signed(run))).status).toBe(200);
  expect(authorizeNew).not.toHaveBeenCalled();
  expect(authorizeBoundRun).toHaveBeenCalledTimes(3);
  expect(resolveHost).toHaveBeenCalledTimes(3);
  expect(raw.prepare('SELECT flow_id,status FROM flow_runs').all()).toEqual([{ flow_id: 'bound-public-run', status: 'pending' }]);
});

it('mounts the scheduler only by explicit host opt-in and never accepts unsigned requests', async () => {
  await start('dev', publicKeyB64, { enableSignedScheduler: true });
  const path = `${base}/scheduled-triggers/workflow/child-workflow/running-count`;
  expect((await fetch(path)).status).toBe(401);
  const response = await fetch(path, { headers: signed() });
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ success: true, data: { count: 0 } });
});

it('signs the scheduler creation and subsequent occurrence write through the public bootstrap', async () => {
  await start('prod', publicKeyB64, { enableSignedScheduler: true });
  const path = '/scheduled-triggers';
  const trigger = { trigger_id: 'trigger:1', workflow_id: 'child-workflow', pack_id: 'demo',
    cron_expression: '0 9 * * *', timezone: 'Asia/Shanghai', next_fire_time: 1800000000000 };
  expect((await post(path, trigger)).status).toBe(401);
  const created = await post(path, trigger, signed(trigger));
  expect(created.status).toBe(201);
  expect(await created.json()).toMatchObject({ data: { ...trigger, max_concurrent: 1 } });
  const due = async () => (await fetch(`${base}${path}/due?now=${trigger.next_fire_time}`, { headers: signed() })).json();
  expect(await due()).toMatchObject({ data: [trigger] });
  const times = { lastFireTime: trigger.next_fire_time, nextFireTime: trigger.next_fire_time + 86400000 };
  const save = (headers: Record<string, string>) => fetch(`${base}${path}/trigger%3A1/fire-times`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(times),
  });
  expect((await save(signed(trigger))).status).toBe(401);
  expect(await due()).toMatchObject({ data: [trigger] });
  expect(await (await save(signed(times))).json()).toEqual({ success: true, data: { affected: true } });
  expect(await due()).toMatchObject({ data: [] });
});
