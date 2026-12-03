import { generateKeyPairSync, sign } from 'node:crypto';
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { createInternalRecoveryRetryRouter } from '../recovery-retry.js';
import { createInternalRunsRouter, type RecoveryRetryAuthorization } from '../runs.js';

const RECEIPT_QUERY = '?epoch=3&requestId=first&nodeId=content-analysis';
const AUTH_QUERY = `${RECEIPT_QUERY}&authorize=1`;
const CAPABILITY = { flowId: 'flow', protocol: 'clawweb-fenced-retry.v1' };

const keys = generateKeyPairSync('ed25519');
const publicKey = keys.publicKey.export({ type: 'spki', format: 'der' }).toString('base64');
afterEach(() => vi.unstubAllEnvs());

async function fixture(backend: 'current' | 'put-only' | 'unavailable' = 'current', policy: 'allow' | 'missing' | 'durable' = 'allow') {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE, status TEXT, retry_epoch INTEGER,
    completed_at INTEGER, state_json TEXT, params_json TEXT, gmt_modified INTEGER, parent_flow_id TEXT);
    INSERT INTO flow_runs VALUES ('flow', 'workflow', 'failed', 2, 30, '{"workflowId":"workflow","retryEpoch":2}', NULL, 50, NULL);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT, workflow_id TEXT, node_id TEXT, status TEXT, started_at INTEGER,
      attempt INTEGER DEFAULT 1, version INTEGER DEFAULT 1, system_context_json TEXT DEFAULT '{"resultSaveRetryEpoch":2,"resultSaveDispatchToken":"prior"}');
    INSERT INTO node_executions (id, flow_id, workflow_id, node_id, status, started_at)
      VALUES (1, 'flow', 'workflow', 'content-analysis', 'failed', 10);
    CREATE TABLE flow_events (event_id TEXT COLLATE NOCASE, flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE,
      node_id TEXT COLLATE NOCASE, event_type TEXT COLLATE NOCASE,
      time INTEGER, data_json TEXT, gmt_create INTEGER, gmt_modified INTEGER);
    CREATE TABLE recovery_grants (flow_id TEXT, epoch INTEGER, node_id TEXT, request_id TEXT,
      PRIMARY KEY (flow_id, epoch, node_id, request_id));`);
  vi.stubEnv('CLAWWEB_PUBLIC_KEY', publicKey);
  const repo = new FlowRunRepository(db);
  const checkGrant = vi.fn<RecoveryRetryAuthorization>(async (handle, { flowId, epoch, nodeId, requestId }) => {
    if (policy === 'allow') return true;
    const rows = await handle.query('SELECT 1 FROM recovery_grants WHERE flow_id = ? AND epoch = ? AND node_id = ? AND request_id = ?',
      [flowId, epoch, nodeId, requestId]);
    return rows.length === 1;
  });
  const seen: { transaction: boolean; root: boolean }[] = [];
  const authorize: RecoveryRetryAuthorization | undefined = policy === 'missing' ? undefined : async (handle, input) => {
    seen.push({ transaction: raw.inTransaction, root: handle === db });
    return checkGrant(handle, input);
  };
  const app = express(); app.use(express.json()); app.use('/api/internal/runs', backend === 'put-only'
    ? createInternalRecoveryRetryRouter({ resumeRecoveryRetry: repo.resumeRecoveryRetry.bind(repo) }, authorize)
    : createInternalRunsRouter(backend === 'unavailable' ? null : repo, undefined, undefined, { authorizeRecoveryRetry: authorize }));
  const server = app.listen(0, '127.0.0.1'); await once(server, 'listening');
  const root = `http://127.0.0.1:${(server.address() as AddressInfo).port}/api/internal/runs`;
  const headers = (body = '', signed = true) => {
    if (!signed) return {};
    const time = String(Date.now());
    return { 'X-Timestamp': time, 'X-Signature': sign(null, Buffer.from(`${time}.${body}`), keys.privateKey).toString('base64') };
  };
  const get = (query = '', flowId = 'flow', signed = true) => fetch(`${root}/${flowId}/recovery-retry-resume/device-v1${query}`, { headers: headers('', signed) });
  const put = (input: { flowId?: string; bodyFlowId?: string; requestId?: string; nodeId?: string; epoch?: number;
    legacy?: 'bare' | 'checkpoint'; obsoleteRecoveryPath?: boolean; signed?: boolean } = {}) => {
    const epoch = input.epoch ?? 3;
    const checkpoint = JSON.stringify({ workflowId: 'workflow', retryEpoch: epoch,
      ...(input.legacy ? {} : { recoveryRetryProtocol: CAPABILITY.protocol, recoveryRetryRequestId: input.requestId ?? 'first' }) });
    const body = JSON.stringify({ retry_epoch: epoch, ...(input.legacy === 'bare' ? {} : { state_json: checkpoint }),
      ...(input.legacy ? {} : { flow_id: input.bodyFlowId ?? input.flowId ?? 'flow', recovery: { requestId: input.requestId ?? 'first', nodeId: input.nodeId ?? 'content-analysis' } }) });
    return fetch(`${root}/${input.flowId ?? 'flow'}/${input.legacy ? 'retry-resume' : input.obsoleteRecoveryPath ? 'recovery-retry-resume' : 'recovery-retry-resume/device-v1'}`, {
      method: 'PUT', headers: { ...headers(body, input.signed), 'Content-Type': 'application/json' }, body,
    });
  };
  return { raw, get, put, checkGrant, seen, flow: () => raw.prepare('SELECT status, retry_epoch, completed_at FROM flow_runs').get(),
    snapshot: () => ['flow_runs', 'node_executions', 'flow_events', 'recovery_grants']
      .map(table => raw.prepare(`SELECT * FROM ${table} ORDER BY rowid`).all()),
    events: () => raw.prepare('SELECT event_id, flow_id, workflow_id, node_id, event_type FROM flow_events').all(),
    close: async () => { server.close(); await once(server, 'close'); await db.close(); } };
}

