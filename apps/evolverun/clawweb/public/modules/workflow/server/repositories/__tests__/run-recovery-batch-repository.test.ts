import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { runRecoveryBatchDdl, recoveryBatchTable, runRecoveryLaunchOriginDdl } from '@avernet/clawweb-shared/server/schema-run-recovery-batch';
import { createRunRecoveryBatchBindings } from '../../services/run-recovery-batch/bindings.js';
import type { RecoveryStoredBatch } from '../../services/run-recovery-batch/types.js';
import { RunRecoveryBatchRepository } from '../run-recovery-batch-repository.js';

const scope = 'prod:work';
const now = 1_803_000_000_000;
const opened: SqliteDatabase[] = [];
const directories: string[] = [];

function connect(file = ':memory:') {
  const db = new SqliteDatabase(new Database(file));
  opened.push(db);
  return { db, repo: new RunRecoveryBatchRepository(db) };
}

async function storage(file?: string) {
  const { db, repo } = connect(file);
  await db.exec(runRecoveryBatchDdl(db));
  return { db, repo };
}

function batch(id: string): RecoveryStoredBatch {
  const target = { flowId: 'old-run', completedAt: now - 1000, epoch: 4 };
  return {
    workflowId: 'work', batchId: id, mode: 'retry', from: '2026-11-27T00:00:00.000Z', to: '2026-12-01T00:00:00.000Z',
    maxRounds: 2, intervalSeconds: 60, currentRound: 1, status: 'running', stopRequested: false, nextRoundAt: null,
    items: [{ flowId: 'old-run', completedAt: target.completedAt, nodeId: 'node', status: 'awaiting', detail: null,
      round: 1, newFlowId: null, target, fingerprint: 'fingerprint',
      attempt: { requestId: 'request', startedAt: now - 50, checkedAt: now - 20, target,
        botId: 'bot', sessionId: 'session', messageId: 'message' } }],
  };
}

async function preview(repo: RunRecoveryBatchRepository, id: string, atScope = scope, expiresAt = now + 1000) {
  await repo.insertPreview({ scope: atScope, ownerId: 'owner', expiresAt, batch: batch(id) }, now);
  return (await repo.find(atScope, id))!;
}

afterEach(async () => {
  vi.restoreAllMocks();
  for (const db of opened.splice(0)) await db.close();
  for (const directory of directories.splice(0)) rmSync(directory, { recursive: true, force: true });
});

it('probes readiness without DDL, including missing, partial, and unusable indexes', async () => {
  const { db, repo } = connect();
  const exec = vi.spyOn(db, 'exec');
  await expect(repo.ensureAvailable()).resolves.toBe(false);
  expect(exec).not.toHaveBeenCalled();

  const ddl = runRecoveryBatchDdl(db);
  await db.exec('CREATE TABLE flow_runs (flow_id TEXT)');
  await db.exec(ddl.replace(', UNIQUE (active_scope)', ''));
  await db.exec(`CREATE UNIQUE INDEX wrong_active_scope ON ${recoveryBatchTable}(active_scope, batch_id)`);
  await db.exec(`CREATE UNIQUE INDEX partial_active_scope ON ${recoveryBatchTable}(active_scope) WHERE kind = 'preview'`);
  await expect(repo.ensureAvailable()).resolves.toBe(false);
  await db.exec(`CREATE UNIQUE INDEX full_active_scope ON ${recoveryBatchTable}(active_scope)`);
  await expect(repo.ensureAvailable()).resolves.toBe(false);
  await db.exec(db.dialect.renderDdl(runRecoveryLaunchOriginDdl));
  await expect(repo.ensureAvailable()).resolves.toBe(true);

  const nonNullable = connect();
  await nonNullable.db.exec('CREATE TABLE flow_runs (flow_id TEXT, launch_origin_json TEXT)');
  await nonNullable.db.exec(ddl.replace('active_scope TEXT DEFAULT NULL', 'active_scope TEXT NOT NULL'));
  await expect(nonNullable.repo.ensureAvailable()).resolves.toBe(false);

  const noop = { dbType: 'noop', query: vi.fn() } as unknown as IDatabase;
  await expect(new RunRecoveryBatchRepository(noop).ensureAvailable()).resolves.toBe(false);
  expect(noop.query).not.toHaveBeenCalled();
});

