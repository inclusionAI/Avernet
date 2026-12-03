import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository, type FlowRunRow } from '../../../repositories/flow-run-repository.js';
import { insertRunRecoveryLaunchEvidence, readRunRecoveryLaunchEvidence } from '../../../repositories/run-recovery-launch-evidence.js';
import { createInternalRunsRouter } from '../runs.js';

const BODY = { flow_id: 'sample-flow', workflow_id: 'sample-workflow', status: 'running', triggered_by: 'workflow',
  origin_bot_id: 'test-bot:operator', origin_session_id: 'test-session', origin_session_key: 'test-session',
  recovery_launch_proof: 'private-proof-sentinel' };
const cleanup: Array<() => Promise<void>> = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const close of cleanup.splice(0).reverse()) await close();
});

async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:'));
  cleanup.push(() => db.close());
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite'); } finally { log.mockRestore(); warn.mockRestore(); }
  const repository = new FlowRunRepository(db);
  const observe = vi.fn<(body: Record<string, unknown>, row: FlowRunRow) => Promise<void>>(async () => {});
  const app = express(); app.use(express.json());
  app.use('/runs', createInternalRunsRouter(repository, null, undefined, { onRecoveryLaunch: observe }));
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  cleanup.push(async () => { server.close(); await once(server, 'close'); });
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/runs`;
  const post = (body: Record<string, unknown> = BODY, signal?: AbortSignal) => fetch(url, { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal });
  return { db, repository, observe, post };
}

it.each([
  ['running', 'workflow'], ['running', 'facade:review'],
  ['pending', 'workflow'], ['pending', 'facade:review'],
])('notifies the observer with the exact stored %s root after direct %s registration', async (status, triggered_by) => {
  const { repository, observe, post } = await fixture();
  const body = { ...BODY, status, triggered_by, ...(status === 'pending' ? {
    state_json: JSON.stringify({ workflowId: BODY.workflow_id, recoveryEpoch: 0, runRegistration: 'pending' }),
  } : {}) };
  let persisted: FlowRunRow | null;
  observe.mockImplementationOnce(async (_, row) => {
    persisted = await repository.findFullByFlowId(row.flow_id);
    Object.assign(row, { recovery_launch_proof: BODY.recovery_launch_proof });
  });
  const response = await post(body);
  expect(response.status).toBe(201);
  await vi.waitFor(() => expect(persisted).toMatchObject({ flow_id: BODY.flow_id, status }));
  expect(observe).toHaveBeenCalledExactlyOnceWith(body, expect.objectContaining({ id: expect.any(Number),
    flow_id: BODY.flow_id, workflow_id: BODY.workflow_id, parent_flow_id: null, root_flow_id: null, status, triggered_by,
    retry_epoch: 0, completed_at: null, result_json: null }));
  expect(await response.json()).toEqual({ success: true, data: persisted });
  if (status === 'pending') {
    expect((await repository.findFullByFlowIdStrict(BODY.flow_id))?.launch_origin_json).toBeNull();
    expect((await post(body)).status).toBe(500);
    expect(observe).toHaveBeenCalledTimes(1);
  }
});

it('returns the committed run while the journal observer is stalled', async () => {
  const { db, repository, observe, post } = await fixture();
  const digest = 'a'.repeat(64);
  let releaseObserver!: () => void;
  const stalled = new Promise<void>(resolve => { releaseObserver = resolve; });
  observe.mockImplementationOnce(async (_, row) => {
    await stalled;
    await db.transaction(tx => insertRunRecoveryLaunchEvidence(tx, row, digest));
  });

  let saved: FlowRunRow | null;
  try {
    const response = await post(BODY, AbortSignal.timeout(2_000));
    expect(response.status).toBe(201);
    saved = await repository.findFullByFlowId(BODY.flow_id);
    if (!saved) throw new Error('Expected the registered run to be committed');
    expect(await response.json()).toEqual({ success: true, data: saved });
    await vi.waitFor(() => expect(observe).toHaveBeenCalledTimes(1));
    expect(await readRunRecoveryLaunchEvidence(db, saved)).toBeNull();
  } finally {
    releaseObserver();
    await observe.mock.results[0]?.value;
  }
  expect(await readRunRecoveryLaunchEvidence(db, saved)).toBe(digest);
});

it('isolates observer rejection and logs only a fixed diagnostic', async () => {
  const { observe, repository, post } = await fixture();
  observe.mockRejectedValueOnce(new Error(BODY.recovery_launch_proof));
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const response = await post();
  expect(response.status).toBe(201);
  expect(await response.text()).not.toContain(BODY.recovery_launch_proof);
  await vi.waitFor(() => expect(warn).toHaveBeenCalledExactlyOnceWith('[internal-runs] recovery launch observer failed'));
  expect(await repository.findFullByFlowId(BODY.flow_id)).not.toBeNull();
});

it('skips children, non-launch statuses and triggers, and unsuccessful direct inserts', async () => {
  const { observe, post } = await fixture();
  const ineligible = [{ status: 'failed' }, { status: 'queued' }, { triggered_by: 'schedule' }, { triggered_by: 'facade:' },
    { parent_flow_id: 'parent' }, { root_flow_id: 'root' }];
  for (const [i, fields] of ineligible.entries()) {
    expect((await post({ ...BODY, ...fields, flow_id: `other-${i}` })).status).toBe(201);
  }
  expect((await post({ ...BODY, flow_id: 'other-0' })).status).toBe(500);
  expect(observe).not.toHaveBeenCalled();
});

it('keeps unsigned pending launches working without an observer or legacy evidence', async () => {
  const { repository, observe, post } = await fixture();
  const { recovery_launch_proof: _proof, ...body } = BODY;
  expect((await post({ ...body, status: 'pending' })).status).toBe(201);
  expect(await repository.findFullByFlowIdStrict(BODY.flow_id)).toMatchObject({ status: 'pending', launch_origin_json: null });
  expect(observe).not.toHaveBeenCalled();
});

it.each([
  { retry_epoch: 1 }, { retry_epoch: '0' },
  { state_json: '{"retryEpoch":1}' }, { state_json: '{"recoveryEpoch":1}' },
  { completed_at: 1 }, { result_json: '{}' }, { total_duration_ms: 0 }, { total_token_usage: 0 },
  { succeeded_count: 1 }, { failed_count: 1 },
])('does not observe a pending body carrying retry or completion data: %j', async extra => {
  const { observe, post } = await fixture();
  expect((await post({ ...BODY, status: 'pending', ...extra })).status).toBe(201);
  expect(observe).not.toHaveBeenCalled();
});

it.each([
  ['retried', 'retry_epoch = 1'], ['completed', 'completed_at = 1'], ['result already written', "result_json = '{}'"],
  ['already advanced', "status = 'running'"],
])('does not observe a pending insert whose readback was %s', async (_, set) => {
  const { db, observe, post } = await fixture();
  await db.exec(`CREATE TRIGGER simulate_racing_write AFTER INSERT ON flow_runs BEGIN
    UPDATE flow_runs SET ${set} WHERE id = NEW.id; END`);
  expect((await post({ ...BODY, status: 'pending' })).status).toBe(201);
  expect(observe).not.toHaveBeenCalled();
});

it('does not observe a matching existing row when the insert affected no rows', async () => {
  const { db, observe, post } = await fixture();
  expect((await post()).status).toBe(201);
  await vi.waitFor(() => expect(observe).toHaveBeenCalledTimes(1));
  observe.mockClear();
  await db.exec("CREATE TRIGGER ignore_insert BEFORE INSERT ON flow_runs BEGIN SELECT RAISE(IGNORE); END");
  expect((await post()).status).toBe(500);
  expect(observe).not.toHaveBeenCalled();
});

it.each(['created', 'existing'] as const)('skips request-associated registrations (%s)', async association => {
  const { observe, repository, post } = await fixture();
  await repository.insert({ flowId: BODY.flow_id, workflowId: BODY.workflow_id, status: 'running',
    startedAt: 1, triggeredBy: 'workflow' });
  vi.spyOn(repository, 'insertForRequest').mockResolvedValueOnce(association);
  expect((await post()).status).toBe(association === 'created' ? 201 : 200);
  expect(observe).not.toHaveBeenCalled();
});

it.each([null, { flow_id: 'SAMPLE-FLOW' }, { workflow_id: 'wrong-workflow' }, { status: 'failed' }])(
  'never observes a missing or nonmatching readback: %j', async mismatch => {
    const { observe, repository, post } = await fixture();
    vi.spyOn(repository, 'findFullByFlowId').mockImplementationOnce(async flowId => mismatch &&
      { ...await repository.findFullByFlowId(flowId), ...mismatch });
    expect((await post()).status).toBe(201);
    expect(observe).not.toHaveBeenCalled();
  },
);
