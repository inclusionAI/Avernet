import { once } from 'node:events';
import type { Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase, type IDatabase } from '@avernet/clawweb-shared/server/db';
import type { InterventionParams } from '@avernet/clawevolve/server/services/baas-intervention';
import type { ClawWebLifecycle } from '../bootstrap.js';

const state = vi.hoisted(() => ({ db: null as IDatabase | null, sender: vi.fn() }));
vi.mock('@avernet/clawweb-shared/server/db', async importOriginal => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/server/db')>(),
  initDatabase: async () => ({ db: state.db }), closeDatabase: vi.fn(),
}));
vi.mock('@avernet/clawevolve', async () => {
  const { Router } = await import('express');
  return { createClawevolveModule: () => ({ start: async () => {}, stop: async () => {}, publicRouter: Router(), benchRouter: Router() }) };
});
vi.mock('@avernet/clawevolve/server/services/baas-intervention', () => ({ sendIntervention: state.sender }));
vi.mock('@avernet/clawinsight', async () => {
  const { Router } = await import('express');
  return { createInsightRuntime: () => ({ service: {} }), createInsightManagementRuntime: () => ({ router: Router() }),
    createInsightRouter: () => Router(), createSessionRecoveryRouter: () => Router() };
});
vi.mock('../repair-ais-execution.js', () => ({ resolveRepairAisConfiguration: async () => null }));
import { createClawWebBootstrap } from '../public-bootstrap.js';
import type { RunRecoveryHost } from '../run-recovery-runtime.js';

const ORIGIN = 'https://workbench.example.test';
const OWNER = 'owner';
const ADMIN_TOKEN = 'Bearer fixture';
const CURRENT = Date.now();
const headers = { Origin: ORIGIN, 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1', Authorization: ADMIN_TOKEN };
let lifecycle: ClawWebLifecycle | undefined;
afterEach(async () => {
  await lifecycle?.stop?.(); lifecycle = undefined;
  await state.db?.close(); state.db = null;
  state.sender.mockReset(); vi.restoreAllMocks(); vi.unstubAllEnvs();
});

async function start(runRecovery?: RunRecoveryHost) {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw); state.db = db;
  const quiet = [vi.spyOn(console, 'log').mockImplementation(() => {}), vi.spyOn(console, 'warn').mockImplementation(() => {})];
  try { await runMigrations(db, 'sqlite'); } finally { quiet.forEach(spy => spy.mockRestore()); }
  const now = Math.floor(CURRENT / 1000);
  raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, completed_at, input_json,
    params_json, state_json, origin_bot_id, origin_session_key, origin_session_id)
    VALUES ('test-flow', 'verification', 'failed', ?, ?, ?, ?, ?, 'test-bot:owner', 'original-session', 'original-session')`)
    .run(now - 180, now - 20, '{"message":"original input","params":{"contact":"fixture"},"fileCount":0}',
      '{"contact":"fixture"}', '{"workflowId":"verification","originBotId":"test-bot:owner","originSessionId":"original-session"}');
  raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, executor_type, status, started_at)
    VALUES ('test-flow', 'verification', 'content-analysis', 'llm', 'failed', ? )`).run(now - 175);
  state.sender.mockImplementation(async (input: InterventionParams) => ({ ok: true, messageId: input.messageId, sessionId: input.sessionId ?? 'new-session' }));
  let server: Server | undefined;
  const listen = express.application.listen;
  vi.spyOn(express.application, 'listen').mockImplementation(function (this: express.Express, ...args: Parameters<typeof listen>) {
    server = listen.apply(this, args); return server;
  });
  vi.stubEnv('PORT', '0');
  lifecycle = await createClawWebBootstrap({ runRecovery }).start({ environment: 'prod', profile: 'public',
    config: { auth: { admins: [OWNER] } }, configSources: [] });
  if (!server!.listening) await once(server!, 'listening');
  return `http://127.0.0.1:${(server!.address() as AddressInfo).port}`;
}

