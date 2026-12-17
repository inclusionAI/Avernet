import Database from 'better-sqlite3';
import { Router, type Request, type Response } from 'express';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrationsV1To36 } from '@avernet/clawweb-shared/server/schema-v1-36';
import { ScheduledTriggerRepository } from '../../../repositories/scheduled-trigger-repository.js';
import { createInternalScheduledTriggersRouter } from '../scheduled-triggers.js';

let raw: Database.Database;
let db: SqliteDatabase;
let repo: ScheduledTriggerRepository;
const slot = Date.UTC(2026, 4, 12, 10, 30);

beforeEach(async () => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  for (const sql of migrationsV1To36.find(m => m.version === 3)!.sql) raw.exec(sql);
  raw.exec(`CREATE TABLE flow_runs (workflow_id TEXT, status TEXT);
  INSERT INTO flow_runs VALUES ('wf:demo', 'running'), ('wf:demo', 'blocked'), ('wf:demo', 'succeeded'),
    ('wf:demo', 'failed'), ('other', 'running');`);
  repo = new ScheduledTriggerRepository(db);
  const input = { workflowId: 'wf:demo', packId: 'demo', cronExpression: '* * * * *', nextFireTime: slot };
  await repo.create({ ...input, triggerId: 'job:daily' });
  await repo.create({ ...input, triggerId: 'disabled', enabled: false });
});

afterEach(() => db.close());

// Drive Express routing and middleware directly without opening a socket.
function request(path: string, body?: unknown, method?: "GET" | "POST" | "PUT" | "DELETE") {
  const router = Router();
  const prefix = '/api/internal/scheduled-triggers';
  router.use(prefix, createInternalScheduledTriggersRouter({ scheduledTriggerRepo: repo }));
  const url = new URL(prefix + path, 'http://localhost');
  const req = { method: method ?? (body === undefined ? 'GET' : 'PUT'), url: url.pathname + url.search, body,
    query: Object.fromEntries(url.searchParams) };
  return new Promise<{ status: number; body: any }>((resolve, reject) => {
    const res = { locals: {}, statusCode: 200, set: () => res, status(code: number) { this.statusCode = code; return this; },
      json(value: unknown) { resolve({ status: this.statusCode, body: value }); } };
    router(req as Request, res as unknown as Response, error => reject(error ?? new Error(`No route for ${path}`)));
  });
}

it('counts running and blocked flows only for the requested workflow, and fails closed on read errors', async () => {
  const path = '/workflow/wf%3Ademo/running-count';
  expect(await request(path)).toEqual({ status: 200, body: { success: true, data: { count: 2 } } });
  expect(await request('/workflow/idle/running-count')).toMatchObject({ status: 200, body: { data: { count: 0 } } });
  raw.exec('DROP TABLE flow_runs');
  expect(await request(path)).toMatchObject({ status: 500, body: { success: false } });
});

it('matches the scheduler enabled, millisecond due and fire-times contracts at default concurrency', async () => {
  const enabled = await request('?enabled=true');
  expect(enabled.body.data).toMatchObject([{ trigger_id: 'job:daily', max_concurrent: 1 }]);
  const due = (now: number) => request(`/due?now=${now}`);
  expect((await due(slot - 1)).body.data).toEqual([]);
  expect((await due(slot)).body.data).toMatchObject([{ trigger_id: 'job:daily' }]);
  const path = '/job%3Adaily/fire-times';
  const nextFireTime = slot + 60_000;
  expect(await request(path, { lastFireTime: null, nextFireTime }))
    .toEqual({ status: 200, body: { success: true, data: { affected: true } } });
  expect((await due(slot)).body.data).toEqual([]);
  expect((await due(nextFireTime)).body.data).toMatchObject([{ last_fire_time: null, next_fire_time: nextFireTime }]);
  expect((await request(path, { lastFireTime: nextFireTime, nextFireTime: nextFireTime + 60_000 })).status).toBe(200);
  expect((await repo.getById('job:daily'))?.last_fire_time).toBe(nextFireTime);
});

it('rejects invalid cutoffs and never confirms missing or failed occurrence writes', async () => {
  const path = '/job%3Adaily/fire-times';
  const times = { lastFireTime: null, nextFireTime: slot + 60_000 };
  expect((await request('/due?now=not-a-time')).status).toBe(400);
  expect((await request(path, { ...times, nextFireTime: '1' })).status).toBe(400);
  expect((await request('/missing/fire-times', times)).status).toBe(404);
  raw.exec(`CREATE TRIGGER fail_update BEFORE UPDATE ON scheduled_triggers
    BEGIN SELECT RAISE(ABORT, 'write rejected'); END`);
  expect(await request(path, times)).toMatchObject({ status: 500, body: { success: false } });
  expect((await repo.getById('job:daily'))?.next_fire_time).toBe(slot);
});


