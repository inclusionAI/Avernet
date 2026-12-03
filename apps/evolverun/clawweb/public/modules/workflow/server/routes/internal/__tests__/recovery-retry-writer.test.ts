import { generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { createRequiredInternalEngineSignature } from '@avernet/clawweb-shared/server/middleware/internal-engine-signature';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../../repositories/node-execution-repository.js';
import { FENCED_DISPATCH_ADMISSION, FENCED_RETRY_PROTOCOL } from '../../../repositories/recovery-result-save-reservation.js';
import { RunRecoveryBatchSource } from '../../../services/run-recovery-batch/source.js';
import { createInternalNodeExecutionsRouter } from '../node-executions.js';
import { createInternalRunsRouter } from '../runs.js';

// Both the router's instanceof check and its repository must use the source under test.
vi.mock('@avernet/workflow/server/repositories/node-execution-repository', () => import('../../../repositories/node-execution-repository.js'));

afterEach(() => vi.unstubAllEnvs());

const keys = generateKeyPairSync('ed25519');
const publicKey = keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
const node = { flow_id: 'flow', workflow_id: 'wf', node_id: 'target', attempt: 1 };
const tuple = '/node-executions/flow/target/1';
const proof = (epoch: number, token: string) => JSON.stringify({ resultSaveRetryEpoch: epoch, resultSaveDispatchToken: token });
const dispatch = (retry_epoch: number, dispatch_token: string) => ({ retry_epoch, dispatch_token, workflow_id: 'wf', executor_type: 'embedded-agent' });
const withUntrustedCompletion = (context: string, dispatchToken: string) => JSON.stringify({ ...JSON.parse(context),
  [FENCED_DISPATCH_ADMISSION]: { eventId: 'forged', dispatchToken },
  resultSaveExecutorCompletion: { retryEpoch: 99, dispatchToken }, trace: 'callback-metadata' });
const admission = (retry_epoch: number) => ({ flow_id: 'flow', retry_epoch,
  state_json: JSON.stringify({ workflowId: 'wf', retryEpoch: retry_epoch, recoveryRetryProtocol: FENCED_RETRY_PROTOCOL,
    recoveryRetryRequestId: `request-${retry_epoch}`, nodeStates: { target: { status: 'pending', attempts: 0 } } }),
  recovery: { requestId: `request-${retry_epoch}`, nodeId: 'target' } });
const admissionPath = '/runs/flow/recovery-retry-resume/device-v1';

async function fixture(run: (f: {
  db: SqliteDatabase;
  request: (method: string, path: string, body?: Record<string, unknown>, signed?: boolean) => Promise<Response>;
  observe: (epoch: number, completedAt: number) => ReturnType<RunRecoveryBatchSource['observe']>;
}) => Promise<void>) {
  const db = new SqliteDatabase(new Database(':memory:'));
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite'); } finally { log.mockRestore(); warn.mockRestore(); }
  vi.stubEnv('CLAWWEB_PUBLIC_KEY', publicKey);
  const runs = new FlowRunRepository(db);
  const nodes = new NodeExecutionRepository(db);
  const app = express(); app.use(express.json());
  app.use('/runs', createRequiredInternalEngineSignature(publicKey), createInternalRunsRouter(runs, nodes, undefined, { authorizeRecoveryRetry: async () => true }));
  app.use('/node-executions', createRequiredInternalEngineSignature(publicKey), createInternalNodeExecutionsRouter(nodes));
  const server = app.listen(0, '127.0.0.1'); await once(server, 'listening');
  try {
    expect(await runs.insert({ flowId: 'flow', workflowId: 'wf', status: 'running', startedAt: 10,
      originBotId: 'bot:owner', stateJson: '{"workflowId":"wf"}' })).toBe(true);
    const request = (method: string, path: string, body?: Record<string, unknown>, signed = true) => {
      const json = body === undefined ? undefined : JSON.stringify(body);
      const time = String(Date.now());
      return fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}${path}`, { method, body: json,
        headers: { ...(json === undefined ? {} : { 'Content-Type': 'application/json' }), ...(signed ? { 'X-Timestamp': time,
          'X-Signature': sign(null, Buffer.from(`${time}.${json ?? ''}`), keys.privateKey).toString('base64') } : {}) } });
    };
    const source = new RunRecoveryBatchSource(db);
    await run({ db, request, observe: (epoch, completedAt) => source.observe('retry', 'wf', {
      requestId: `request-${epoch + 1}`, messageId: `request-${epoch + 1}`, sessionId: 'session',
      startedAt: (completedAt + 1) * 1_000, checkedAt: (completedAt + 5) * 1_000,
      target: { flowId: 'flow', epoch, completedAt }, botId: 'bot:owner',
    }, 'target') });
  } finally {
    server.close(); await once(server, 'close'); await db.close();
  }
}

it.each(['tuple', 'id'] as const)('fences the actual recovery dispatch and tracker writer (%s)', async mode => {
  await fixture(async ({ db, request, observe }) => {
    const rows = () => db.query<{ id: number; status: string; system_context_json: string }>('SELECT * FROM node_executions ORDER BY id');
    const register = async (epoch: number, token: string, title: string) => {
      const path = epoch === 0 ? `${tuple}/result-save-dispatch` : `${tuple}/recovery-result-save-dispatch`;
      const res = await request('PUT', path, { ...dispatch(epoch, token), node_title: title });
      if (res.status === 409 && epoch !== 0) return 'conflict';
      expect(res.status).toBe(200);
      const { data } = await res.json();
      if (epoch !== 0) expect(data.protocol).toBe(FENCED_RETRY_PROTOCOL);
      return data.outcome;
    };
    const admit = (epoch: number) => request('PUT', admissionPath, admission(epoch));
    const settle = (status: string, completed_at: number, retry_epoch: number) => request('PUT', '/runs/flow/completion', { status, completed_at, retry_epoch });
    const [oldToken, firstToken, secondToken] = [randomUUID(), randomUUID(), randomUUID()];
    const failed = { status: 'failed', completed_at: 14, system_context_json: proof(0, oldToken), output_json: '{"original":true}' };
    expect(await register(0, oldToken, 'original')).toBe('applied');
    expect((await request('PUT', `${tuple}/completion`, failed)).status).toBe(200);
    expect((await settle('failed', 14, 0)).status).toBe(200);
    const [old] = await rows();
    expect((await admit(1)).status).toBe(200);
    expect((await admit(1)).status).toBe(409); // reconcile by exact GET, never PUT replay
    expect(await observe(0, 14)).toEqual({ state: 'pending', newFlowId: null });

    // Tracker fallback must not fabricate an ID above the watermark, even at a different attempt.
    for (const body of [failed, { status: 'running', system_context_json: proof(0, oldToken) }, { status: 'running' }]) {
      for (const attempt of [1, 2]) expect((await request('POST', '/node-executions', { ...node, ...body, attempt })).status).toBe(409);
    }
    expect(await register(1, oldToken, 'rebased stale start')).toBe('conflict');
    expect(await register(1, firstToken, 'first retry')).toBe('applied');
    const [historical, current] = await rows();
    expect(historical).toEqual(old);
    expect(current.id).toBeGreaterThan(old.id);
    expect((await admit(1)).status).toBe(409); // No writable or receipt-only replay even after reserving.
    expect(await register(1, firstToken, 'replay must not rewrite')).toBe('already_applied');
    const replay = await request('POST', '/node-executions', { ...node, status: 'running', system_context_json: proof(1, firstToken) });
    expect(replay.status).toBe(201);
    expect((await replay.json()).data.insertId).toBe(current.id);
    expect(await rows()).toEqual([old, current]);

    const currentPath = mode === 'id' ? `/node-executions/${current.id}` : tuple;
    for (const stale of [undefined, proof(0, oldToken), proof(1, oldToken), proof(0, firstToken)]) {
      expect((await request('PUT', `${currentPath}/completion`, { ...failed, system_context_json: stale })).status).toBe(404);
    }
    expect((await request('PUT', `/node-executions/${old.id}/completion`, { ...failed, system_context_json: proof(1, firstToken) })).status).toBe(404);
    expect((await request('PUT', `${tuple}/progress`, { message: 'could be stale' })).status).toBe(404);
    expect(await rows()).toEqual([old, current]);

    expect((await request('PUT', `${currentPath}/completion`, { ...failed, completed_at: 23,
      system_context_json: withUntrustedCompletion(proof(1, firstToken), oldToken) })).status).toBe(200);
    expect(await register(1, firstToken, 'terminal replay')).toBe('conflict');
    expect((await settle('failed', 23, 1)).status).toBe(200);
    expect(await observe(0, 14)).toEqual({ state: 'failed', newFlowId: null, target: { flowId: 'flow', epoch: 1, completedAt: 23 } });
    const firstRetry = (await rows())[1];
    expect(JSON.parse(firstRetry.system_context_json)).toMatchObject({ resultSaveDispatchPrepared: true,
      [FENCED_DISPATCH_ADMISSION]: { eventId: 'cortex-retry-admitted:1:request-1', dispatchToken: firstToken },
      resultSaveExecutorCompletion: { retryEpoch: 1, dispatchToken: firstToken }, trace: 'callback-metadata' });

    expect((await admit(2)).status).toBe(200);
    expect(await register(2, oldToken, 'rebased oldest token')).toBe('conflict');
    expect(await register(2, secondToken, 'second retry')).toBe('applied');
    const secondRetry = (await rows())[2];
    expect(secondRetry.id).toBeGreaterThan(firstRetry.id);
    expect((await request('PUT', `${tuple}/completion`, {
      status: 'succeeded', completed_at: 28, system_context_json: proof(2, secondToken),
    })).status).toBe(200);
    expect((await settle('succeeded', 28, 2)).status).toBe(200);
    expect(await observe(1, 23)).toEqual({ state: 'succeeded', newFlowId: null });
    const after = await rows();
    expect(after).toEqual([old, firstRetry, expect.objectContaining({ id: secondRetry.id, status: 'succeeded' })]);
    expect(JSON.parse(after[2].system_context_json).resultSaveExecutorCompletion).toEqual({ retryEpoch: 2, dispatchToken: secondToken });
  });
});

it('uses only the exact current generation for block, atomic failure and their replays', async () => {
  await fixture(async ({ db, request }) => {
    const oldToken = randomUUID(); const dispatchToken = randomUUID();
    const put = async (suffix: string, body: Record<string, unknown>) => {
      const res = await request('PUT', `${tuple}/${suffix}`, body);
      expect(res.status).toBe(200);
      return res.json();
    };
    expect((await put('result-save-dispatch', dispatch(0, oldToken))).data.outcome).toBe('applied');
    expect((await request('PUT', `${tuple}/completion`, { status: 'failed', completed_at: 14, system_context_json: proof(0, oldToken) })).status).toBe(200);
    expect((await request('PUT', '/runs/flow/completion', { status: 'failed', completed_at: 14, retry_epoch: 0 })).status).toBe(200);
    const query = () => db.query<{ system_context_json: string }>('SELECT * FROM node_executions ORDER BY id');
    const [old] = await query();
    expect((await request('PUT', admissionPath, admission(1))).status).toBe(200);
    expect((await put('recovery-result-save-dispatch', dispatch(1, dispatchToken))).data.outcome).toBe('applied');
    const before = await query();
    for (const endpoint of ['result-save-blocked', 'result-save-failed']) {
      for (const body of [{ retry_epoch: 0, dispatch_token: oldToken }, { retry_epoch: 1, dispatch_token: oldToken }]) {
        expect(await put(endpoint, body)).toEqual({ outcome: 'conflict' });
      }
    }
    expect(await query()).toEqual(before);
    const { retry_epoch, dispatch_token } = dispatch(1, dispatchToken);
    const current = { retry_epoch, dispatch_token };
    expect(await put('result-save-blocked', current)).toEqual({ outcome: 'applied' });
    expect(await put('result-save-blocked', current)).toEqual({ outcome: 'already_applied' });
    expect(await put('result-save-failed', current)).toEqual({ outcome: 'applied' });
    const after = await query();
    expect(after).toMatchObject([old, { status: 'failed', version: 3 }]);
    expect(JSON.parse(after[1].system_context_json)).not.toHaveProperty('resultSaveExecutorCompletion');
    expect(await put('result-save-failed', current)).toEqual({ outcome: 'already_applied' });
    expect(await query()).toEqual(after);
  });
});

it.each(['tuple', 'id'] as const)('keeps ordinary insert and completion metadata from supplying executor proof (%s)', async mode => {
  await fixture(async ({ db, request }) => {
    const forged = withUntrustedCompletion('{}', randomUUID());
    const start = await request('POST', '/node-executions', { ...node, status: 'running', system_context_json: forged });
    expect(start.status).toBe(201);
    const id = (await start.json()).data.insertId;
    const context = async () => JSON.parse((await db.query<{ system_context_json: string }>(
      'SELECT system_context_json FROM node_executions WHERE id = ?', [id]))[0].system_context_json);
    expect(await context()).toEqual({ trace: 'callback-metadata' });
    expect((await request('PUT', `${mode === 'id' ? `/node-executions/${id}` : tuple}/completion`, {
      status: 'succeeded', completed_at: 14, system_context_json: withUntrustedCompletion('{"other":1}', randomUUID()),
    })).status).toBe(200);
    expect(await context()).toEqual({ other: 1, trace: 'callback-metadata' });
  });
});

it.each(['ordinary-dispatch', 'reconcile'] as const)('does not treat %s as completion of a versioned reservation', async mode => {
  await fixture(async ({ db, request, observe }) => {
    const original = randomUUID(); const retry = randomUUID();
    const finishParent = (retry_epoch: number, completed_at: number) => request('PUT', '/runs/flow/completion', {
      status: 'failed', completed_at, retry_epoch,
    });
    expect((await request('PUT', `${tuple}/result-save-dispatch`, dispatch(0, original))).status).toBe(200);
    expect((await request('PUT', `${tuple}/completion`, { status: 'failed', completed_at: 14, system_context_json: proof(0, original) })).status).toBe(200);
    expect((await finishParent(0, 14)).status).toBe(200);
    expect((await request('PUT', admissionPath, admission(1))).status).toBe(200);

    const versioned = mode === 'reconcile';
    const endpoint = versioned ? 'recovery-result-save-dispatch' : 'result-save-dispatch';
    const result = await request('PUT', `${tuple}/${endpoint}`, { ...dispatch(1, retry), system_context_json: withUntrustedCompletion('{}', retry) });
    expect(result.status).toBe(200);
    expect((await result.json()).data.outcome).toBe(versioned ? 'applied' : 'conflict');
    if (!versioned) {
      // A mixed-version writer may already have left a same-epoch projection, but it cannot prove a fenced execution.
      expect(await db.query('SELECT id FROM node_executions')).toHaveLength(1);
      await db.exec(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, executor_type, status,
        started_at, version, system_context_json) VALUES ('flow', 'wf', 'target', 1, 'embedded-agent', 'running', ?, 1, ?)`,
      [Math.floor(Date.now() / 1_000), JSON.stringify({ ...JSON.parse(proof(1, retry)), resultSaveDispatchPrepared: true })]);
      expect((await request('PUT', `${tuple}/completion`, { status: 'failed', completed_at: 23,
        system_context_json: withUntrustedCompletion(proof(1, retry), retry) })).status).toBe(200);
    }
    expect((await finishParent(1, 23)).status).toBe(200);
    if (versioned) expect((await request('PUT', '/node-executions/flow/reconcile-stale-running', { flow_status: 'failed', retry_epoch: 1 })).status).toBe(200);
    const [row] = await db.query<{ status: string; system_context_json: string }>('SELECT * FROM node_executions ORDER BY id DESC LIMIT 1');
    expect(row.status).toBe('failed');
    const context = JSON.parse(row.system_context_json);
    expect(context).not.toHaveProperty('resultSaveExecutorCompletion');
    if (versioned) expect(context[FENCED_DISPATCH_ADMISSION]).toEqual({ eventId: 'cortex-retry-admitted:1:request-1', dispatchToken: retry });
    else expect(context).not.toHaveProperty(FENCED_DISPATCH_ADMISSION);
    expect(await observe(0, 14)).toEqual({ state: 'pending', newFlowId: null });
  });
});

