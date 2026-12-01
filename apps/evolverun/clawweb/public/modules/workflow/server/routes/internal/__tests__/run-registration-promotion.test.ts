// @vitest-environment node
import { afterAll, beforeAll, beforeEach, expect, it } from 'vitest';
import express from 'express';
import Database from 'better-sqlite3';
import type { Server } from 'node:http';
import { SqliteDatabase, runMigrations } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { createInternalRunsRouter } from '../runs.js';

const raw = new Database(':memory:');
const db = new SqliteDatabase(raw);
let server: Server;
let base: string;
const startedAt = 123;
const initialState = { workflowId: 'registration-workflow', nodeStates: {}, runRegistration: 'pending' };
const readyStateJson = JSON.stringify({ ...initialState, runRegistration: 'ready' });

beforeAll(async () => {
  await runMigrations(db, 'sqlite');
  const app = express();
  app.use(express.json());
  app.use('/runs', createInternalRunsRouter(new FlowRunRepository(db)));
  await new Promise<void>(resolve => { server = app.listen(0, '127.0.0.1', resolve); });
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}/runs`;
});

beforeEach(() => { raw.exec('DELETE FROM node_executions; DELETE FROM flow_runs'); });

afterAll(async () => {
  if (server) await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  await db.close();
});

function request(method: 'POST' | 'PUT', path: string, body: unknown) {
  return fetch(`${base}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

function stored(flowId: string) {
  return raw.prepare('SELECT * FROM flow_runs WHERE flow_id = ?').get(flowId);
}

function seedHistory(flowId: string) {
  raw.prepare(`INSERT INTO node_executions
    (flow_id, workflow_id, node_id, status, output_json, started_at, completed_at)
    VALUES (?, ?, 'previous-node', 'succeeded', 'previous node output', 10, 20)`)
    .run(flowId, initialState.workflowId);
  return history(flowId);
}

function history(flowId: string) {
  return raw.prepare('SELECT * FROM node_executions WHERE flow_id = ?').all(flowId);
}

async function registerReady(flowId: string) {
  const stateJson = JSON.stringify(initialState);
  const response = await request('POST', '', {
    flow_id: flowId,
    workflow_id: initialState.workflowId,
    status: 'pending',
    state_json: stateJson,
    started_at: startedAt,
  });
  expect(response.status).toBe(201);
  expect(await response.json()).toMatchObject({ success: true, data: { flow_id: flowId, status: 'pending', state_json: stateJson } });
  expect(stored(flowId)).toMatchObject({ status: 'pending', state_json: stateJson, retry_epoch: 0, completed_at: null });

  const ready = await request('PUT', `/${flowId}/state`, { state_json: readyStateJson });
  expect(ready.status).toBe(200);
  expect(await ready.json()).toEqual({ success: true });
  expect(stored(flowId)).toMatchObject({ status: 'pending', state_json: readyStateJson });
}

async function expectAcceptedStatus(flowId: string, body: { status: string; retry_epoch?: number }) {
  const response = await request('PUT', `/${flowId}/status`, body);
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ success: true, data: true });
}

it.each([0, null])('promotes normal initial registration with stored epoch %s and safely acknowledges it again', async epoch => {
  const flowId = 'normal-startup';
  await registerReady(flowId);
  if (epoch === null) raw.prepare('UPDATE flow_runs SET retry_epoch = NULL WHERE flow_id = ?').run(flowId);
  const nodes = seedHistory(flowId);
  const before = stored(flowId);

  // Ordinary startup sends epoch zero automatically; no retry-resume request is involved.
  for (let acknowledgement = 0; acknowledgement < 2; acknowledgement++) {
    await expectAcceptedStatus(flowId, { status: 'running', retry_epoch: 0 });
    expect(stored(flowId)).toEqual({ ...before, status: 'running', gmt_modified: expect.any(Number) });
    expect(history(flowId)).toEqual(nodes);
  }
});

it.each([0, null])('keeps omitted-epoch pending startup compatible with stored epoch %s', async epoch => {
  const flowId = 'legacy-pending';
  await registerReady(flowId);
  if (epoch === null) raw.prepare('UPDATE flow_runs SET retry_epoch = NULL WHERE flow_id = ?').run(flowId);
  const nodes = seedHistory(flowId);
  const before = stored(flowId);
  await expectAcceptedStatus(flowId, { status: 'running' });
  expect(stored(flowId)).toEqual({ ...before, status: 'running', gmt_modified: expect.any(Number) });
  expect(history(flowId)).toEqual(nodes);
});