it('wires recovery via the verified recovery host, preserving Bot receipts and no preview side effects', async () => {
  const base = await start({ supportsFencedRetry: botId => botId === 'test-bot:owner', trustedOrigins: [ORIGIN], principal: async req => req.get('Authorization') === ADMIN_TOKEN
    ? { actorId: OWNER, isAdmin: true } : null });
  const path = `${base}/api/workflows/verification/run-recoveries`;
  const capabilities = await fetch(`${path}/capabilities`, { headers });
  expect(capabilities.status).toBe(200);
  expect(await capabilities.json()).toEqual({ allowed: true });
  const preview = await fetch(`${path}/preview`, { method: 'POST', headers, body: JSON.stringify({ mode: 'retry', maxRounds: 3,
    intervalSeconds: 60, from: new Date(CURRENT - 60_000).toISOString(), to: new Date(CURRENT).toISOString() }) });
  expect(preview.status).toBe(200);
  expect(await preview.json()).toMatchObject({ items: [{ flowId: 'test-flow', nodeId: 'content-analysis', status: 'ready' }] });
  expect(state.sender).not.toHaveBeenCalled();
  const action = (mode: 'retry' | 'rerun', body: object) => fetch(`${base}/api/runs/test-flow/${mode}`, { method: 'POST', headers, body: JSON.stringify(body) });
  const retry = await action('retry', { nodeId: 'content-analysis', expectedEpoch: 0 });
  expect(retry.ok).toBe(true);
  const first = state.sender.mock.calls[0][0];
  expect(first).toMatchObject({ botId: 'test-bot:owner', sessionId: 'original-session',
    message: `/workflow retry --node content-analysis --flowId test-flow --recovery-epoch 0 --reason cortex-recovery:${first.messageId}` });
  const rerun = await action('rerun', {});
  expect(rerun.ok).toBe(true);
  const second = state.sender.mock.calls[1][0];
  expect(second).toMatchObject({ botId: 'test-bot:owner', sessionId: null,
    message: '/workflow run verification --contact fixture "original input"' });
  expect(await rerun.json()).toMatchObject({ newFlowId: null, messageId: second.messageId });
});

it('exposes the retry generation on Run Detail and rejects a stale confirmation without sending', async () => {
  const base = await start({ supportsFencedRetry: () => true, trustedOrigins: [ORIGIN],
    principal: async () => ({ actorId: OWNER, isAdmin: true }) });
  const path = `${base}/api/runs/test-flow`;
  const readHeaders = { ...headers, "x-user-id": OWNER }; // The existing Run Detail read has its own authorization path.
  const detail = await fetch(path, { headers: readHeaders });
  expect(detail.status).toBe(200);
  const { run } = await detail.json();
  expect(run.retry_epoch).toBe(0);
  await state.db!.exec("UPDATE flow_runs SET retry_epoch = 1 WHERE flow_id = 'test-flow'");
  const stale = await fetch(`${path}/retry`, { method: 'POST', headers,
    body: JSON.stringify({ nodeId: 'content-analysis', expectedEpoch: run.retry_epoch }) });
  expect(stale.status).toBe(409);
  expect(state.sender).not.toHaveBeenCalled();
  const current = await fetch(path, { headers: readHeaders });
  expect(await current.json()).toMatchObject({ run: { retry_epoch: 1 }, nodes: [{ node_id: 'content-analysis', status: 'failed' }] });
});

it('does not treat legacy admin headers as verified authorization when the host is unconfigured', async () => {
  const base = await start();
  const forged = { Origin: ORIGIN, 'X-User-Id': OWNER, 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' };
  const capabilities = await fetch(`${base}/api/workflows/verification/run-recoveries/capabilities`, { headers: { 'X-User-Id': OWNER } });
  expect(capabilities.status).toBe(401);
  const denied = await fetch(`${base}/api/runs/test-flow/rerun`, { method: 'POST', headers: forged, body: '{}' });
  expect(denied.status).toBe(403);
  expect(state.sender).not.toHaveBeenCalled();
});

it('dispatches only a confirmed batch from the background worker and restores its state over HTTP', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  try {
    const base = await start({ supportsFencedRetry: botId => botId === 'test-bot:owner', trustedOrigins: [ORIGIN], principal: async () => ({ actorId: OWNER, isAdmin: true }) });
    const path = `${base}/api/workflows/verification/run-recoveries`;
    const post = (route: string, body: object) => fetch(`${path}/${route}`, { method: 'POST', headers, body: JSON.stringify(body) });
    const preview = await post('preview', { mode: 'retry', maxRounds: 2, intervalSeconds: 60,
      from: new Date(CURRENT - 60_000).toISOString(), to: new Date(CURRENT).toISOString() });
    expect(preview.status).toBe(200);
    const { previewId } = await preview.json();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(state.sender).not.toHaveBeenCalled();
    const batch = await post('batches', { previewId });
    expect(batch.status).toBe(200);
    expect(await batch.json()).toMatchObject({ status: 'running', currentRound: 1, items: [{ status: 'queued' }] });
    await vi.advanceTimersByTimeAsync(5_000);
    const latest = await fetch(`${path}/batches/latest`, { headers });
    expect(await latest.json()).toMatchObject({ batchId: previewId, items: [{ status: 'awaiting' }] });
    expect(state.sender).toHaveBeenCalledTimes(1);
    expect((await post(`batches/${previewId}/stop`, {})).status).toBe(200);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(state.sender).toHaveBeenCalledTimes(1);
  } finally {
    await lifecycle?.stop?.(); lifecycle = undefined;
    vi.useRealTimers();
  }
});
