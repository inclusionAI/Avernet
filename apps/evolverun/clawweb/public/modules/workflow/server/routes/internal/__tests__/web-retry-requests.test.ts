import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRetryRequestRepository } from '../../../repositories/flow-retry-request-repository.js';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { createInternalRetryRequestsRouter } from '../retry-requests.js';
import { createInternalRunsRouter } from '../runs.js';

const REQUEST = 'web-retry-11111111-1111-4111-8111-111111111111';
const OTHER_REQUEST = 'web-retry-22222222-2222-4222-8222-222222222222';
const ENGINE = 'engine-store-id';
const INPUT = { requestId: REQUEST, flowId: 'run', workflowId: 'workflow', nodeId: 'node',
  originBotId: 'bot:owner', actorId: 'verified-actor', expectedEpoch: 2, environment: 'pre' as const };
const NEXT = { workflowId: INPUT.workflowId, originBotId: INPUT.originBotId, retryEpoch: 3,
  recoveryRetryRequestId: REQUEST, webRetryTargetNodeId: INPUT.nodeId };
const RESULT_SAVE_MARKER = JSON.stringify({ reason: 'result_save_failed', resultSaveUnconfirmed: true, retryEpoch: 2, failureId: 'a'.repeat(64) });

async function fixture() {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT COLLATE NOCASE,
    origin_bot_id TEXT COLLATE NOCASE, status TEXT, retry_epoch INTEGER, completed_at INTEGER, started_at INTEGER,
    state_json TEXT, params_json TEXT, result_json TEXT, gmt_modified INTEGER, parent_flow_id TEXT, root_flow_id TEXT);
    INSERT INTO flow_runs VALUES ('run', 'workflow', 'bot:owner', 'failed', 2, 30, 10,
      '{"workflowId":"workflow","retryEpoch":2}', '{"input":{"keep":1}}', NULL, 50, NULL, NULL);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE,
      node_id TEXT COLLATE NOCASE, status TEXT, started_at INTEGER);
    INSERT INTO node_executions VALUES (1, 'run', 'workflow', 'node', 'failed', 20);
    INSERT INTO node_executions VALUES (2, 'run', 'workflow', 'other-node', 'failed', 21);
    CREATE TABLE flow_events (event_id TEXT UNIQUE, flow_id TEXT, workflow_id TEXT, node_id TEXT, event_type TEXT,
      time INTEGER, data_json TEXT, gmt_create INTEGER, gmt_modified INTEGER);
    CREATE TABLE flow_retry_requests (id INTEGER PRIMARY KEY, request_id TEXT COLLATE NOCASE,
      flow_id TEXT COLLATE NOCASE, node_id TEXT, requester TEXT, reason TEXT, result_message TEXT, options_json TEXT,
      status TEXT, claim_engine TEXT COLLATE NOCASE, claimed_at INTEGER, attempts INTEGER DEFAULT 0,
      gmt_create INTEGER DEFAULT (unixepoch()), gmt_modified INTEGER DEFAULT (unixepoch()));
    CREATE UNIQUE INDEX uk_flow_retry_requests_request_id ON flow_retry_requests (request_id);`);
  const legacy = new FlowRetryRequestRepository(db);
  const app = express();
  app.use(express.json());
  // Tests inject verified server-side identities. The OCB assembly tests exercise real proof verification.
  app.use((req, res, next) => {
    const fixtureKey = req.get('x-fixture-worker');
    if (fixtureKey === ENGINE || fixtureKey === 'other-engine') {
      res.locals.runIdRetryWorker = { claimEngine: fixtureKey, originBotId: INPUT.originBotId, environment: 'pre' };
    } else if (fixtureKey === 'wrong-owner' || fixtureKey === 'wrong-environment') {
      res.locals.runIdRetryWorker = { claimEngine: ENGINE, originBotId: fixtureKey === 'wrong-owner' ? 'other:owner' : INPUT.originBotId,
        environment: fixtureKey === 'wrong-environment' ? 'prod' : 'pre' };
    }
    next();
  });
  app.use('/retry-requests', createInternalRetryRequestsRouter(legacy));
  app.use('/runs', createInternalRunsRouter(new FlowRunRepository(db)));
  const server = await new Promise<ReturnType<typeof app.listen>>(resolve => {
    const listening = app.listen(0, '127.0.0.1', () => resolve(listening));
  });
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const http = async (method: string, path: string, body?: unknown, fixtureKey = ENGINE) => {
    const response = await fetch(`${url}${path}`, { method, headers: { 'content-type': 'application/json', 'x-fixture-worker': fixtureKey }, body: JSON.stringify(body) });
    return { status: response.status, body: await response.json() };
  };
  const claim = (flowIds = ['run'], claimEngine = ENGINE) => http('POST', '/retry-requests/web-v1/claim', { flow_ids: flowIds, claim_engine: claimEngine }, claimEngine);
  const admit = (body: Record<string, unknown> = {}, requestId = REQUEST) => http('PUT', `/retry-requests/web-v1/${requestId}/admit`,
    { request_id: requestId, flow_id: 'run', retry_epoch: 3, claim_engine: ENGINE, state_json: JSON.stringify(NEXT), ...body });
  const complete = (ok: boolean, claimEngine = ENGINE) => http('POST', `/retry-requests/web-v1/${REQUEST}/complete`, { request_id: REQUEST, claim_engine: claimEngine, ok }, claimEngine);
  return { raw, legacy, mailbox: legacy.webMailbox, http, claim, admit, complete,
    pending: () => legacy.webMailbox.enqueue(INPUT),
    async claimed() {
      expect(await legacy.webMailbox.enqueue(INPUT)).toBe('queued');
      expect((await claim()).body.data.claimed).toHaveLength(1);
    },
    requests: () => raw.prepare('SELECT * FROM flow_retry_requests ORDER BY id').all(),
    run: () => raw.prepare('SELECT * FROM flow_runs').get(),
    events: () => raw.prepare('SELECT event_id, node_id FROM flow_events ORDER BY event_id').all(),
    close: async () => {
      await new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()); });
      await db.close();
    },
  };
}

describe('run-ID Web retry mailbox and engine routes', () => {
  let f: Awaited<ReturnType<typeof fixture>>;
  beforeEach(async () => { f = await fixture(); });
  afterEach(async () => { await f.close(); });

  it('reports a matching actor’s durable request status, distinguishing expiry from admission', async () => {
    const read = () => f.mailbox.readStatus(INPUT);
    expect(await read()).toBeUndefined();
    expect(await f.pending()).toBe('queued');
    expect(await f.mailbox.enqueue({ ...INPUT, environment: 'prod' })).toBe('conflict');
    expect(await f.mailbox.readStatus({ ...INPUT, actorId: 'other-actor' })).toBeUndefined();
    expect(await f.mailbox.readStatus({ ...INPUT, workflowId: 'other-workflow' })).toBeUndefined();
    expect(await f.mailbox.readStatus({ ...INPUT, environment: 'prod' })).toBeUndefined();
    expect(await read()).toBe('queued');
    expect((await f.claim()).body.data.claimed).toHaveLength(1);
    expect((await f.admit()).status).toBe(200);
    f.raw.exec('UPDATE flow_retry_requests SET gmt_create = unixepoch() - 601');
    expect(await read()).toBe('admitted');
  });

  it.each(['reject', 'expire'] as const)('reports definitive non-admission after %s without changing the Run', async kind => {
    await f.claimed();
    if (kind === 'expire') f.raw.exec('UPDATE flow_retry_requests SET gmt_create = unixepoch() - 601');
    else expect((await f.complete(false)).status).toBe(200);
    expect(await f.mailbox.readStatus(INPUT)).toBe(kind === 'expire' ? 'expired' : 'not_admitted');
    expect(f.run()).toMatchObject({ status: 'failed', retry_epoch: 2 });
    expect(f.events()).toEqual([]);
    expect((await f.admit()).status).toBe(409);
  });

  it('advertises Web retry only on the versioned capabilities route', async () => {
    expect(await f.http('GET', '/retry-requests/web-v1/capabilities')).toEqual({ status: 200,
      body: { success: true, data: { webRunIdRetryVersion: 1 } } });
    expect(await f.http('GET', '/retry-requests/capabilities')).toEqual({ status: 200,
      body: { success: true, data: { executionOptionsVersion: 1 } } });
  });

  it('does not trust a generic internal caller, wrong Bot, environment or self-declared installation', async () => {
    expect(await f.pending()).toBe('queued');
    const claimPath = '/retry-requests/web-v1/claim';
    const claim = { flow_ids: ['run'], claim_engine: ENGINE };
    expect((await f.http('GET', '/retry-requests/web-v1/capabilities', undefined, 'no-proof')).status).toBe(403);
    expect((await f.http('POST', claimPath, claim, 'no-proof')).status).toBe(403);
    expect((await f.http('POST', claimPath, claim, 'other-engine')).status).toBe(403);
    for (const worker of ['wrong-owner', 'wrong-environment']) {
      expect((await f.http('POST', claimPath, claim, worker)).body.data.claimed).toEqual([]);
    }
    expect((await f.claim()).body.data.claimed).toHaveLength(1);
    for (const worker of ['wrong-owner', 'wrong-environment']) {
      const result = await f.http('PUT', `/retry-requests/web-v1/${REQUEST}/admit`, {
        request_id: REQUEST, flow_id: 'run', retry_epoch: 3, state_json: JSON.stringify(NEXT), claim_engine: ENGINE,
      }, worker);
      expect(result.status).toBe(409);
      expect(result.body).not.toHaveProperty('code'); // no definitive denial for another claim
      expect((await f.http('POST', `/retry-requests/web-v1/${REQUEST}/complete`, {
        request_id: REQUEST, claim_engine: ENGINE, ok: false,
      }, worker)).status).toBe(409);
    }
    expect(f.run()).toMatchObject({ status: 'failed', retry_epoch: 2 });
    expect(f.events()).toEqual([]);
    expect((await f.admit()).status).toBe(200);
  });

  it('durably enqueues exact intent once and rejects retries with different identity', async () => {
    const originalRun = f.run();
    expect(await Promise.all([f.pending(), f.pending()])).toEqual(['queued', 'queued']);
    for (const changed of [{ requestId: OTHER_REQUEST }, { nodeId: 'other-node' }, { expectedEpoch: 1 },
      { actorId: 'different-actor' }, { flowId: 'RUN' }, { workflowId: 'Workflow' }, { originBotId: 'Bot:owner' }]) {
      expect(await f.mailbox.enqueue({ ...INPUT, ...changed })).toBe('conflict');
    }
    expect(f.requests()).toEqual([expect.objectContaining({ request_id: REQUEST, status: 'web_pending', flow_id: 'run', node_id: 'node',
      requester: 'verified-actor', options_json: JSON.stringify({ expectedEpoch: 2, workflowId: 'workflow', originBotId: 'bot:owner', environment: 'pre' }) })]);
    expect(f.run()).toEqual(originalRun);
    expect(f.events()).toEqual([]);
  });

  it.each([
    ['child', "UPDATE flow_runs SET parent_flow_id = 'other'"],
    ['root-only child lineage', "UPDATE flow_runs SET root_flow_id = 'other'"],
    ['uncancelled but not terminal', 'UPDATE flow_runs SET completed_at = NULL'],
    ['different epoch', 'UPDATE flow_runs SET retry_epoch = 3'],
    ['different origin', "UPDATE flow_runs SET origin_bot_id = 'other:owner'"],
    ['later success with tied timestamp', "INSERT INTO node_executions VALUES (3, 'run', 'workflow', 'node', 'succeeded', 20)"],
    ['latest execution in another workflow', "INSERT INTO node_executions VALUES (3, 'run', 'other', 'node', 'failed', 20)"],
    ['legacy ownership', "INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('other', 'run', 'pending')"],
    ['legacy ownership by a case alias', "INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('other', 'RUN', 'pending')"],
    ['audited ownership', "INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('other', 'run', 'v2_managed')"],
  ])('refuses enqueue for %s', async (_name, update) => {
    f.raw.exec(update);
    expect(await f.pending()).toBe('conflict');
    expect(f.requests()).not.toContainEqual(expect.objectContaining({ request_id: REQUEST }));
  });

  it('supports the legacy schema lacking only root_flow_id and bounds the next SQL INT epoch', async () => {
    f.raw.exec('ALTER TABLE flow_runs DROP COLUMN root_flow_id; UPDATE flow_runs SET retry_epoch = 2147483647');
    expect(await f.mailbox.enqueue({ ...INPUT, expectedEpoch: 2_147_483_647 })).toBe('conflict');
    f.raw.exec('UPDATE flow_runs SET retry_epoch = 2');
    await f.claimed();
    expect((await f.admit({ retry_epoch: 2_147_483_648 })).status).toBe(400);
    expect((await f.admit()).status).toBe(200);
  });

  it('blocks unconfirmed result saves and propagates extraordinary enqueue failures', async () => {
    f.raw.prepare('UPDATE flow_runs SET result_json = ?').run(RESULT_SAVE_MARKER);
    expect(await f.pending()).toBe('conflict');
    f.raw.exec(`UPDATE flow_runs SET result_json = NULL;
      CREATE TRIGGER reject_enqueue BEFORE INSERT ON flow_retry_requests BEGIN SELECT RAISE(ABORT, 'failed write'); END;`);
    await expect(f.pending()).rejects.toThrow('failed write');
    expect(f.requests()).toEqual([]);
  });

  it('claims only the exact listed runs, once, without revealing requester or options', async () => {
    expect(await f.pending()).toBe('queued');
    expect(await f.claim(['RUN'])).toEqual({ status: 200, body: { success: true, data: { claimed: [] } } });
    const results = await Promise.all([f.claim(), f.claim(['run'], 'other-engine')]);
    expect(results.map(r => r.status)).toEqual([200, 200]);
    expect(results.flatMap(r => r.body.data.claimed)).toEqual([{ request_id: REQUEST, flow_id: 'run', node_id: 'node',
      expected_epoch: 2, workflow_id: 'workflow', origin_bot_id: 'bot:owner' }]);
    f.raw.exec('UPDATE flow_retry_requests SET claimed_at = 1');
    expect((await f.claim()).body.data.claimed).toEqual([]);
  });

  it.each([
    { flow_ids: [] }, { flow_ids: ['run', 'run'] }, { flow_ids: [' run'] }, { flow_ids: ['run', 7] },
    { flow_ids: Array.from({ length: 101 }, (_, i) => `run-${i}`) }, { claim_engine: '' }, { limit: 1 },
  ])('rejects a malformed claim body without changing mailbox rows: %j', async (overrides) => {
    expect(await f.pending()).toBe('queued');
    const before = f.requests();
    expect((await f.http('POST', '/retry-requests/web-v1/claim', { flow_ids: ['run'], claim_engine: ENGINE, ...overrides })).status).toBe(400);
    expect(f.requests()).toEqual(before);
  });

  it('does not settle early and atomically journals the exact owned target once', async () => {
    expect(await f.pending()).toBe('queued');
    expect((await f.admit()).status).toBe(409);
    expect((await f.claim()).body.data.claimed).toHaveLength(1);
    expect((await f.complete(true)).status).toBe(409);
    expect((await f.admit({ claim_engine: ENGINE.toUpperCase() })).status).toBe(403);
    expect((await f.admit({ claim_engine: undefined })).status).toBe(400);
    expect((await f.admit({ request_id: OTHER_REQUEST })).status).toBe(400);
    expect((await f.admit({ request_id: undefined })).status).toBe(400);
    expect((await f.http('POST', `/retry-requests/web-v1/${REQUEST}/complete`, { request_id: OTHER_REQUEST, claim_engine: ENGINE, ok: false })).status).toBe(400);
    expect((await f.admit({}, OTHER_REQUEST)).status).toBe(409);
    expect((await f.admit({ flow_id: 'RUN' })).status).toBe(404);
    for (const state of [{ ...NEXT, webRetryTargetNodeId: 'Node' }, { ...NEXT, originBotId: undefined },
      { ...NEXT, originBotId: 'Bot:owner' }, { ...NEXT, recoveryRetryRequestId: OTHER_REQUEST },
      { ...NEXT, webRetryTargetNodeId: undefined, recoveryRetryTargetNodeId: 'node' }]) {
      expect((await f.admit({ state_json: JSON.stringify(state) })).status).toBe(409);
    }
    expect((await f.admit({ retry_epoch: 4, state_json: JSON.stringify({ ...NEXT, retryEpoch: 4 }) })).status).toBe(409);
    expect((await f.admit({ state_json: JSON.stringify({ ...NEXT, recoveryEpoch: 2 }) })).status).toBe(400);
    expect(f.events()).toEqual([]);
    expect(await f.admit()).toEqual({ status: 200, body: { success: true } });
    expect(f.run()).toMatchObject({ status: 'running', retry_epoch: 3, started_at: 10, completed_at: null,
      state_json: JSON.stringify(NEXT), params_json: '{"input":{"keep":1}}' });
    expect(f.events()).toEqual([{ event_id: `cortex-retry-admitted:3:${REQUEST}`, node_id: 'node' }]);
    expect((await f.complete(false)).status).toBe(409);
    expect((await f.complete(true, 'other-engine')).status).toBe(409);
    expect((await f.http('POST', `/retry-requests/web-v1/${REQUEST}/complete`, { request_id: REQUEST, claim_engine: ENGINE, ok: true, message: 'not permitted' })).status).toBe(400);
    expect(await f.complete(true)).toEqual({ status: 200, body: { success: true } });
    expect(f.requests()).toEqual([expect.objectContaining({ status: 'web_completed', result_message: null })]);
    expect((await f.complete(true)).status).toBe(200);
  });

  it('allows read-only receipt replay past the deadline, without rewriting a progressed checkpoint', async () => {
    await f.claimed();
    expect((await f.admit()).status).toBe(200);
    f.raw.exec(`UPDATE flow_retry_requests SET gmt_create = unixepoch() - 601;
      UPDATE flow_runs SET state_json = '{"checkpoint":"progressed"}'`);
    const saved = f.run();
    const mailbox = f.requests();
    expect((await f.admit()).status).toBe(200);
    expect(f.run()).toEqual(saved);
    expect(f.requests()).toEqual(mailbox);
    expect(f.events()).toHaveLength(1);
    expect((await f.complete(true)).status).toBe(200);
    f.raw.exec("UPDATE flow_runs SET status = 'failed', completed_at = 80");
    expect(await f.admit()).toEqual({ status: 409, body: { success: false, message: 'Web retry is no longer admissible' } });
  });

  it('expires pending and claimed rows without extending TTL or deduping a new intent', async () => {
    expect(await f.pending()).toBe('queued');
    f.raw.exec('UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600');
    expect((await f.claim()).body.data.claimed).toEqual([]);
    const oldRows = f.requests();
    expect(await f.pending()).toBe('queued');
    expect(f.requests()).toEqual(oldRows);
    f.raw.exec('UPDATE flow_retry_requests SET gmt_create = unixepoch()');
    expect((await f.claim()).body.data.claimed).toHaveLength(1);
    f.raw.exec('UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600');
    expect((await f.admit()).status).toBe(409);
    expect(await f.mailbox.enqueue({ ...INPUT, nodeId: 'other-node', requestId: OTHER_REQUEST })).toBe('queued');
    expect((await f.claim()).body.data.claimed).toEqual([expect.objectContaining({ request_id: OTHER_REQUEST, node_id: 'other-node' })]);
    expect(f.events()).toEqual([]);
  });

  it.each([
    ['cancelled', "UPDATE flow_runs SET status = 'cancelled'"],
    ['epoch drift', 'UPDATE flow_runs SET retry_epoch = 3'],
    ['scope drift', "UPDATE flow_runs SET origin_bot_id = 'other:owner'"],
    ['root lineage drift', "UPDATE flow_runs SET root_flow_id = 'other'"],
    ['node drift', "INSERT INTO node_executions VALUES (3, 'run', 'workflow', 'node', 'succeeded', 21)"],
    ['new audited owner', "INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('other', 'run', 'v2_managed')"],
    ['result-save fence', `UPDATE flow_runs SET result_json = '${RESULT_SAVE_MARKER}'`],
  ])('rechecks the original failed run under lock after claim: %s', async (_name, update) => {
    await f.claimed();
    f.raw.exec(update);
    const before = f.run();
    expect(await f.admit()).toEqual({ status: 409, body: { success: false, code: 'web_retry_conflict', message: 'Web retry was not admitted' } });
    expect(f.run()).toEqual(before);
    expect(f.events()).toEqual([]);
  });

  const ordinary = { retry_epoch: 3, state_json: JSON.stringify({ workflowId: 'workflow', retryEpoch: 3 }) };
  const batch = { ...ordinary, flow_id: 'run', recovery: { requestId: 'batch-request', nodeId: 'node' } };
  const resumeCompetitors = [
    ['/runs/run/retry-resume', ordinary],
    ['/runs/run/retry-resume', { retry_epoch: 3 }],
    ['/runs/run/recovery-retry-resume', batch],
  ] as const;

  it.each(['pending', 'claimed'])('fences new manual, epoch-only, and batch admission behind a fresh Web %s request', async status => {
    if (status === 'claimed') await f.claimed();
    else expect(await f.pending()).toBe('queued');
    const before = f.run();
    for (const [path, body] of resumeCompetitors) expect((await f.http('PUT', path, body)).status).toBe(409);
    expect(f.run()).toEqual(before);
    expect(f.events()).toEqual([]);
    if (status === 'pending') expect((await f.claim()).body.data.claimed).toHaveLength(1);
    expect((await f.admit()).status).toBe(200);
    expect(f.events()).toEqual([{ event_id: `cortex-retry-admitted:3:${REQUEST}`, node_id: 'node' }]);
  });

  it.each(resumeCompetitors)('does not block admitted %s replay or allow Web to borrow it', async (path, body) => {
    expect((await f.http('PUT', path, body)).status).toBe(200);
    expect(await f.pending()).toBe('conflict');
    // Simulate a mixed-version writer leaving a new mailbox row after admission.
    f.raw.prepare("INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES (?, 'run', 'web_pending')").run(REQUEST);
    const snapshot = { run: f.run(), events: f.events(), requests: f.requests() };
    expect((await f.http('PUT', path, body)).status).toBe(200);
    expect({ run: f.run(), events: f.events(), requests: f.requests() }).toEqual(snapshot);
  });

  it('stops blocking legacy writes at Web TTL and isolates pre-existing legacy claims', async () => {
    expect(await f.pending()).toBe('queued');
    f.raw.exec("INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('legacy-pending', 'run', 'pending')");
    const now = Math.floor(Date.now() / 1000);
    expect(await f.legacy.claimPending(10, 600, 'legacy-engine', now)).toEqual([]);
    f.raw.exec("UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600 WHERE status = 'web_pending'");
    expect(await f.legacy.claimPending(10, 600, 'legacy-engine', now)).toEqual([expect.objectContaining({ request_id: 'legacy-pending' })]);
    expect((await f.http('PUT', '/runs/run/retry-resume', ordinary)).status).toBe(200);
  });

  it('does not let a delayed legacy release reclaim the Run after Web enqueue', async () => {
    await f.legacy.create({ flowId: 'run', requestId: 'legacy-request' });
    expect(await f.legacy.claimPending(1, 600, 'legacy-engine', Math.floor(Date.now() / 1000))).toHaveLength(1);
    expect(await f.legacy.complete('legacy-request', false, 'completed before Web retry')).toBe(true);
    await f.claimed();
    expect(await f.legacy.release('legacy-request')).toBe(false);
    expect((await f.admit()).status).toBe(200);
    expect(f.requests()).toContainEqual(expect.objectContaining({ request_id: 'legacy-request', status: 'failed' }));
  });

  it('never borrows a running epoch without the exact receipt', async () => {
    await f.claimed();
    f.raw.exec(`UPDATE flow_runs SET status = 'running', retry_epoch = 3, completed_at = NULL;
      INSERT INTO flow_events (event_id, flow_id, workflow_id, node_id, event_type)
        VALUES ('cortex-retry-admitted:3:${REQUEST}', 'run', 'workflow', 'other-node', 'node_recovery_retry_admitted');`);
    const before = f.run();
    expect((await f.admit()).status).toBe(409);
    expect((await f.complete(true)).status).toBe(409);
    expect(f.run()).toEqual(before);
    expect(f.events()).toHaveLength(1);
  });

  it('retires a definitively unadmitted claim, which can never admit or be reclaimed', async () => {
    await f.claimed();
    expect((await f.complete(false)).status).toBe(200);
    expect((await f.complete(false)).status).toBe(200);
    expect((await f.admit()).status).toBe(409);
    expect((await f.claim()).body.data.claimed).toEqual([]);
    expect(f.requests()).toEqual([expect.objectContaining({ status: 'web_failed', result_message: null })]);
  });

  it('rolls back the checkpoint if journaling fails and does not echo database errors', async () => {
    await f.claimed();
    const before = f.run();
    f.raw.exec(`CREATE TRIGGER reject_receipt BEFORE INSERT ON flow_events BEGIN SELECT RAISE(ABORT, 'failed write'); END;`);
    expect(await f.admit()).toEqual({ status: 500, body: { success: false, message: 'Failed to persist Web retry operation' } });
    expect(f.run()).toEqual(before);
    expect(f.events()).toEqual([]);
  });

  it('fences the reserved prefix from legacy POST, claim, settle, and both checkpoint endpoints', async () => {
    const legacyResume = (state: Record<string, unknown>) => f.http('PUT', '/runs/run/retry-resume', { retry_epoch: 3, state_json: JSON.stringify(state) });
    expect((await legacyResume(NEXT)).status).toBe(409); // Row not found must never bypass the Web fence.
    expect((await legacyResume({ ...NEXT, recoveryRetryRequestId: 'WEB-RETRY-not-a-uuid' })).status).toBe(409);
    expect((await f.http('PUT', '/runs/run/recovery-retry-resume', { flow_id: 'run', retry_epoch: 3,
      state_json: JSON.stringify({ workflowId: INPUT.workflowId, retryEpoch: 3 }),
      recovery: { requestId: REQUEST, nodeId: 'node' } })).status).toBe(409);
    expect((await f.http('POST', '/retry-requests', { flow_id: 'run', request_id: REQUEST })).status).toBe(400);
    await f.claimed();
    expect(await f.legacy.claimPending(100, 1, 'old-engine', Number.MAX_SAFE_INTEGER)).toEqual([]);
    await expect(f.legacy.create({ flowId: 'RUN', requestId: 'legacy-id' })).rejects.toThrow('A Web retry');
    expect((await f.http('POST', `/retry-requests/${REQUEST}/complete`, { ok: true })).status).toBe(404);
    expect((await f.http('POST', `/retry-requests/${REQUEST}/release`, {})).status).toBe(404);
    expect(f.requests()).toEqual([expect.objectContaining({ status: 'web_claimed' })]);
    expect((await f.admit()).status).toBe(200);
    expect((await f.http('PUT', '/runs/run/retry-resume', { retry_epoch: 3 })).status).toBe(409);
  });

  it('uses both the ID prefix and status as independent legacy settlement fences', async () => {
    f.raw.prepare("INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES (?, 'run', 'pending')").run(REQUEST);
    f.raw.exec("INSERT INTO flow_retry_requests (request_id, flow_id, status) VALUES ('unreserved', 'run', 'web_pending')");
    const before = f.requests();
    expect(await f.legacy.claimPending(100, 1, 'old-engine', Number.MAX_SAFE_INTEGER)).toEqual([]);
    for (const id of [REQUEST, 'unreserved']) {
      expect(await f.legacy.complete(id, true, '')).toBe(false);
      expect(await f.legacy.release(id)).toBe(false);
    }
    expect(f.requests()).toEqual(before);
  });
});