it('reports the protocol only for an exact existing flow, even on a read-only database', async () => {
  const f = await fixture();
  try {
    f.raw.pragma('query_only = ON');
    const response = await f.get();
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.json()).toEqual({ success: true, data: CAPABILITY });
    expect((await f.get('', 'FLOW')).status).toBe(404);
    expect((await f.get('', 'missing')).status).toBe(404);
    expect((await f.get('', 'bad%20flow')).status).toBe(400);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 2, completed_at: 30 });
    expect(f.events()).toEqual([]);
  } finally { await f.close(); }
});

it('requires a signature and an explicitly configured grant policy without changing the original run', async () => {
  const f = await fixture('current', 'missing');
  try {
    const before = f.snapshot();
    expect((await f.get(AUTH_QUERY, 'flow', false)).status).toBe(401);
    expect((await f.get(RECEIPT_QUERY, 'flow', false)).status).toBe(401);
    expect((await f.get('', 'flow', false)).status).toBe(401);
    expect((await f.put({ signed: false })).status).toBe(401);
    expect((await f.get(AUTH_QUERY)).status).toBe(503);
    expect((await f.put()).status).toBe(503);
    expect((await f.put({ obsoleteRecoveryPath: true })).status).toBe(503);
    expect((await f.get()).status).toBe(200); // Neither a grant nor an admission receipt.
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    expect(f.seen).toEqual([]);
    expect(f.snapshot()).toEqual(before);
  } finally { await f.close(); }
});

it('checks an exact durable grant in read-only preflight and rechecks it in the locked admission transaction', async () => {
  const f = await fixture('current', 'durable');
  try {
    const before = f.snapshot();
    expect((await f.get(AUTH_QUERY)).status).toBe(404);
    expect((await f.put()).status).toBe(409);
    expect(f.snapshot()).toEqual(before);
    expect(f.seen).toEqual([{ transaction: false, root: true }, { transaction: true, root: false }]);
    for (const [, input] of f.checkGrant.mock.calls) {
      expect(input).toEqual({ flowId: 'flow', epoch: 3, nodeId: 'content-analysis', requestId: 'first' });
    }
    f.raw.exec(`INSERT INTO recovery_grants VALUES ('flow', 3, 'content-analysis', 'first')`);
    f.raw.pragma('query_only = ON');
    const granted = f.snapshot();
    const response = await f.get(AUTH_QUERY);
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.json()).toEqual({ success: true,
      data: { ...CAPABILITY, authorize: 1, epoch: 3, requestId: 'first', nodeId: 'content-analysis' } });
    for (const query of [AUTH_QUERY.replace('=3', '=4'), AUTH_QUERY.replace('first', 'First'),
      AUTH_QUERY.replace('content-analysis', 'Content-analysis')]) {
      expect((await f.get(query)).status, query).toBe(404);
    }
    expect((await f.get(AUTH_QUERY, 'FLOW')).status).toBe(404);
    expect((await f.get(AUTH_QUERY, 'missing')).status).toBe(404);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    expect(f.snapshot()).toEqual(granted);
    f.raw.pragma('query_only = OFF');
    f.raw.exec('DELETE FROM recovery_grants');
    const denied = await f.put(); // A preflight grant is not a reusable write permission.
    expect(denied.status).toBe(409);
    expect(await denied.json()).toEqual({ success: false, code: 'retry_not_admitted',
      data: { ...CAPABILITY, epoch: 3, requestId: 'first', nodeId: 'content-analysis' } });
    expect(f.snapshot()).toEqual(before);
    f.raw.exec(`INSERT INTO recovery_grants VALUES ('flow', 3, 'content-analysis', 'first')`);
    expect((await f.put({ requestId: 'other' })).status).toBe(409);
    expect((await f.put()).status).toBe(200);
    expect(f.snapshot()[3]).toEqual(granted[3]); // The admission CAS and receipt consume the epoch, not the grant row.
    f.raw.exec('DELETE FROM recovery_grants');
    f.checkGrant.mockClear();
    const admitted = f.snapshot();
    expect((await f.put()).status).toBe(409); // Only exact, read-only GET may recover the receipt.
    expect((await f.get(RECEIPT_QUERY)).status).toBe(200);
    expect((await f.put({ requestId: 'other' })).status).toBe(409);
    expect(f.checkGrant).not.toHaveBeenCalled();
    expect(f.snapshot()).toEqual(admitted);
  } finally { await f.close(); }
});

