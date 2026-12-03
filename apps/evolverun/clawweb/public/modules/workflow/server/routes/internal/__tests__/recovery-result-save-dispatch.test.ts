import { generateKeyPairSync, sign } from 'node:crypto';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../../repositories/node-execution-repository.js';
import { createInternalNodeExecutionsRouter } from '../node-executions.js';
import { createInternalRunsRouter } from '../runs.js';

vi.mock('@avernet/workflow/server/repositories/node-execution-repository', () => import('../../../repositories/node-execution-repository.js'));
afterEach(() => vi.unstubAllEnvs());

const keys = generateKeyPairSync('ed25519');
const publicKey = keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
const protocol = 'clawweb-fenced-retry.v1';
const tuple = '/node-executions/flow/selected/1';
const fencedPath = `${tuple}/recovery-result-save-dispatch`;
const legacyPath = `${tuple}/result-save-dispatch`;
const legacyResume = '/runs/flow/retry-resume';
const recoveryResume = '/runs/flow/recovery-retry-resume/device-v1';
const oldToken = 'c7c265c8-50e2-45b6-99b1-8d1097ff972b';
const newToken = '34de4d07-64d4-4bcc-9e8a-6a97aaed0e35';
const anotherToken = '1318a784-38de-4764-9ab1-f78884337e2e';
const dispatch = { workflow_id: 'wf', executor_type: 'script', retry_epoch: 1, dispatch_token: newToken };
const checkpoint = (epoch: number, marked: boolean) => ({ retry_epoch: epoch, state_json: JSON.stringify({ workflowId: 'wf', retryEpoch: epoch,
  ...(marked ? { recoveryRetryProtocol: protocol, recoveryRetryRequestId: `request-${epoch}` } : {}) }) });
const admission = { ...checkpoint(1, true), flow_id: 'flow', recovery: { requestId: 'request-1', nodeId: 'selected' } };

async function fixture(run: (f: {
  raw: Database.Database;
  db: SqliteDatabase;
  get: (path: string) => Promise<Response>;
  snapshot: () => unknown;
  put: (path: string, body: unknown, signed?: boolean) => Promise<{ status: number; body: unknown }>;
}) => Promise<void>, backend: 'current' | 'legacy' = 'current') {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  let server: ReturnType<express.Express['listen']> | undefined;
  try {
    await runMigrations(db, 'sqlite');
    vi.stubEnv('CLAWWEB_PUBLIC_KEY', publicKey);
    const runs = new FlowRunRepository(db);
    const nodes = new NodeExecutionRepository(db);
    expect(await runs.insert({ flowId: 'flow', workflowId: 'wf', status: 'failed', startedAt: 10, stateJson: '{"workflowId":"wf"}' })).toBe(true);
    raw.exec("UPDATE flow_runs SET completed_at = 20 WHERE flow_id = 'flow'");
    raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, executor_type, status, started_at,
      completed_at, output_json, version, system_context_json) VALUES ('flow','wf','selected',1,'script','failed',11,20,'{"old":true}',1,?)`)
      .run(JSON.stringify({ resultSaveRetryEpoch: 0, resultSaveDispatchToken: oldToken, resultSaveDispatchPrepared: true }));
    const app = express(); app.use(express.json());
    app.use('/api/internal/runs', createRequiredInternalEngineSignature(publicKey), createInternalRunsRouter(runs, nodes, undefined, { authorizeRecoveryRetry: async () => true }));
    const writer = backend === 'legacy' ? { registerResultSaveDispatch: nodes.registerResultSaveDispatch.bind(nodes) } : nodes;
    app.use('/api/internal/node-executions', createInternalNodeExecutionsRouter(writer as NodeExecutionRepository));
    server = app.listen(0, '127.0.0.1'); await once(server, 'listening');
    const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/internal`;
    const put = async (path: string, body: unknown, signed = true) => {
      const json = JSON.stringify(body);
      const time = String(Date.now());
      const response = await fetch(`${base}${path}`, { method: 'PUT', body: json,
        headers: { 'Content-Type': 'application/json', ...(signed ? { 'X-Timestamp': time,
          'X-Signature': sign(null, Buffer.from(`${time}.${json}`), keys.privateKey).toString('base64') } : {}) } });
      return { status: response.status, body: await response.json() };
    };
    const get = (path: string) => {
      const time = String(Date.now());
      return fetch(`${base}${path}`, { headers: { 'X-Timestamp': time,
        'X-Signature': sign(null, Buffer.from(`${time}.`), keys.privateKey).toString('base64') } });
    };
    await run({ raw, db, get, put, snapshot: () => ['flow_runs', 'node_executions', 'flow_events'].map(table => raw.prepare(`SELECT * FROM ${table} ORDER BY id`).all()) });
  } finally {
    if (server) { server.close(); await once(server, 'close'); }
    await db.close(); log.mockRestore(); warn.mockRestore();
  }
}