it('admits a reset with marked higher attempts and ignores an unrelated case-variant node', async () => {
  await fixture(async ({ db, request }) => {
    const reserve = async (attempt: number, epoch: number, token: string) => {
      const endpoint = epoch === 0 ? 'result-save-dispatch' : 'recovery-result-save-dispatch';
      const response = await request('PUT', `/node-executions/flow/target/${attempt}/${endpoint}`, dispatch(epoch, token));
      expect(response.status).toBe(200);
      expect((await response.json()).data.outcome).toBe('applied');
    };
    const finish = async (attempt: number, epoch: number, token: string) => {
      expect((await request('PUT', `/node-executions/flow/target/${attempt}/completion`, {
        status: 'failed', completed_at: 14, system_context_json: proof(epoch, token),
      })).status).toBe(200);
    };
    for (const attempt of [1, 2]) {
      const dispatchId = randomUUID();
      await reserve(attempt, 0, dispatchId);
      await finish(attempt, 0, dispatchId);
    }
    await db.exec(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, status, started_at)
      VALUES ('flow', 'wf', 'Target', 2, 'failed', 1)`);
    expect((await request('PUT', '/runs/flow/completion', { status: 'failed', completed_at: 14, retry_epoch: 0 })).status).toBe(200);
    const rows = () => db.query('SELECT * FROM node_executions ORDER BY id');
    const before = await rows();

    expect((await request('PUT', admissionPath, admission(1))).status).toBe(200);
    for (const attempt of [1, 2]) {
      const dispatchId = randomUUID();
      await reserve(attempt, 1, dispatchId);
      await finish(attempt, 1, dispatchId);
    }
    expect(await rows()).toEqual([...before,
      expect.objectContaining({ node_id: 'target', attempt: 1, status: 'failed' }),
      expect.objectContaining({ node_id: 'target', attempt: 2, status: 'failed' }),
    ]);
  });
});

it.each([
  ['unmarked tuple', "UPDATE node_executions SET system_context_json = NULL"],
  ['implicit epoch zero', `UPDATE node_executions SET system_context_json = '{"resultSaveDispatchToken":"legacy"}'`],
  ['missing dispatch token', `UPDATE node_executions SET system_context_json = '{"resultSaveRetryEpoch":0}'`],
  ['malformed context', "UPDATE node_executions SET system_context_json = '{malformed'"],
  ['future generation', `UPDATE node_executions SET system_context_json = '${proof(1, 'unexpected')}'`],
  ['invalid version', 'UPDATE node_executions SET version = 0'],
  ['ID outside the writer CAS range', 'UPDATE node_executions SET id = 9007199254740995'],
  ['missing fence column', 'ALTER TABLE node_executions DROP COLUMN system_context_json'],
  ['ambiguous same-epoch tuple', `INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, status, started_at, system_context_json)
    VALUES ('flow', 'wf', 'target', 1, 'failed', 1, '${proof(0, 'duplicate')}')`],
  ['unmarked higher attempt', `INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, status, started_at)
    VALUES ('flow', 'wf', 'target', 2, 'failed', 1)`],
  ['wrong-workflow higher attempt', `INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, status, started_at, system_context_json)
    VALUES ('flow', 'other', 'target', 2, 'failed', 1, '${proof(0, 'wrong-workflow')}')`],
  ['unique attempt key', 'CREATE UNIQUE INDEX legacy_tuple ON node_executions (attempt, node_id, flow_id)'],
])('does not reopen the failed generation with %s', async (_label, mutate) => {
  await fixture(async ({ db, request }) => {
    const dispatchId = randomUUID();
    const started = await request('PUT', `${tuple}/result-save-dispatch`, dispatch(0, dispatchId));
    expect((await started.json()).data.outcome).toBe('applied');
    expect((await request('PUT', `${tuple}/completion`, { status: 'failed', completed_at: 14, system_context_json: proof(0, dispatchId) })).status).toBe(200);
    expect((await request('PUT', '/runs/flow/completion', { status: 'failed', completed_at: 14, retry_epoch: 0 })).status).toBe(200);
    await db.exec(mutate);
    const snapshot = async () => ({
      runs: await db.query('SELECT * FROM flow_runs'),
      nodes: await db.query('SELECT * FROM node_executions ORDER BY id'),
      events: await db.query('SELECT * FROM flow_events ORDER BY id'),
    });
    const before = await snapshot();
    expect((await request('PUT', admissionPath, admission(1), false)).status).toBe(401);
    const response = await request('PUT', admissionPath, admission(1));
    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ success: false });
    expect((await request('GET', admissionPath)).status).toBe(200); // still advertises protocol, not eligibility
    expect((await request('GET', `${admissionPath}?epoch=1&requestId=request-1&nodeId=target`)).status).toBe(404);
    expect(await snapshot()).toEqual(before);
  });
});