it.each([
  `UPDATE node_executions SET system_context_json = '{}'`,
  `INSERT INTO node_executions (id, flow_id, workflow_id, node_id, status, started_at, attempt, system_context_json)
     VALUES (2, 'flow', 'workflow', 'content-analysis', 'failed', 9, 2, NULL)`,
  `INSERT INTO node_executions (id, flow_id, workflow_id, node_id, status, started_at, attempt, system_context_json)
     VALUES (2, 'flow', 'workflow', 'content-analysis', 'succeeded', 10, 2, '{"resultSaveRetryEpoch":2,"resultSaveDispatchToken":"distinct"}')`,
  `CREATE UNIQUE INDEX legacy_attempt ON node_executions (flow_id, node_id, attempt)`,
  `UPDATE flow_runs SET parent_flow_id = 'parent'`,
])('refuses an otherwise granted selector when history does not support admission: %s', async sql => {
  const f = await fixture('current', 'durable');
  try {
    f.raw.exec(`INSERT INTO recovery_grants VALUES ('flow', 3, 'content-analysis', 'first')`);
    expect((await f.get(AUTH_QUERY)).status).toBe(200);
    f.raw.exec(sql);
    const before = f.snapshot();
    f.raw.pragma('query_only = ON');
    expect((await f.get(AUTH_QUERY)).status).toBe(404);
    f.raw.pragma('query_only = OFF');
    expect((await f.put()).status).toBe(409);
    expect(f.snapshot()).toEqual(before);
  } finally { await f.close(); }
});

it('rejects malformed and ambiguous authorization queries before consulting the policy', async () => {
  const f = await fixture();
  try {
    for (const query of ['?authorize=1', AUTH_QUERY.replace('authorize=1', 'authorize=true'), AUTH_QUERY.replace('=3', '=03'),
      AUTH_QUERY.replace('&nodeId=content-analysis', ''), AUTH_QUERY.replace('&requestId=first', ''),
      `${AUTH_QUERY}&authorize=1`, `${AUTH_QUERY}&epoch=3`, `${AUTH_QUERY}&extra=1`]) {
      expect((await f.get(query)).status, query).toBe(400);
    }
    expect(f.checkGrant).not.toHaveBeenCalled();
  } finally { await f.close(); }
});

it('reads the exact PUT admission receipt without requiring current restart state or new execution', async () => {
  const f = await fixture();
  try {
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    expect((await f.put()).status).toBe(200);
    f.raw.exec(`UPDATE flow_runs SET status = 'failed', retry_epoch = 4, completed_at = 99`);
    f.raw.pragma('query_only = ON');
    const response = await f.get(RECEIPT_QUERY);
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(await response.json()).toEqual({ success: true,
      data: { ...CAPABILITY, epoch: 3, requestId: 'first', nodeId: 'content-analysis' } });
    for (const query of [RECEIPT_QUERY.replace('=3', '=4'), RECEIPT_QUERY.replace('first', 'First'),
      RECEIPT_QUERY.replace('content-analysis', 'Content-analysis')]) {
      expect((await f.get(query)).status, query).toBe(404);
    }
    expect((await f.get(RECEIPT_QUERY, 'FLOW')).status).toBe(404);
    expect((await f.get(RECEIPT_QUERY, 'missing')).status).toBe(404);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 4, completed_at: 99 });
    expect(f.events()).toHaveLength(1);
    expect(f.raw.prepare('SELECT id, status FROM node_executions').all()).toEqual([{ id: 1, status: 'failed' }]);
  } finally { await f.close(); }
});

