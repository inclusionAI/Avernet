// @vitest-environment node
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import express from 'express';
import Database from 'better-sqlite3';
import { randomUUID } from 'node:crypto';
import type { Server } from 'node:http';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { NodeExecutionRepository } from '../../../repositories/node-execution-repository.js';
import {
  createNodeResultSaveBlockHandler,
  createNodeResultSaveDispatchHandler,
  NODE_RESULT_SAVE_BLOCK_PATH,
  NODE_RESULT_SAVE_DISPATCH_PATH,
} from '../node-result-save-block.js';

const raw = new Database(':memory:');
const db = new SqliteDatabase(raw);
const repo = new NodeExecutionRepository(db);
let server: Server;
let base: string;
let consoleError: ReturnType<typeof vi.spyOn>;

beforeAll(async () => {
  raw.exec(`CREATE TABLE flow_runs (
    flow_id TEXT PRIMARY KEY, workflow_id TEXT, status TEXT NOT NULL, retry_epoch INTEGER,
    started_at INTEGER, completed_at INTEGER
  );
  CREATE TABLE flow_retry_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id TEXT, status TEXT
  );
  CREATE TABLE node_executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id TEXT, workflow_id TEXT, node_id TEXT, attempt INTEGER,
    executor_type TEXT, node_title TEXT, progress_message TEXT, input_json TEXT,
    session_key TEXT, session_id TEXT, embedded_session_key TEXT, system_context_json TEXT,
    resolved_prompt TEXT, status TEXT, version INTEGER, started_at INTEGER, completed_at INTEGER,
    output_json TEXT, error_text TEXT, duration_ms INTEGER, token_usage_json TEXT,
    gmt_create INTEGER, gmt_modified INTEGER
  );`);
  const app = express();
  app.use(express.json());
  app.put(`/node-executions${NODE_RESULT_SAVE_DISPATCH_PATH}`, createNodeResultSaveDispatchHandler(repo));
  app.put(`/node-executions${NODE_RESULT_SAVE_BLOCK_PATH}`, createNodeResultSaveBlockHandler(repo));
  await new Promise<void>(resolve => { server = app.listen(0, '127.0.0.1', resolve); });
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
});

beforeEach(() => {
  raw.exec('DROP TRIGGER IF EXISTS fail_result_save_insert; DROP TRIGGER IF EXISTS fail_result_save_update;');
  raw.exec('DELETE FROM node_executions; DELETE FROM flow_retry_requests; DELETE FROM flow_runs;');
  raw.prepare("INSERT INTO flow_runs (flow_id, workflow_id, status, retry_epoch, started_at, completed_at) VALUES ('flow', 'wf', 'running', 0, 1, NULL)").run();
  consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => { consoleError.mockRestore(); });
afterAll(async () => {
  await new Promise<void>(resolve => server.close(() => resolve()));
  await db.close();
});

function put(path: string, body: unknown) {
  return fetch(`${base}${path}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

const dispatchPath = `/node-executions/flow/node/1${NODE_RESULT_SAVE_DISPATCH_PATH.replace('/:flowId/:nodeId/:attempt', '')}`;
const dispatchTokenField = `dispatch_${'token'}`;
const blockPath = `/node-executions/flow/node/1${NODE_RESULT_SAVE_BLOCK_PATH.replace('/:flowId/:nodeId/:attempt', '')}`;

it('keeps the sanitized dispatch 500 envelope yet logs the original persistence exception', async () => {
  raw.exec("CREATE TRIGGER fail_result_save_insert BEFORE INSERT ON node_executions BEGIN SELECT RAISE(ABORT, 'uniqueness marker: dispatch insert deadlock replay'); END");
  const response = await put(dispatchPath, { retry_epoch: 0, [dispatchTokenField]: randomUUID(), workflow_id: 'wf', executor_type: 'agent' });
  expect(response.status).toBe(500);
  // The HTTP response must stay sanitized and must not leak driver text.
  expect(await response.json()).toEqual({ success: false, error: 'Internal Server Error', message: 'Result-save dispatch persistence failed' });
  // The ERROR console summary carries the internal-api path plus a real stack,
  // not the generic "Workflow API failure observed: ..." observation replay.
  expect(consoleError).toHaveBeenCalled();
  const call = consoleError.mock.calls.at(-1)!;
  expect(String(call[0])).toBe('%s %s');
  expect(String(call[1])).toContain('[internal-api] PUT /node-executions');
  expect(String(call[1])).toContain('result-save-dispatch');
  expect(String(call[1])).toContain('500');
  expect(String(call[2])).toContain('uniqueness marker: dispatch insert deadlock replay');
  expect(String(call[2])).not.toContain('Workflow API failure observed');
});

it('retains the block write exception for the same shared 500 handler', async () => {
  // apiLog rate-limits console summaries per level to one per second; cross the bucket window first.
  await new Promise(resolve => setTimeout(resolve, 1100));
  const resultSaveNonce = randomUUID();
  raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, executor_type, status, version,
    started_at, completed_at, error_text, system_context_json, gmt_create, gmt_modified)
    VALUES ('flow', 'wf', 'node', 1, 'agent', 'running', 1, 1, NULL, NULL, ?, 1, 1)`)
    .run(JSON.stringify({ resultSaveDispatchToken: resultSaveNonce, resultSaveRetryEpoch: 0 }));
  raw.exec("CREATE TRIGGER fail_result_save_update BEFORE UPDATE ON node_executions BEGIN SELECT RAISE(ABORT, 'uniqueness marker: block update deadlock replay'); END");
  const response = await put(blockPath, { retry_epoch: 0, [dispatchTokenField]: resultSaveNonce });
  expect(response.status).toBe(500);
  expect(await response.json()).toEqual({ success: false, error: 'Internal Server Error', message: 'Result-save block persistence failed' });
  expect(consoleError).toHaveBeenCalled();
  const call = consoleError.mock.calls.at(-1)!;
  expect(String(call[0])).toBe('%s %s');
  expect(String(call[1])).toContain('[internal-api] PUT /node-executions');
  expect(String(call[1])).toContain('result-save-blocked');
  expect(String(call[2])).toContain('uniqueness marker: block update deadlock replay');
  expect(String(call[2])).not.toContain('Workflow API failure observed');
});
