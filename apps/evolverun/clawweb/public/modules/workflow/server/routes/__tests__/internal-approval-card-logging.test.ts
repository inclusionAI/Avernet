// @vitest-environment node
import Database from 'better-sqlite3';
import express from 'express';
import type { Server } from 'node:http';
import { afterEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { approvalInputSnapshotDdl } from '@avernet/clawweb-shared/server/schema-approval-input-snapshot';
import { approvalConsumptionColumnDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption';
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js';
import { createInternalApprovalCardsRouter, invalidateResolvedCache } from '../internal/approval-cards.js';
import * as internalLogger from '../internal-logger.js';

// Keep the REAL logger/formatter. Capture only the filesystem boundary so emitted
// entries (including synthetic diagnostics) are tested without writing host logs.
const files = vi.hoisted(() => ({ syncAppend: vi.fn((..._args: unknown[]) => {}), asyncAppend: vi.fn(async (..._args: unknown[]) => {}) }));
vi.mock('node:fs', async importOriginal => ({
  ...await importOriginal<typeof import('node:fs')>(), appendFileSync: files.syncAppend, mkdirSync: vi.fn(),
}));
vi.mock('node:fs/promises', async importOriginal => ({
  ...await importOriginal<typeof import('node:fs/promises')>(), appendFile: files.asyncAppend, mkdir: vi.fn(async () => {}),
}));
const servers: Server[] = [], connections: SqliteDatabase[] = [];
const flushLog = async () => {
  await (internalLogger as { flushInternalApiLog?: () => Promise<void> }).flushInternalApiLog?.();
};
afterEach(async () => {
  await Promise.all(servers.splice(0).map(server => new Promise<void>(resolve => server.close(() => resolve()))));
  await flushLog(); invalidateResolvedCache();
  await Promise.all(connections.splice(0).map(db => db.close()));
  vi.restoreAllMocks(); vi.clearAllMocks();
});

it.each(['pending-read', 'source-read', 'insert'])('emits only stack-free safe metadata on actual internal create %s failure', async operation => {
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
  const logs = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warnings = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const raw = new Database(':memory:'), db = new SqliteDatabase(raw); connections.push(db);
  for (const ddl of migrations.find(m => m.version === 15)!.sql) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(db.dialect.renderDdl(approvalConsumptionColumnDdl));
  for (const ddl of approvalInputSnapshotDdl) raw.exec(db.dialect.renderDdl(ddl));
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, params_json TEXT, input_json TEXT);
    INSERT INTO flow_runs VALUES ('f','{"business":"private-source"}',NULL)`);
  // The route/log contract under test does not depend on SQLite's transaction wrapper.
  // Pass the same connection through so monkey-patched query/exec failures remain observable.
  vi.spyOn(db, 'transaction').mockImplementation(async fn => fn(db));
  const repo = new ApprovalCardRepository(db), app = express(); app.use(express.json());
  app.use('/approval-cards', createInternalApprovalCardsRouter(repo));
  const server = app.listen(0, '127.0.0.1'); servers.push(server);
  await new Promise<void>(resolve => server.once('listening', resolve));
  const failure = Object.assign(new Error('private-message Alice Nora'), {
    sql: `INSERT INTO approval_cards VALUES ('{"business":"private-json"}','Alice','Nora')`,
    sqlMessage: 'private-sqlMessage', stack: 'private-stack', code: 'private-code',
  });
  const query = db.query.bind(db);
  if (operation === 'insert') vi.spyOn(db, 'exec').mockRejectedValueOnce(failure);
  else vi.spyOn(db, 'query').mockImplementation((sql, params) =>
    (operation === 'source-read' ? sql.startsWith('SELECT params_json') : sql.includes("status = 'pending'"))
      ? Promise.reject(failure) : query(sql, params));
  const response = await fetch(`http://127.0.0.1:${(server.address() as { port: number }).port}/approval-cards`, {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ flow_id: 'f', node_id: 'n', workflow_id: 'wf', approver_ids: '001', approver_names: 'Alice',
      notification_ids: '900', notification_names: 'Nora', message: 'private-body', params_json: 'private-forged' }),
  });
  expect(response.status).toBe(500);
  const body = await response.json(); await flushLog();
  expect(body).toEqual({ success: false, error: 'Internal Server Error', message: 'Approval card creation failed' });
  expect(raw.prepare('SELECT COUNT(*) AS count FROM approval_cards').get()).toEqual({ count: 0 });
  const fileLines = [...files.syncAppend.mock.calls, ...files.asyncAppend.mock.calls].flatMap(call =>
    String(call[1]).trim().split('\n').filter(Boolean));
  // This assertion proves the real formatter/sink path was exercised.
  const entries = fileLines.map(line => JSON.parse(line.slice(line.indexOf('{'))));
  expect(entries).toEqual([{ ts: expect.any(String), method: 'WRITE', path: '/approval-cards', approverCount: 1, notificationCount: 1 }]);
  expect(errors.mock.calls.at(-1)).toEqual(['[approval-cards] insert failed']);
  expect(errors.mock.calls.every(call => call.length === 1 && /^\[approval-cards?\] (?:create|insert) failed$/.test(String(call[0])))).toBe(true);
  expect(JSON.stringify([body, fileLines, errors.mock.calls, logs.mock.calls, warnings.mock.calls]))
    .not.toMatch(/private-|Alice|Nora|INSERT INTO|business|sqlMessage|stack|observation/i);
});
