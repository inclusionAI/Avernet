import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { generateKeyPairSync, sign } from 'node:crypto';
import { once } from 'node:events';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { SqliteDatabase, runMigrations, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { NodeExecutionRepository } from '@avernet/workflow/server/repositories/node-execution-repository';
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
async function start(environment: 'dev' | 'pre' | 'prod', key = '') {
  state.publicKeyB64 = key;
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  lifecycle = await createClawWebBootstrap().start({ environment, profile: 'public', config: {}, configSources: [] });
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
  expect((await fetch(base + '/workflows')).status).toBe(404);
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
  expect((await post('/runs', { ...insert, status: 'failed' }, signed(insert))).status).toBe(401);
  expect(raw.prepare('SELECT COUNT(*) AS count FROM flow_runs').get()).toEqual({ count: 0 });
  expect((await post('/runs', insert, signed(insert))).status).toBe(201);
  const read = await fetch(base + '/runs/engine-parent/fanouts/group', { headers: signed() });
  expect(read.status).toBe(200); expect(await read.json()).toMatchObject({ success: true, data: { parentStatus: 'running' } });
  const check = await post('/bot-workflow-permissions/check', permission, signed(permission));
  expect(check.status).toBe(200); expect(await check.json()).toEqual({ allowed: true, hasRecords: true });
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
