import { once } from 'node:events';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import express from 'express';
import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import type { CompressionResults } from '../../contracts/compression-job.js';
import { createCompressionCommandsRouter } from '../compression-commands.js';
import { createContextCompressionBenchRouter } from '../context-compression-bench.js';
import { ContextCompressionBenchRepository } from '../../repositories/context-compression-bench-repository.js';
import { SqlCompressionQueue } from '../../repositories/compression-queue.js';
import { compressionCommands, processNextCompression } from '../../services/compression-jobs.js';

let db: SqliteDatabase, queue: SqlCompressionQueue, base: string;
let server: ReturnType<express.Application['listen']>;
const origin = 'https://bench.example.test';
const body = { name: '合成评测', cases: 4, budgetPercent: 50, seed: 1, algorithms: ['full', 'typed'], requestId: randomUUID() };
const resolveAdmin = vi.fn(async (): Promise<string | null> => 'alice');
const post = (overrides = {}, headers = {}) => fetch(`${base}/runs`, {
  method: 'POST', headers: { origin, 'content-type': 'application/json', 'X-ClawWeb-Compression': 'v1', ...headers },
  body: JSON.stringify({ ...body, ...overrides }),
});
const get = async (path: string) => (await fetch(base + path)).json();
const online = () => queue.heartbeat('worker-a', '评测机 A');
const expire = () => db.exec('UPDATE cm_context_compression_worker SET lease_until=0');

beforeEach(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  for (const file of ['compression-bench.local.sqlite.sql', 'compression-worker-v1.sql']) {
    await db.exec(readFileSync(new URL(`../../../../../../scripts/sql/${file}`, import.meta.url), 'utf8'));
  }
  queue = new SqlCompressionQueue(db);
  resolveAdmin.mockResolvedValue('alice');
  const app = express();
  app.use(express.json());
  app.use('/compression', createCompressionCommandsRouter(compressionCommands(queue), { origin, resolveAdmin }));
  app.use(createContextCompressionBenchRouter(new ContextCompressionBenchRepository(db)));
  server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('Missing server address');
  base = `http://127.0.0.1:${address.port}/compression`;
});
afterEach(async () => {
  await new Promise<void>(resolve => server.close(() => resolve()));
  await db.close();
});

function results(runId: string): CompressionResults {
  const cases = Array.from({ length: 8 }, (_, i) => ({ bench_run_id: runId, case_id: `c-${i}`, case_index: i,
    algorithm_id: i % 2 ? 'typed' : 'full', status: 'completed', split_name: 'dev', input_tokens: 100, output_tokens: i % 2 ? 50 : 100 }));
  const metrics = [{ bench_run_id: runId, metric_id: 'm1', case_id: 'c-0', metric_level: 'case', metric_name: 'token_reduction', metric_value: 0 }];
  return { cases, metrics };
}

it('launches only with a live worker, then publishes one complete snapshot through the real read API', async () => {
  expect(await get('/executor')).toEqual({ available: false, executor: null });
  expect((await post()).status).toBe(503);
  expect(await online()).toBe(true);
  expect(await get('/executor')).toEqual({ available: true, executor: '评测机 A' });
  const response = await post();
  expect(response.status).toBe(202);
  const { runId } = await response.json();
  expect((await get('/runs')).runs).toMatchObject([{ status: 'pending', bench_run_id: runId, scene: '评测机 A' }]);
  const run = vi.fn(async job => {
    expect(job).toMatchObject({ runId, input: { name: body.name, algorithms: body.algorithms } });
    const detail = await get(`/runs/${runId}`);
    expect(detail).toMatchObject({ run: { status: 'running' }, cases: [], metrics: [] });
    expect(detail.run).not.toHaveProperty('run_config_json');
    return results(runId);
  });
  expect(await processNextCompression(queue, 'worker-a', { run })).toBe('completed');
  expect(await processNextCompression(queue, 'worker-a', { run })).toBe('idle');
  expect(run).toHaveBeenCalledTimes(1);
  const detail = await get(`/runs/${runId}`);
  expect(detail.run).toMatchObject({ status: 'completed', completed_at: expect.any(Number) });
  expect(detail.cases).toHaveLength(8);
  expect(detail.metrics[0].case_id).toBe(detail.cases[0].case_id);
  expect((await get('/runs')).runs[0]).toMatchObject({ case_count: 8, algorithm_count: 2, token_reduction: 0.25 });
  await queue.release('worker-a');
  expect(await queue.executor()).toBeNull();
  expect(await (await post()).json()).toEqual({ runId, status: 'completed' });
});