it('accepts ClawMind camelCase and legacy snake_case across the full scheduler contract', async () => {
  const created = await request('/', {
    triggerId: 'job:camel', workflowId: 'wf:demo', packId: 'demo',
    cronExpression: '* * * * *', timezone: 'UTC', paramsJson: '{"ticket":"C01"}',
    maxConcurrent: 1, enabled: true,
  }, 'POST');
  expect(created.status).toBe(201);
  expect(created.body.data).toMatchObject({ trigger_id: 'job:camel', workflow_id: 'wf:demo', max_concurrent: 1, enabled: 1 });

  const listed = await request('?workflowId=wf%3Ademo');
  expect(listed.status).toBe(200);
  expect(listed.body.data.map((row: { trigger_id: string }) => row.trigger_id)).toContain('job:camel');

  const updated = await request('/job%3Acamel', {
    cronExpression: '*/5 * * * *', paramsJson: '{"ticket":"C02"}', maxConcurrent: 1, enabled: false,
  }, 'PUT');
  expect(updated.status).toBe(200);
  expect(updated.body.data).toMatchObject({ cron_expression: '*/5 * * * *', params_json: '{"ticket":"C02"}', enabled: 0 });

  const enabled = await request('/job%3Acamel/enable', undefined, 'PUT');
  expect(enabled.status).toBe(200);
  expect(enabled.body.data).toMatchObject({ trigger_id: 'job:camel', enabled: 1 });
  const disabled = await request('/job%3Acamel/disable', undefined, 'PUT');
  expect(disabled.status).toBe(200);
  expect(disabled.body.data).toMatchObject({ trigger_id: 'job:camel', enabled: 0 });

  const fireTimes = await request('/job%3Acamel/fire-times', { lastFireTime: slot, nextFireTime: slot + 60_000 }, 'PUT');
  expect(fireTimes).toEqual({ status: 200, body: { success: true, data: { affected: true } } });
});

it('rejects contradictory dual field spellings instead of silently choosing a scheduler value', async () => {
  expect((await request('/', { triggerId: 'job:conflict', trigger_id: 'job:other', workflowId: 'wf:demo', packId: 'demo', cronExpression: '* * * * *' }, 'POST')).status).toBe(400);
});

it('persists the first slot on insert and updates the schedule and next slot as one write', async () => {
  const input = { trigger_id: 'from-command', workflow_id: 'another', pack_id: 'demo', cron_expression: '0 9 * * *',
    timezone: 'Asia/Shanghai', next_fire_time: slot, max_concurrent: 0, enabled: 1 };
  expect(await request('/', input, 'POST')).toMatchObject({ status: 201, body: { data: input } });
  expect((await request(`/due?now=${slot}`)).body.data).toContainEqual(expect.objectContaining(input));
  const patch = { cron_expression: '0 10 * * *', next_fire_time: slot + 3600000 };
  expect(await request('/from-command', patch)).toMatchObject({ status: 200, body: { data: patch } });
  expect((await request('?enabled=true&workflowId=another')).body.data).toMatchObject([{ ...input, ...patch }]);
  raw.exec(`CREATE TRIGGER bad_slot BEFORE UPDATE OF next_fire_time ON scheduled_triggers
    BEGIN SELECT RAISE(ABORT, 'bad slot'); END`);
  expect((await request('/from-command', { cron_expression: '0 11 * * *', next_fire_time: slot + 7200000 })).status).toBe(500);
  expect(await repo.getById(input.trigger_id)).toMatchObject(patch);
});

it('does not mutate the schedule on malformed times, flags, mixed aliases or ambiguous filters', async () => {
  const before = await repo.getById('job:daily');
  for (const patch of [{ enabled: 2 }, { enabled: 'false' }, { lastFireTime: -1 }, { next_fire_time: '5' },
    { maxConcurrent: -1 }, { maxConcurrent: 0.2 }, { nextFireTime: slot, next_fire_time: slot + 1 }]) {
    expect((await request('/job%3Adaily', { ...patch, timezone: 'Asia/Shanghai' })).status).toBe(400);
  }
  expect((await request('?workflowId=other&workflow_id=wf%3Ademo')).status).toBe(400);
  expect(await repo.getById('job:daily')).toEqual(before);
});

it('reports storage errors instead of successful empty polls, missing rows or unconfirmed writes', async () => {
  raw.exec(`CREATE TRIGGER ignore_write BEFORE UPDATE ON scheduled_triggers BEGIN SELECT RAISE(IGNORE); END`);
  expect((await request('/job%3Adaily', { enabled: false })).status).toBe(500);
  raw.exec('DROP TABLE scheduled_triggers');
  for (const path of ['/due', '?enabled=true', '?workflowId=wf%3Ademo', '/job%3Adaily']) {
    expect((await request(path)).status).toBe(500);
  }
  expect((await request('/job%3Adaily/disable', {})).status).toBe(500);
});