it('refuses missing or malformed watermarks and ambiguous receipts on readback and PUT replay', async () => {
  const f = await fixture();
  try {
    expect((await f.put()).status).toBe(200);
    const receipt = { retryEpoch: 3, requestId: 'first', priorNodeExecutionId: '9007199254740993' };
    const getJson = f.raw.prepare('SELECT data_json FROM flow_events').pluck();
    const replaceJson = f.raw.prepare('UPDATE flow_events SET data_json = ?');
    expect(JSON.parse(getJson.get() as string)).toEqual({ ...receipt, priorNodeExecutionId: '1' });
    // Validate historical receipts without coercing a large decimal watermark into a JS number.
    replaceJson.run(JSON.stringify(receipt));
    expect((await f.get(RECEIPT_QUERY)).status).toBe(200);
    for (const invalid of [null, 'broken', '{}', JSON.stringify({ ...receipt, retryEpoch: '3' }),
      JSON.stringify({ ...receipt, requestId: 'First' }), JSON.stringify({ ...receipt, priorNodeExecutionId: 1 }),
      JSON.stringify({ ...receipt, priorNodeExecutionId: '09007199254740993' })]) {
      replaceJson.run(invalid);
      const before = f.snapshot();
      expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
      expect((await f.put()).status).toBe(409);
      expect(f.snapshot()).toEqual(before);
    }
    replaceJson.run(JSON.stringify(receipt));
    f.raw.exec(`INSERT INTO flow_events SELECT 'cortex-retry-admitted:3:other', flow_id, workflow_id,
      node_id, event_type, time, data_json, gmt_create, gmt_modified FROM flow_events`);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    expect((await f.put()).status).toBe(409);
  } finally { await f.close(); }
});

it('does not read a receipt for a different flow, workflow, or event type', async () => {
  const f = await fixture();
  try {
    expect((await f.put()).status).toBe(200);
    f.raw.exec(`UPDATE flow_events SET flow_id = 'FLOW'`);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    f.raw.exec(`UPDATE flow_events SET flow_id = 'flow'; UPDATE flow_runs SET workflow_id = 'Workflow'`);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    f.raw.exec(`UPDATE flow_runs SET workflow_id = 'workflow'; UPDATE flow_events SET event_type = 'Node_recovery_retry_admitted'`);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
  } finally { await f.close(); }
});

it('rejects partial, duplicated, extra and invalid receipt selectors', async () => {
  const f = await fixture();
  try {
    f.raw.pragma('query_only = ON');
    for (const query of ['?epoch=3', '?epoch=3&requestId=first', '?requestId=first&nodeId=content-analysis',
      `${RECEIPT_QUERY}&epoch=3`, `${RECEIPT_QUERY}&requestId=first`, `${RECEIPT_QUERY}&nodeId=content-analysis`,
      `${RECEIPT_QUERY}&__proto__=ignored`, '?unrelated', `?${RECEIPT_QUERY}`, RECEIPT_QUERY.replace('epoch=', 'epoch[]='),
      RECEIPT_QUERY.replace('first', ''), RECEIPT_QUERY.replace('first', 'bad%20request'),
      RECEIPT_QUERY.replace('content-analysis', 'bad%2Fnode'),
      ...['', '-3', '0', '03', '3.0', '3e0', '9007199254740992'].map(epoch => RECEIPT_QUERY.replace('=3', `=${epoch}`))]) {
      const response = await f.get(query);
      expect(response.status, query).toBe(400);
      expect(await response.json()).toEqual({ success: false });
    }
  } finally { await f.close(); }
});

it.each(['put-only', 'unavailable'] as const)('fails closed with a %s backend', async backend => {
  const f = await fixture(backend);
  try {
    for (const query of ['', RECEIPT_QUERY]) {
      const response = await f.get(query);
      expect(response.status).toBe(503);
      expect(await response.json()).toEqual({ success: false });
    }
    if (backend === 'put-only') expect((await f.put()).status).toBe(200);
  } finally { await f.close(); }
});

it('fails closed without exposing errors when the receipt read is unavailable', async () => {
  const f = await fixture();
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try {
    f.raw.exec('DROP TABLE flow_events');
    const response = await f.get(RECEIPT_QUERY);
    expect(response.status).toBe(500);
    expect(await response.json()).toEqual({ success: false });
    expect(warn.mock.calls).toEqual([['[internal-runs] recovery retry readback failed']]);
  } finally { warn.mockRestore(); await f.close(); }
});