it('keeps the old running POST and status response contract without new required fields', async () => {
  const flowId = 'legacy-running-post';
  const response = await request('POST', '', { flow_id: flowId, workflow_id: initialState.workflowId, status: 'running' });
  expect(response.status).toBe(201);
  expect(await response.json()).toMatchObject({ success: true, data: { flow_id: flowId, status: 'running' } });
  expect(stored(flowId)).toMatchObject({ status: 'running', retry_epoch: 0, state_json: null, started_at: expect.any(Number) });
  const nodes = seedHistory(flowId);
  const before = stored(flowId);
  await expectAcceptedStatus(flowId, { status: 'running' });
  expect(stored(flowId)).toEqual({ ...before, gmt_modified: expect.any(Number) });
  expect(history(flowId)).toEqual(nodes);
});

it.each([
  { id: 'stale-epoch', status: 'running', epoch: 2, requested: 0, completed: null },
  { id: 'future-epoch', status: 'pending', epoch: 0, requested: 1, completed: null },
  { id: 'pending-stale-zero', status: 'pending', epoch: 1, requested: 0, completed: null },
  { id: 'pending-omitted-epoch', status: 'pending', epoch: 1, requested: undefined, completed: null },
  { id: 'completed-pending', status: 'pending', epoch: 0, requested: 0, completed: 456 },
  { id: 'completed-at-zero', status: 'pending', epoch: 0, requested: 0, completed: 0 },
  { id: 'null-epoch-completed-at-zero', status: 'pending', epoch: null, requested: 0, completed: 0 },
])('rejects $id without changing the row or node history', async row => {
  await registerReady(row.id);
  raw.prepare('UPDATE flow_runs SET status = ?, retry_epoch = ?, completed_at = ? WHERE flow_id = ?')
    .run(row.status, row.epoch, row.completed, row.id);
  const nodes = seedHistory(row.id);
  const before = stored(row.id);
  const response = await request('PUT', `/${row.id}/status`, { status: 'running', retry_epoch: row.requested });
  expect(response.status).toBe(409);
  expect(await response.json()).toMatchObject({ success: false, error: 'Conflict' });
  expect(stored(row.id)).toEqual(before);
  expect(history(row.id)).toEqual(nodes);
});

it('keeps matching positive epochs accepted for active runs', async () => {
  const flowId = 'active-retry';
  await registerReady(flowId);
  raw.prepare("UPDATE flow_runs SET status = 'running', retry_epoch = 2 WHERE flow_id = ?").run(flowId);
  const nodes = seedHistory(flowId);
  const before = stored(flowId);
  await expectAcceptedStatus(flowId, { status: 'waiting', retry_epoch: 2 });
  expect(stored(flowId)).toEqual({ ...before, status: 'waiting', gmt_modified: expect.any(Number) });
  await expectAcceptedStatus(flowId, { status: 'running', retry_epoch: 2 });
  expect(stored(flowId)).toEqual({ ...before, gmt_modified: expect.any(Number) });
  expect(history(flowId)).toEqual(nodes);
});

// Terminal protection is not ordinary startup compatibility or a legacy retry path.
it.each(['failed', 'succeeded', 'cancelled', 'canceled', 'completed'])('does not reopen terminal %s through an explicit or omitted-epoch status write', async status => {
  for (const epoch of [0, null, 2]) {
    for (const completedAt of [null, 456]) {
      const flowId = `terminal-${status}-${epoch}-${completedAt}`;
      await registerReady(flowId);
      raw.prepare('UPDATE flow_runs SET status = ?, retry_epoch = ?, completed_at = ?, result_json = ? WHERE flow_id = ?')
        .run(status, epoch, completedAt, 'terminal result', flowId);
      const nodes = seedHistory(flowId);
      const before = stored(flowId);
      for (const body of [{ status: 'running', retry_epoch: epoch ?? 0 }, { status: 'running' }]) {
        const response = await request('PUT', `/${flowId}/status`, body);
        expect(response.status).toBe(409);
        expect(await response.json()).toMatchObject({ success: false, error: 'Conflict' });
        expect(stored(flowId)).toEqual(before);
        expect(history(flowId)).toEqual(nodes);
      }
    }
  }
});