it('opts into exactly the same durable v165 fence without probing for the v166 column', async () => {
  const { db, repo } = connect();
  const { store } = createRunRecoveryBatchBindings(db, { launchOrigin: 'legacy-no-column' });
  const ddl = runRecoveryBatchDdl(db);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite'); } finally { log.mockRestore(); warn.mockRestore(); }
  await db.exec('ALTER TABLE flow_runs DROP COLUMN launch_origin_json');
  await db.exec(`DROP TABLE ${recoveryBatchTable}`);
  await expect(store.ensureAvailable()).resolves.toBe(false);
  await db.exec(ddl.replace(', UNIQUE (active_scope)', ''));
  const exec = vi.spyOn(db, 'exec');
  await expect(store.ensureAvailable()).resolves.toBe(false);
  expect(exec).not.toHaveBeenCalled();
  exec.mockRestore();
  await db.exec(`CREATE UNIQUE INDEX full_active_scope ON ${recoveryBatchTable}(active_scope)`);
  await expect(repo.ensureAvailable()).resolves.toBe(false);
  const query = vi.spyOn(db, 'query');
  await expect(store.ensureAvailable()).resolves.toBe(true);
  expect(query.mock.calls.map(([sql]) => sql).join('\n')).not.toContain('launch_origin_json');
  const first = await preview(store, 'first');
  const second = await preview(store, 'second');
  await expect(store.activate(first, first.batch, now)).resolves.toBe(true);
  await expect(store.activate(second, second.batch, now)).resolves.toBe(false);
  await db.exec('DROP TABLE flow_events');
  await expect(store.ensureAvailable()).resolves.toBe(false);
});

it('writes only metadata, including the attempt observation timestamp', async () => {
  const { db, repo } = await storage();
  const clean = batch('metadata');
  const [item] = clean.items;
  const prior = { round: 1, status: 'failed' as const, detail: 'observation failed', newFlowId: null, attempt: item.attempt };
  item.history = [prior];
  const payload = { ...clean, params: { omitted: true }, items: [{ ...item, responseBody: 'omitted',
    target: { ...item.target, params: 'omitted' },
    attempt: { ...item.attempt!, token: 'omitted', target: { ...item.target, credentials: 'omitted' } },
    history: [{ ...prior, params: 'omitted', attempt: { ...item.attempt!, authorization: 'omitted' } }] }] };
  await repo.insertPreview({ scope, ownerId: 'owner', expiresAt: now + 1000, batch: payload }, now);
  expect(await repo.find(scope, clean.batchId)).toEqual({ scope, id: clean.batchId, ownerId: 'owner',
    expiresAt: now + 1000, revision: 0, kind: 'preview', batch: clean });
  expect(await repo.find('dev:work', clean.batchId)).toBeNull();
  expect(await repo.latest(scope)).toBeNull();
  const [{ batch_json }] = await db.query<{ batch_json: string }>(`SELECT batch_json FROM ${recoveryBatchTable}`);
  expect(batch_json).not.toContain('omitted');
});

it('permits only one activation across connections, then releases the scope on terminal save', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'run-recovery-db-'));
  directories.push(dir);
  const file = join(dir, 'batches.sqlite');
  const { repo: first } = await storage(file);
  const { repo: second } = connect(file);
  const a = await preview(first, 'a');
  const b = await preview(second, 'b');
  const stale = await preview(second, 'expired', scope, now);
  await expect(second.activate(stale, stale.batch, now)).resolves.toBe(false);
  await expect(first.activate({ ...a, revision: 1 }, a.batch, now)).resolves.toBe(false);

  const race = await Promise.all([first.activate(a, a.batch, now), second.activate(b, b.batch, now)]);
  expect(race.filter(Boolean)).toHaveLength(1);
  const loser = race[0] ? b : a;
  const winner = (await second.latest(scope))!;
  expect(winner).toMatchObject({ id: race[0] ? a.id : b.id, kind: 'batch', revision: 1 });
  expect(await second.find(scope, loser.id)).toEqual(loser);
  expect((await second.active('prod:', 10)).map(row => row.id)).toEqual([winner.id]);

  const later = now + 1100;
  await expect(second.save(winner, { ...winner.batch, stopRequested: true }, later)).resolves.toBe(true);
  await expect(first.save(winner, { ...winner.batch, status: 'completed' }, later)).resolves.toBe(false);
  const updated = (await first.find(scope, winner.id))!;
  await expect(first.save(updated, { ...updated.batch, status: 'stopped' }, later)).resolves.toBe(true);
  await expect(second.active('prod:', 10)).resolves.toEqual([]);
  const terminal = (await first.find(scope, winner.id))!;
  await expect(first.save(terminal, winner.batch, later)).resolves.toBe(false);
  await expect(second.activate(loser, loser.batch, now + 2)).resolves.toBe(true);
  expect(await first.latest(scope)).toMatchObject({ id: loser.id });
  expect(await first.find(scope, winner.id)).toMatchObject({ batch: { status: 'stopped' } });
});