const accepted = (outcome: 'applied' | 'already_applied') => ({ status: 200, body: { success: true, data: { outcome, protocol } } });
const denied = { status: 409, body: { success: false } };
const legacyDenied = { status: 200, body: { success: true, data: { outcome: 'conflict' } } };

it('probes the mounted writer for the exact tuple without reading or writing storage', async () => {
  await fixture(async ({ db, get }) => {
    const access = [vi.spyOn(db, 'query'), vi.spyOn(db, 'exec'), vi.spyOn(db, 'transaction')];
    const path = '/node-executions/Missing%20Flow/Node%3A2/42/recovery-result-save-dispatch';
    const response = await get(path);
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toContain('no-store');
    expect(await response.json()).toEqual({ success: true, data: {
      protocol, flowId: 'Missing Flow', nodeId: 'Node:2', attempt: 42,
    } });
    for (const malformed of [fencedPath.replace('/flow/', '/%20/'), fencedPath.replace('/selected/', '/%00/'),
      fencedPath.replace('/selected/', `/${'n'.repeat(256)}/`),
      ...['0', '01', '-1', '1e0', '9007199254740992'].map(attempt => fencedPath.replace('/1/', `/${attempt}/`))]) {
      const invalid = await get(malformed);
      expect(invalid.status, malformed).toBe(400);
      expect(invalid.headers.get('cache-control')).toContain('no-store');
      expect(await invalid.json()).toEqual({ success: false });
    }
    expect((await get(legacyPath)).status).toBe(404);
    for (const spy of access) expect(spy).not.toHaveBeenCalled();
  });
});

it('requires signature and valid selectors, then appends and replays without touching history', async () => {
  await fixture(async ({ raw, put, snapshot }) => {
    expect(await put(recoveryResume, admission)).toEqual({ status: 200, body: { success: true } });
    const before = snapshot();
    expect((await put(fencedPath, dispatch, false)).status).toBe(401);
    expect((await put(fencedPath.replace('/1/', '/01/'), dispatch)).status).toBe(400);
    for (const body of [{ ...dispatch, retry_epoch: 0 }, { ...dispatch, retry_epoch: '1' }, { ...dispatch, dispatch_token: 'invalid' },
      { ...dispatch, additional: true }, { ...dispatch, system_context_json: '[]' }]) {
      expect((await put(fencedPath, body)).status).toBe(400);
    }
    expect(await put(fencedPath.replace('/flow/', '/FLOW/'), dispatch)).toEqual({ status: 404, body: { success: false } });
    expect(await put(fencedPath, { ...dispatch, workflow_id: 'WF' })).toEqual(denied);
    expect(await put(fencedPath, { ...dispatch, dispatch_token: oldToken })).toEqual(denied);
    expect(snapshot()).toEqual(before);

    const rows = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all() as { id: number; system_context_json: string }[];
    const [old] = rows();
    const context = { harmless: 1, resultSaveFencedRecoveryAdmission: 'fake', resultSaveExecutorCompletion: { retryEpoch: 1, dispatchToken: newToken } };
    const body = { ...dispatch, system_context_json: JSON.stringify(context) };
    expect(await put(fencedPath, body)).toEqual(accepted('applied'));
    const [historic, current] = rows();
    expect(historic).toEqual(old);
    expect(current.id).toBeGreaterThan(historic.id);
    expect(JSON.parse(current.system_context_json)).toEqual({ harmless: 1, resultSaveDispatchToken: newToken,
      resultSaveRetryEpoch: 1, resultSaveDispatchPrepared: true,
      resultSaveFencedRecoveryAdmission: { eventId: 'cortex-retry-admitted:1:request-1', dispatchToken: newToken } });
    const after = snapshot();
    expect(await put(fencedPath, body)).toEqual(accepted('already_applied'));
    expect(await put(fencedPath, { ...body, dispatch_token: anotherToken })).toEqual(denied);
    expect(await put(fencedPath, { ...body, executor_type: 'other' })).toEqual(denied);
    expect(snapshot()).toEqual(after);
  });
});