it('rejects unverified callers, foreign origins, invalid payloads and offline submissions without side effects', async () => {
  await online();
  resolveAdmin.mockResolvedValue(null);
  expect((await post({}, { 'x-user-id': 'alice' })).status).toBe(403);
  resolveAdmin.mockResolvedValue('alice');
  for (const headers of [{ origin: 'null' }, { 'sec-fetch-site': 'cross-site' }, { 'X-ClawWeb-Compression': '' }]) {
    expect((await post({}, headers)).status).toBe(403);
  }
  for (const invalid of [{ owner: 'x' }, { cases: 201 }, { seed: 0 }, { budgetPercent: 0.5 }, { name: '--db' },
    { requestId: 'bad' }, { algorithms: ['typed'] }, { algorithms: ['full', 'full'] }, { algorithms: ['full', 'other'] }]) {
    expect((await post(invalid)).status).toBe(400);
  }
  await expire();
  expect((await post()).status).toBe(503);
  await db.exec('DROP TABLE cm_context_compression_worker');
  expect((await post()).status).toBe(503);
  expect((await get('/runs')).runs).toEqual([]);
});

it('serializes duplicate submissions, rejects conflicting reuse and bounds queue growth', async () => {
  await online();
  const receipts = await Promise.all([post(), post()].map(async request => (await request).json()));
  expect(receipts[0]).toEqual(receipts[1]);
  expect((await post({ cases: 10 })).status).toBe(409);
  resolveAdmin.mockResolvedValue('bob');
  expect((await post()).status).toBe(409);
  for (let i = 1; i < 16; i++) expect((await post({ requestId: randomUUID() })).status).toBe(202);
  expect((await post({ requestId: randomUUID() })).status).toBe(429);
  expect((await get('/runs')).runs).toHaveLength(16);
});

it('fences a lost worker, never claims external jobs and rejects stale output', async () => {
  await online();
  expect(await queue.heartbeat('worker-b', 'B')).toBe(false);
  const { runId } = await (await post()).json();
  await db.exec("INSERT INTO cm_context_compression_bench_runs (bench_run_id, experiment_name, experiment_version,target_type,status) VALUES ('external','import','v1','other','pending')");
  await queue.claim('worker-a');
  expect(await queue.claim('worker-a')).toBeNull();
  await expire();
  expect(await queue.heartbeat('worker-b', 'B')).toBe(true);
  await expect(queue.settle('worker-a', runId, results(runId))).rejects.toThrow();
  expect(await queue.claim('worker-b')).toBeNull();
  expect((await get(`/runs/${runId}`)).run.status).toBe('failed');
  expect((await get('/runs/external')).run.status).toBe('pending');
});

it.each(['runner', 'partial', 'write'])('rolls back and records failure when %s fails', async failure => {
  await online();
  const { runId } = await (await post()).json();
  const data = results(runId);
  if (failure === 'write') data.metrics.push(data.metrics[0]);
  if (failure === 'partial') data.cases.pop();
  const outcome = await processNextCompression(queue, 'worker-a', { run: async () => {
    if (failure === 'runner') throw new Error('private diagnostics');
    return data;
  } });
  expect(outcome).toBe('failed');
  const detail = await get(`/runs/${runId}`);
  expect(detail).toMatchObject({ run: { status: 'failed' }, cases: [], metrics: [] });
  expect(JSON.stringify(detail)).not.toContain('private diagnostics');
});