it('commits the failed-run CAS and one exact admission receipt; a different request cannot share the retry', async () => {
  const f = await fixture();
  try {
    const responses = await Promise.all([f.put(), f.put({ requestId: 'other' })]);
    expect(responses.map(r => r.status).sort()).toEqual([200, 409]);
    const winner = responses[0].ok ? 'first' : 'other';
    expect(f.events()).toEqual([{ event_id: `cortex-retry-admitted:3:${winner}`, flow_id: 'flow', workflow_id: 'workflow',
      node_id: 'content-analysis', event_type: 'node_recovery_retry_admitted' }]);
    expect(f.flow()).toEqual({ status: 'running', retry_epoch: 3, completed_at: null });
    expect((await f.put({ requestId: winner })).status).toBe(409);
    expect((await f.get(RECEIPT_QUERY.replace('requestId=first', `requestId=${winner}`))).status).toBe(200);
    expect((await f.put({ requestId: winner, nodeId: 'different' })).status).toBe(409);
    expect((await f.put({ legacy: 'bare' })).status).toBe(409);
    expect((await f.put({ flowId: 'FLOW', legacy: 'bare' })).status).toBe(409);
    expect((await f.put({ legacy: 'checkpoint' })).status).toBe(409);
    expect(f.events()).toHaveLength(1);
    f.raw.exec(`UPDATE flow_runs SET status = 'failed', completed_at = 99`);
    expect((await f.put({ requestId: winner })).status).toBe(409);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 3, completed_at: 99 });
  } finally { await f.close(); }
});

it('rejects an invalid token, unknown identity, newer execution, completed success and child run', async () => {
  const f = await fixture();
  try {
    expect((await f.put({ requestId: 'invalid space' })).status).toBe(400);
    expect((await f.put({ flowId: 'FLOW' })).status).toBe(404);
    expect((await f.put({ bodyFlowId: 'other' })).status).toBe(400);
    expect((await f.put({ nodeId: 'Content-analysis' })).status).toBe(409);
    f.raw.exec(`INSERT INTO node_executions (id, flow_id, workflow_id, node_id, status, started_at) VALUES (2, 'flow', 'workflow', 'content-analysis', 'succeeded', 10)`);
    expect((await f.put()).status).toBe(409);
    f.raw.exec(`DELETE FROM node_executions WHERE id = 2; UPDATE flow_runs SET status = 'succeeded'`);
    expect((await f.put()).status).toBe(409);
    f.raw.exec(`UPDATE flow_runs SET status = 'failed', parent_flow_id = 'parent'`);
    expect((await f.put()).status).toBe(409);
    expect(f.events()).toEqual([]);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 2, completed_at: 30 });
  } finally { await f.close(); }
});

it('rolls back retry admission if persisting its receipt fails', async () => {
  const f = await fixture();
  try {
    f.raw.exec(`CREATE TRIGGER deny_event BEFORE INSERT ON flow_events BEGIN SELECT RAISE(ABORT, 'no event'); END;`);
    expect((await f.put()).status).toBe(500);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 2, completed_at: 30 });
    expect(f.events()).toEqual([]);
  } finally { await f.close(); }
});

it('does not claim the running generation of a legacy retry', async () => {
  const f = await fixture();
  try {
    expect((await f.put({ legacy: 'checkpoint' })).status).toBe(200);
    expect((await f.get(RECEIPT_QUERY)).status).toBe(404);
    expect((await f.put()).status).toBe(409);
    expect(f.events()).toEqual([]);
  } finally { await f.close(); }
});

it.each(['received', 'failed'])('does not reopen a v2-owned run or replay its epoch (%s)', async (state) => {
  const f = await fixture();
  try {
    f.raw.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT, retry_state TEXT)`);
    f.raw.prepare(`INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed', ?)`).run(state);
    expect((await f.put()).status).toBe(409);
    expect((await f.put({ legacy: 'bare' })).status).toBe(409);
    expect((await f.put({ legacy: 'checkpoint' })).status).toBe(409);
    expect(f.flow()).toEqual({ status: 'failed', retry_epoch: 2, completed_at: 30 });
    f.raw.exec(`UPDATE flow_runs SET status = 'running', retry_epoch = 3, completed_at = NULL`);
    expect((await f.put()).status).toBe(409);
    expect((await f.put({ flowId: 'FLOW', legacy: 'bare' })).status).toBe(409);
    expect((await f.put({ legacy: 'checkpoint' })).status).toBe(409);
    expect(f.events()).toEqual([]);
  } finally { await f.close(); }
});
