// @vitest-environment node
import { generateKeyPairSync, sign } from 'node:crypto';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { createInternalEngineAuth } from '../internal-engine-auth.js';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { NodeExecutionRepository } from '@avernet/workflow/server/repositories/node-execution-repository';
import { RunRecoveryBatchRepository } from '@avernet/workflow/server/repositories/run-recovery-batch-repository';
import { createRunRecoveryActions } from '@avernet/workflow/server/services/run-recovery-action';
import { RunRecoveryBatchSource } from '@avernet/workflow/server/services/run-recovery-batch/source';
import { createInternalRunsRouter } from '@avernet/workflow/server/routes/internal/runs';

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
const cleanup: (() => Promise<void>)[] = [];
afterEach(async () => {
  for (const close of cleanup.splice(0).reverse()) await close();
  vi.restoreAllMocks();
});

async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:'));
  cleanup.push(() => db.close());
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite'); } finally { log.mockRestore(); warn.mockRestore(); }
  const runs = new FlowRunRepository(db);
  const nodes = new NodeExecutionRepository(db);
  const { privateKey, publicKey } = generateKeyPairSync('ed25519');
  const app = express();
  app.use(express.json());
  app.use('/api/internal/runs', createInternalEngineAuth({ environment: 'prod',
    publicKeyB64: publicKey.export({ type: 'spki', format: 'der' }).toString('base64') }), createInternalRunsRouter(runs, nodes));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  cleanup.push(async () => { server.close(); await once(server, 'close'); });
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  // Exercise the consumer against TaskGuard's wire shape, without depending
  // on its source tree. TaskGuard tests its HTTP producer independently.
  const request = (method: 'GET' | 'POST' | 'PUT', path: string, body?: unknown, signed = true) => {
    const payload = body === undefined ? undefined : JSON.stringify(body);
    const timestamp = String(Date.now());
    const headers = new Headers(payload === undefined ? {} : { 'Content-Type': 'application/json' });
    if (signed) {
      headers.set('X-Timestamp', timestamp);
      headers.set('X-Signature', sign(null, Buffer.from(`${timestamp}.${payload ?? ''}`), privateKey).toString('base64'));
    }
    return fetch(`${baseUrl}/api/internal/runs${path}`, { method, headers, body: payload });
  };
  const register = () => request('POST', '', LAUNCH);
  const complete = (body = FINISHED) => request('PUT', `/${FLOW}/completion`, body);
  const sender = vi.fn();
  const actions = createRunRecoveryActions({ flowRunRepo: runs, nodeExecRepo: nodes,
    supportsFencedRetry: () => true, sendIntervention: sender });
  return { db, runs, nodes, request, register, complete, actions, sender };
}

it('captures launch origin on real signed TaskGuard registration without copying the credential-bearing native checkpoint', async () => {
  const f = await fixture();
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
  const f = await fixture();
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

it('supports ordinary registration and legacy single rerun when the database lacks v163, without fabricating session evidence', async () => {
  const f = await fixture();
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