it('refuses legacy reservations for existing tuples and missing nodes or attempts in a fenced epoch', async () => {
  await fixture(async ({ put, snapshot }) => {
    expect((await put(recoveryResume, admission)).status).toBe(200);
    const before = snapshot();
    const downstream = (path: string) => path.replace('/selected/', '/downstream/');
    for (const path of [legacyPath, legacyPath.replace('/1/', '/2/'), downstream(legacyPath)]) {
      expect(await put(path, dispatch)).toEqual(legacyDenied);
    }
    expect(snapshot()).toEqual(before);

    // Rejections did not preempt either tuple; the versioned writer can reserve both.
    expect(await put(fencedPath, dispatch)).toEqual(accepted('applied'));
    const next = { ...dispatch, dispatch_token: anotherToken };
    expect(await put(downstream(fencedPath), next)).toEqual(accepted('applied'));
    const after = snapshot();
    expect(await put(legacyPath, dispatch)).toEqual(legacyDenied);
    expect(await put(downstream(legacyPath), next)).toEqual(legacyDenied);
    expect(await put(fencedPath, dispatch)).toEqual(accepted('already_applied'));
    expect(snapshot()).toEqual(after);
  });
});

it.each([false, true])('does not promote or acknowledge a legacy in-place projection (prepared: %s)', async prepared => {
  await fixture(async ({ raw, put, snapshot }) => {
    expect((await put(recoveryResume, admission)).status).toBe(200);
    // Simulate the older engine writer rebasing the old physical row in place.
    raw.prepare(`UPDATE node_executions SET status = 'running', completed_at = NULL, output_json = NULL, version = 2, system_context_json = ?`)
      .run(JSON.stringify({ resultSaveRetryEpoch: 1, resultSaveDispatchToken: newToken, resultSaveDispatchPrepared: prepared }));
    const before = snapshot();
    expect(await put(legacyPath, dispatch)).toEqual(legacyDenied);
    expect(await put(fencedPath, dispatch)).toEqual(denied);
    expect(snapshot()).toEqual(before);
  });
});

