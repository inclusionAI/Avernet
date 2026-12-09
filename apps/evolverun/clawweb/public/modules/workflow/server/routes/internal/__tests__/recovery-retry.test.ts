import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express from 'express';
import { expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../../../repositories/flow-run-repository.js';
import { createInternalRunsRouter } from '../runs.js';

async function fixture() {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT, status TEXT, retry_epoch INTEGER,
    completed_at INTEGER, state_json TEXT, params_json TEXT, gmt_modified INTEGER, parent_flow_id TEXT);
    INSERT INTO flow_runs VALUES ('flow', 'workflow', 'failed', 2, 30, '{"workflowId":"workflow","retryEpoch":2}', NULL, 50, NULL);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT, workflow_id TEXT, node_id TEXT, status TEXT, started_at INTEGER);
    INSERT INTO node_executions VALUES (1, 'flow', 'workflow', 'content-analysis', 'failed', 10);
    CREATE TABLE flow_events (event_id TEXT, flow_id TEXT, workflow_id TEXT, node_id TEXT, event_type TEXT,
      time INTEGER, data_json TEXT, gmt_create INTEGER, gmt_modified INTEGER);`);
  const app = express(); app.use(express.json()); app.use('/runs', createInternalRunsRouter(new FlowRunRepository(db)));
  const server = app.listen(0, '127.0.0.1'); await once(server, 'listening');
  const root = `http://127.0.0.1:${(server.address() as AddressInfo).port}/runs`;
  const put = (input: { flowId?: string; bodyFlowId?: string; requestId?: string; nodeId?: string; epoch?: number; legacy?: 'bare' | 'checkpoint' } = {}) => {
    const epoch = input.epoch ?? 3;
    const checkpoint = JSON.stringify({ workflowId: 'workflow', retryEpoch: epoch });
    return fetch(`${root}/${input.flowId ?? 'flow'}/${input.legacy ? 'retry-resume' : 'recovery-retry-resume'}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ retry_epoch: epoch, ...(input.legacy === 'bare' ? {} : { state_json: checkpoint }),
        ...(input.legacy ? {} : { flow_id: input.bodyFlowId ?? input.flowId ?? 'flow', recovery: { requestId: input.requestId ?? 'first', nodeId: input.nodeId ?? 'content-analysis' } }) }) });
  };
  return { raw, put, flow: () => raw.prepare('SELECT status, retry_epoch, completed_at FROM flow_runs').get(),
    events: () => raw.prepare('SELECT event_id, flow_id, workflow_id, node_id, event_type FROM flow_events').all(),
    close: async () => { server.close(); await once(server, 'close'); await db.close(); } };
}

it('commits the failed-run CAS and one exact admission receipt; a different request cannot share the retry', async () => {
  const f = await fixture();
  try {
    const responses = await Promise.all([f.put(), f.put({ requestId: 'other' })]);
    expect(responses.map(r => r.status).sort()).toEqual([200, 409]);
    const winner = responses[0].ok ? 'first' : 'other';
    expect(f.events()).toEqual([{ event_id: `cortex-retry-admitted:3:${winner}`, flow_id: 'flow', workflow_id: 'workflow',
      node_id: 'content-analysis', event_type: 'node_recovery_retry_admitted' }]);
    expect(f.flow()).toEqual({ status: 'running', retry_epoch: 3, completed_at: null });
    expect(await (await f.put({ requestId: winner })).json()).toEqual({ success: true });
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
    f.raw.exec(`INSERT INTO node_executions VALUES (2, 'flow', 'workflow', 'content-analysis', 'succeeded', 10)`);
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