it('scans the exact literal prefix, sorted by oldest update, with the requested limit', async () => {
  const { repo } = await storage();
  for (const [index, value] of ['prod_%!:first', 'prod_%!:second', 'prodAX!:other', 'Prod_%!:other'].entries()) {
    const row = await preview(repo, `active-${index}`, value);
    await repo.activate(row, row.batch, now + index);
  }
  expect((await repo.active('prod_%!:', 1)).map(r => r.id)).toEqual(['active-0']);
  expect((await repo.active('prod_%!:', 2)).map(r => r.id)).toEqual(['active-0', 'active-1']);
});

it('purges expired previews in bounded pages without deleting confirmed history', async () => {
  const { db, repo } = await storage();
  const confirmed = await preview(repo, 'confirmed', scope, now + 5);
  await expect(repo.activate(confirmed, { ...confirmed.batch, status: 'completed' }, now)).resolves.toBe(true);
  await preview(repo, 'unexpired', scope, now + 6);
  for (let index = 0; index < 201; index++) {
    await repo.insertPreview({ scope, ownerId: 'owner', expiresAt: now + 5, batch: batch(`expired-${index}`) }, now);
  }
  await expect(repo.purgeExpiredPreviews(now + 5)).resolves.toBe(200);
  await expect(repo.purgeExpiredPreviews(now + 5)).resolves.toBe(1);
  await expect(repo.purgeExpiredPreviews(now + 5)).resolves.toBe(0);
  expect(await db.query(`SELECT batch_id, kind FROM ${recoveryBatchTable} ORDER BY batch_id`)).toEqual([
    { batch_id: 'confirmed', kind: 'batch' }, { batch_id: 'unexpired', kind: 'preview' },
  ]);
});

it('propagates unrelated SQL failures instead of interpreting them as a CAS conflict', async () => {
  const { db, repo } = await storage();
  const row = await preview(repo, 'original');
  const pending = await preview(repo, 'pending');
  await repo.activate(row, row.batch, now);
  const active = (await repo.find(scope, row.id))!;
  const error = Object.assign(new Error('UNIQUE constraint failed: unrelated.active_scope'), { code: 'SQLITE_CONSTRAINT_UNIQUE' });
  const spy = vi.spyOn(db, 'exec').mockRejectedValue(error);
  await expect(repo.activate(pending, pending.batch, now)).rejects.toBe(error);
  await expect(repo.save(active, active.batch, now)).rejects.toBe(error);
  await expect(repo.purgeExpiredPreviews(now)).rejects.toBe(error);
  spy.mockRestore();
  await expect(repo.insertPreview({ scope, ownerId: 'owner', expiresAt: now + 100, batch: row.batch }, now))
    .rejects.toMatchObject({ code: expect.stringMatching(/^SQLITE_CONSTRAINT_/) });
});

it('normalizes MySQL duplicate-key errors only for the active-scope fence', async () => {
  const { repo } = await storage();
  const row = await preview(repo, 'mysql-conflict');
  const exec = vi.fn<IDatabase['exec']>();
  const managed = new RunRecoveryBatchRepository({ dbType: 'mysql', exec } as IDatabase);
  for (const key of ['uk_run_recovery_batch_active_scope', `${recoveryBatchTable}.uk_run_recovery_batch_active_scope`]) {
    const sqlMessage = `Duplicate entry 'prod:work' for key '${key}'`;
    exec.mockRejectedValueOnce(Object.assign(new Error(sqlMessage), { code: 'ER_DUP_ENTRY', errno: 1062, sqlMessage }));
    await expect(managed.activate(row, row.batch, now)).resolves.toBe(false);
  }
  const other = Object.assign(new Error("Duplicate entry 'x' for key 'PRIMARY'"), { code: 'ER_DUP_ENTRY', errno: 1062 });
  exec.mockRejectedValueOnce(other);
  await expect(managed.activate(row, row.batch, now)).rejects.toBe(other);
});
