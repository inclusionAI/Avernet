// @vitest-environment node
import { afterEach, beforeEach, expect, it } from 'vitest';
import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../flow-run-repository.js';

let raw: InstanceType<typeof Database>;
let db: SqliteDatabase;
let runs: FlowRunRepository;

beforeEach(() => {
  raw = new Database(':memory:');
  raw.exec(`CREATE TABLE flow_runs (
    flow_id TEXT PRIMARY KEY, status TEXT NOT NULL, retry_epoch INTEGER DEFAULT NULL,
    started_at INTEGER, completed_at INTEGER, gmt_modified INTEGER
  );
  CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT, status TEXT, result_json TEXT);
  INSERT INTO node_executions VALUES (1, 'flow', 'succeeded', 'previous node output');`);
  db = new SqliteDatabase(raw);
  runs = new FlowRunRepository(db);
});

afterEach(async () => { await db.close(); });

function insert(status: string, retryEpoch: number | null, completedAt: number | null = null) {
  raw.prepare(`INSERT INTO flow_runs
    (flow_id, status, retry_epoch, started_at, completed_at, gmt_modified)
    VALUES ('flow', ?, ?, 10, ?, 1)`).run(status, retryEpoch, completedAt);
}

function snapshot() {
  return raw.prepare('SELECT * FROM flow_runs WHERE flow_id = ?').get('flow');
}

it.each([0, null])('promotes initial pending registration with stored epoch %s and explicit epoch zero', async (epoch) => {
  insert('pending', epoch);
  expect(await runs.updateStatus('flow', 'running', 0)).toBe(true);
  expect(snapshot()).toEqual({
    flow_id: 'flow', status: 'running', retry_epoch: epoch, started_at: 10,
    completed_at: null, gmt_modified: expect.any(Number),
  });
  expect(await runs.updateStatus('flow', 'running', 0)).toBe(true);
});

it.each([
  { stored: 0, requested: 1 }, { stored: null, requested: 1 },
  { stored: 1, requested: 0 }, { stored: 2, requested: 1 },
])('rejects mismatched pending registration epochs: stored $stored, requested $requested', async ({ stored, requested }) => {
  insert('pending', stored);
  const before = snapshot();
  expect(await runs.updateStatus('flow', 'running', requested)).toBe(false);
  expect(snapshot()).toEqual(before);
});

it.each([
  { epoch: 0, completedAt: 0 }, { epoch: 0, completedAt: 42 },
  { epoch: null, completedAt: 0 }, { epoch: null, completedAt: 42 },
])('rejects pending epoch $epoch when completed_at is non-null ($completedAt)', async ({ epoch, completedAt }) => {
  insert('pending', epoch, completedAt);
  const before = snapshot();
  expect(await runs.updateStatus('flow', 'running', 0)).toBe(false);
  expect(snapshot()).toEqual(before);
});

// Terminal guards are separate from ordinary initial registration compatibility.
it.each(['failed', 'succeeded', 'cancelled', 'canceled', 'completed'].flatMap((status) =>
  [null, 0, 1].map((epoch) => ({ status, epoch })),
))('does not resurrect $status with matching explicit epoch $epoch', async ({ status, epoch }) => {
  for (const completedAt of [null, 42]) {
    insert(status, epoch, completedAt);
    const before = snapshot();
    expect(await runs.updateStatus('flow', 'running', epoch ?? 0)).toBe(false);
    expect(snapshot()).toEqual(before);
    raw.prepare('DELETE FROM flow_runs').run();
  }
});

it.each(['pending', 'blocked', 'waiting', 'running'])('preserves matching positive-epoch nonterminal %s status updates', async (status) => {
  insert(status, 1);
  expect(await runs.updateStatus('flow', 'running', 1)).toBe(true);
  expect(snapshot()).toMatchObject({ status: 'running', retry_epoch: 1, started_at: 10, completed_at: null });
});

it('does not reopen a completed positive-epoch failure', async () => {
  insert('failed', 1, 42);
  const before = snapshot();
  expect(await runs.updateStatus('flow', 'running', 1)).toBe(false);
  expect(snapshot()).toEqual(before);
});

it('preserves retry promotion and rejects stale epoch-zero registration after retry', async () => {
  insert('failed', 0, 42);
  expect(await runs.resumeForRetry('flow', 1)).toBe('resumed');
  expect(await runs.updateStatus('flow', 'running', 0)).toBe(false);
  expect(await runs.updateStatus('flow', 'waiting', 1)).toBe(true);
  expect(await runs.updateStatus('flow', 'running', 1)).toBe(true);
  expect(snapshot()).toMatchObject({ status: 'running', retry_epoch: 1, started_at: 10, completed_at: null });
});

it.each([null, 0])('preserves omitted-epoch pending startup with stored epoch %s and node history', async epoch => {
  insert('pending', epoch);
  const history = raw.prepare('SELECT * FROM node_executions').all();
  expect(await runs.updateStatus('flow', 'running')).toBe(true);
  expect(snapshot()).toMatchObject({
    status: 'running', retry_epoch: epoch, started_at: 10, completed_at: null,
  });
  expect(raw.prepare('SELECT * FROM node_executions').all()).toEqual(history);
});

it.each(['pending', 'blocked', 'waiting', 'running'])('treats omitted epoch as zero, not the positive stored %s generation', async status => {
  insert(status, 2);
  const before = snapshot();
  expect(await runs.updateStatus('flow', 'running')).toBe(false);
  expect(snapshot()).toEqual(before);
});

// A completion timestamp is a write fence, not permission for a legacy retry.
it.each(['pending', 'failed', 'blocked', 'waiting', 'running'].flatMap(status =>
  [null, 0, 2].map(epoch => ({ status, epoch })),
))('does not clear completed_at or reset epoch for omitted-epoch $status with stored epoch $epoch', async ({ status, epoch }) => {
  insert(status, epoch, 42);
  const before = snapshot();
  const history = raw.prepare('SELECT * FROM node_executions').all();
  expect(await runs.updateStatus('flow', 'running')).toBe(false);
  expect(snapshot()).toEqual(before);
  expect(raw.prepare('SELECT * FROM node_executions').all()).toEqual(history);
});
