import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { createInternalEvolveRouter } from '../internal/evolve.js';

const visible = [
  { event_id: 'node-started', event_type: 'node_started', time: 1, data_json: '{"worker":"ordinary"}' },
  { event_id: 'cortex-retry-admitted:1:request', event_type: 'node_recovery_retry_admitted', time: 4,
    data_json: '{"retryEpoch":1,"requestId":"request"}' },
  { event_id: 'node-succeeded', event_type: 'node_succeeded', time: 6, data_json: null },
];
const journal = [
  { event_id: 'launch-evidence', event_type: 'RUN_RECOVERY_LAUNCH_REGISTERED', time: 2, data_json: '{"digest":"private"}' },
  { event_id: 'CORTEX-RETRY-GRANTED:V1:grant', event_type: 'node_failed', time: 3, data_json: '{"mac":"private"}' },
  { event_id: 'cortex-launch-origin:v1:private', event_type: 'node_started', time: 5, data_json: null },
  { event_id: 'retry-grant', event_type: 'run_recovery_retry_granted', time: 7, data_json: '{"mac":"private"}' },
];
const flow = { flow_id: 'run-1' };
let db: SqliteDatabase;
let server: Server;
let baseUrl: string;

beforeAll(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  await db.exec('CREATE TABLE flow_events (flow_id TEXT, event_id TEXT, event_type TEXT, time INTEGER, data_json TEXT)');
  for (const row of [...journal, ...visible]) {
    await db.exec('INSERT INTO flow_events (flow_id, event_id, event_type, time, data_json) VALUES (?, ?, ?, ?, ?)',
      [flow.flow_id, row.event_id, row.event_type, row.time, row.data_json]);
  }
  const app = express();
  app.use('/api/internal/evolve', createInternalEvolveRouter({
    db,
    evolveRepo: null,
    workflowRuntime: {
      flowRunRepo: { findFullByFlowId: async id => id === flow.flow_id ? flow : null, updateAnalysisStatus: async () => false },
      nodeExecRepo: { findByFlowId: async () => [] },
      nodeStepTraceRepo: { findByFlowId: async () => [] },
      buildRunTimeline: ({ flowEvents = [] }) => ({ count: flowEvents.length, events: flowEvents }),
    },
  }));
  server = await new Promise<Server>(resolve => {
    const listener = app.listen(0, '127.0.0.1', () => resolve(listener));
  });
  baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/internal/evolve/run-archive`;
});

afterAll(async () => {
  if (server) await new Promise<void>(resolve => server.close(() => resolve()));
  await db?.close();
});

describe('internal run archive recovery journal visibility', () => {
  it('returns visible flow events in time order, preserving ordinary history and retry admission receipts', async () => {
    const response = await fetch(`${baseUrl}?flowId=${flow.flow_id}`);
    expect(response.status).toBe(200);
    expect((await response.json()).flowEvents).toEqual(visible.map(row => ({ ...flow, ...row })));
  });

  it('omits private journal events before timeline construction and counting', async () => {
    const response = await fetch(`${baseUrl}/timeline?flowId=${flow.flow_id}`);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ count: visible.length, events: visible.map(row => ({ ...flow, ...row })) });
  });
});
