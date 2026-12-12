// @vitest-environment node
import { once } from 'node:events';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { AlertRepository } from '../../repositories/alert-repository.js';
import { FlowEventRepository } from '../../repositories/event-repository.js';
import { FlowControlRepository } from '../../repositories/flow-control-repository.js';
import { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { MetricsRepository } from '../../repositories/metrics-repository.js';
import { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { createRunsRouter } from '../runs.js';

const tables = ['flow_runs', 'flow_control_slots', 'flow_control_queue', 'node_executions', 'flow_events', 'flow_metrics', 'triggered_alerts'];
let db: SqliteDatabase;
let raw: Database.Database;
let server: Server;
let base: string;
beforeEach(async () => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  for (const t of tables) raw.exec(`CREATE TABLE ${t} (flow_id TEXT PRIMARY KEY);
    INSERT INTO ${t} VALUES ('selected'), ('another-run');`);
  const app = express();
  app.use((req, _res, next) => { req.isAdmin = true; next(); });
  app.use(createRunsRouter(new FlowRunRepository(db), new NodeExecutionRepository(db), new FlowEventRepository(db),
    new MetricsRepository(db), new AlertRepository(db), new FlowControlRepository(db)));
  server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});
afterEach(async () => {
  await new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); });
  await db.close();
});
const remove = (flowId: string) => fetch(`${base}/${flowId}`, { method: 'DELETE' });
const remaining = (flowId: string) => tables.filter(t => raw.prepare(`SELECT 1 FROM ${t} WHERE flow_id = ?`).get(flowId));

it('rejects an audited retry before deleting anything, including control slots and queue entries', async () => {
  raw.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    INSERT INTO flow_retry_requests VALUES ('selected', 'v2_managed');`);
  const response = await remove('selected');
  expect(response.status).toBe(409);
  expect(remaining('selected')).toEqual(tables);
  expect(await response.json()).toEqual({ error: 'Conflict', message: 'Run is managed by audited retry and cannot be deleted' });
});

it('preserves the regular delete response on a legacy deployment without a mailbox', async () => {
  const response = await remove('selected');
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ deleted: true, details: { nodes: 1, events: 1, metrics: 1, alerts: 1 } });
  expect(remaining('selected')).toEqual([]);
  expect(remaining('another-run')).toEqual(tables);
  expect((await remove('missing')).status).toBe(404);
});

it('rolls back earlier deletions when any required cleanup fails', async () => {
  raw.exec(`CREATE TRIGGER fail_event_delete BEFORE DELETE ON flow_events BEGIN SELECT RAISE(ABORT,'fixture cleanup error'); END;`);
  expect((await remove('selected')).status).toBe(500);
  expect(remaining('selected')).toEqual(tables);
});

it('does not treat a malformed mailbox as an old deployment without one', async () => {
  raw.exec('CREATE TABLE flow_retry_requests (flow_id TEXT)');
  expect((await remove('selected')).status).toBe(500);
  expect(remaining('selected')).toEqual(tables);
});

it('does not block ordinary deletion solely because optional tables were not provisioned', async () => {
  raw.exec('DROP TABLE flow_control_slots; DROP TABLE flow_control_queue; DROP TABLE flow_metrics; DROP TABLE triggered_alerts;');
  const response = await remove('selected');
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ deleted: true, details: { nodes: 1, events: 1, metrics: 0, alerts: 0 } });
  expect(raw.prepare('SELECT * FROM flow_runs').all()).toEqual([{ flow_id: 'another-run' }]);
});

it('does not clean up a different retry-owned run when child tables use broader collation', async () => {
  raw.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    INSERT INTO flow_retry_requests VALUES ('SELECTED', 'v2_managed');
    INSERT INTO flow_runs VALUES ('SELECTED');`);
  for (const table of tables.filter(t => t !== 'flow_runs')) raw.exec(`DROP TABLE ${table};
    CREATE TABLE ${table} (flow_id TEXT COLLATE NOCASE NOT NULL);
    INSERT INTO ${table} VALUES ('selected'), ('SELECTED');`);
  const response = await remove('selected');
  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ deleted: true, details: { nodes: 1, events: 1, metrics: 1, alerts: 1 } });
  for (const table of tables.filter(t => t !== 'flow_runs')) {
    expect(raw.prepare(`SELECT * FROM ${table}`).all()).toEqual([{ flow_id: 'SELECTED' }]);
  }
  expect(remaining('SELECTED')).toEqual(tables);
});

it('does not update a different retry-owned node if the child collation is broader', async () => {
  raw.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    INSERT INTO flow_retry_requests VALUES ('SELECTED', 'v2_managed');
    INSERT INTO flow_runs VALUES ('SELECTED');
    DROP TABLE node_executions;
    CREATE TABLE node_executions (flow_id TEXT COLLATE NOCASE NOT NULL,node_id TEXT,attempt INT,progress_message TEXT,gmt_modified INT);
    INSERT INTO node_executions VALUES ('selected','n',1,NULL,0), ('SELECTED','n',1,NULL,0);`);
  const nodes = new NodeExecutionRepository(db);
  expect(await nodes.updateProgressMessage('selected', 'n', 1, 'ordinary progress')).toBe(true);
  expect(raw.prepare('SELECT flow_id,progress_message FROM node_executions ORDER BY rowid').all()).toEqual([
    { flow_id: 'selected', progress_message: 'ordinary progress' }, { flow_id: 'SELECTED', progress_message: null },
  ]);
});