it('does not dispatch on ordinary, malformed, aliased or ambiguous admissions', async () => {
  await fixture(async ({ raw, put, snapshot }) => {
    expect((await put(legacyResume, checkpoint(1, false))).status).toBe(200);
    const ordinary = snapshot();
    expect(await put(fencedPath, dispatch)).toEqual(denied);
    expect(snapshot()).toEqual(ordinary);
    const downstream = legacyPath.replace('/selected/', '/downstream/');
    const fakeProof = { eventId: 'cortex-retry-admitted:1:request-1', dispatchToken: newToken };
    expect(await put(downstream, { ...dispatch, system_context_json: JSON.stringify({ resultSaveFencedRecoveryAdmission: fakeProof }) }))
      .toEqual({ status: 200, body: { success: true, data: { outcome: 'applied' } } });
    const row = raw.prepare("SELECT system_context_json FROM node_executions WHERE node_id = 'downstream'").pluck().get() as string;
    expect(JSON.parse(row)).not.toHaveProperty('resultSaveFencedRecoveryAdmission');
    const baselineId = String(raw.prepare("SELECT id FROM node_executions WHERE node_id = 'selected'").pluck().get());
    const event = raw.prepare(`INSERT INTO flow_events (event_id, flow_id, workflow_id, node_id, event_type, time, data_json)
       VALUES (?, 'flow', ?, 'selected', 'node_recovery_retry_admitted', 20, ?)`);
    const data = { retryEpoch: 1, requestId: 'request-1', priorNodeExecutionId: baselineId };
    for (const receipts of [
      [['cortex-retry-admitted:1:request-1', 'wf', JSON.stringify({ ...data, priorNodeExecutionId: undefined })]],
      [['cortex-retry-admitted:1:request-1', 'wf', JSON.stringify({ ...data, priorNodeExecutionId: 1 })]],
      [['cortex-retry-admitted:1:request-1', 'wf', JSON.stringify({ ...data, retryEpoch: 2 })]],
      [['cortex-retry-admitted:1:request-1', 'WF', JSON.stringify(data)]],
      [['cortex-retry-admitted:1:Request-1', 'wf', JSON.stringify(data)]],
      Array(2).fill(['cortex-retry-admitted:1:request-1', 'wf', JSON.stringify(data)]),
    ]) {
      raw.exec('DELETE FROM flow_events');
      for (const receipt of receipts) event.run(...receipt);
      const before = snapshot();
      expect(await put(fencedPath, dispatch)).toEqual(denied);
      // Presence of the journaled epoch is enough to deny the legacy path; do not
      // treat a malformed or ambiguous receipt as permission to fall back.
      expect(await put(legacyPath, dispatch)).toEqual(legacyDenied);
      expect(await put(downstream, dispatch)).toEqual(legacyDenied);
      expect(snapshot()).toEqual(before);
    }
  });
});

it('rolls back a reservation if its inserted physical ID does not exceed the admission watermark', async () => {
  await fixture(async ({ raw, put, snapshot }) => {
    expect((await put(recoveryResume, admission)).status).toBe(200);
    const data = JSON.stringify({ retryEpoch: 1, requestId: 'request-1', priorNodeExecutionId: '1000000' });
    raw.prepare('UPDATE flow_events SET data_json = ?').run(data);
    const before = snapshot();
    expect(await put(fencedPath, dispatch)).toEqual({ status: 500, body: {
      success: false, error: 'Internal Server Error', message: 'Result-save recovery-dispatch persistence failed',
    } });
    expect(snapshot()).toEqual(before);
  });
});

it('does not advertise or fall back when only an ordinary repository writer is available', async () => {
  await fixture(async ({ get, put, snapshot }) => {
    expect((await put(recoveryResume, admission)).status).toBe(200);
    const before = snapshot();
    const probe = await get(fencedPath);
    expect(probe.status).toBe(503);
    expect(probe.headers.get('cache-control')).toContain('no-store');
    expect(await probe.json()).toEqual({ success: false });
    expect(await put(fencedPath, dispatch)).toEqual({ status: 503, body: { success: false } });
    expect(snapshot()).toEqual(before);
  }, 'legacy');
});

it('blocks marked checkpoint admission and same-epoch acknowledgement on the rollback writer', async () => {
  await fixture(async ({ raw, put, snapshot }) => {
    const original = snapshot();
    expect((await put(legacyResume, checkpoint(1, true))).status).toBe(409);
    expect(snapshot()).toEqual(original);

    expect((await put(legacyResume, checkpoint(1, false))).status).toBe(200);
    const ordinary = snapshot();
    expect((await put(legacyResume, checkpoint(1, true))).status).toBe(409);
    expect(snapshot()).toEqual(ordinary);
    expect((await put(legacyResume, checkpoint(1, false))).status).toBe(200);
    expect(snapshot()).toEqual(ordinary);

    raw.exec(`UPDATE flow_runs SET status = 'failed', completed_at = 20, retry_epoch = 0, state_json = '{"workflowId":"wf"}'`);
    expect((await put(recoveryResume, admission)).status).toBe(200);
    const fenced = snapshot();
    expect((await put(legacyResume, checkpoint(1, true))).status).toBe(409);
    expect((await put(legacyResume, checkpoint(1, false))).status).toBe(409);
    expect(snapshot()).toEqual(fenced);

    raw.exec(`UPDATE flow_runs SET status = 'failed', completed_at = 30`);
    expect((await put(legacyResume, checkpoint(2, false))).status).toBe(200);
  });
});
