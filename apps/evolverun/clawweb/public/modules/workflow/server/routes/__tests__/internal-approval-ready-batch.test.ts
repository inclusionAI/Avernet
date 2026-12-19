// @vitest-environment node
import { once } from 'node:events';
import type { AddressInfo } from 'node:net';
import Database from 'better-sqlite3';
import express, { type NextFunction } from 'express';
import { describe, expect, it, onTestFinished } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { sqliteApprovalReadyDdl } from '@avernet/clawweb-shared/server/schema-approval-consumption';
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js';
import { createInternalApprovalCardsRouter } from '../internal/approval-cards.js';

async function fixture(groupSize: number) {
  const trace: string[] = [];
  const raw = new Database(':memory:', { verbose: sql => trace.push(sql) });
  const db = new SqliteDatabase(raw);
  onTestFinished(() => db.close());
  raw.exec(sqliteApprovalReadyDdl);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT PRIMARY KEY, origin_bot_id TEXT, status TEXT, completed_at INTEGER);
    CREATE TABLE approval_cards (id INTEGER PRIMARY KEY, flow_id TEXT, status TEXT DEFAULT 'approved',
      delivery_mode TEXT DEFAULT 'card-web', processed_at INTEGER, resolved_at INTEGER, node_id TEXT,
      workflow_id TEXT, workflow_title TEXT, approval_type TEXT, message TEXT, card_fields_json TEXT,
      approver_ids TEXT, approver_names TEXT, approval_policy TEXT, approved_by TEXT, rejected_by TEXT,
      created_at INTEGER, comment TEXT, gmt_create INTEGER, gmt_modified INTEGER) STRICT;
    INSERT INTO flow_runs (flow_id, origin_bot_id) VALUES ('a', 'bot-a'), ('b', 'bot-b');
    INSERT INTO approval_cards (id, flow_id, resolved_at) VALUES (1, 'a', 1), (2, 'a', 2), (3, 'b', 3);
    INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at) VALUES
      (1, 'bot-a', 1), (2, 'bot-a', 2), (3, 'bot-b', 3);`);
  trace.length = 0;

  const app = express();
  // Admit the first group of real HTTP requests to their routers in one turn,
  // independent of how many poll phases the OS takes to accept their sockets.
  const waiting: NextFunction[] = [];
  app.use((_req, _res, next) => {
    if (groupSize === 0) return next();
    waiting.push(next);
    if (--groupSize === 0) for (const enter of waiting.splice(0)) enter();
  });
  const repo = new ApprovalCardRepository(db);
  for (const [mount, mode] of [['r', 'ready'], ['s', 'ready'], ['off', 'off']] as const) {
    const policy = { mode };
    app.use(`/${mount}`, createInternalApprovalCardsRouter(repo, () => policy));
  }
  const server = app.listen(0, '127.0.0.1');
  onTestFinished(() => new Promise<void>((resolve, reject) => server.close(err => err ? reject(err) : resolve())));
  await once(server, 'listening');
  const { port } = server.address() as AddressInfo;
  const get = (path: string) => fetch(`http://127.0.0.1:${port}${path}`);
  const ids = async (path: string) => {
    const response = await get(path);
    expect(response.status).toBe(200);
    return (await response.json()).data.map((card: { id: number }) => card.id);
  };
  return { raw, trace, get, ids, transactions: () => trace.filter(sql => sql.startsWith('BEGIN')).length,
    pages: () => trace.filter(sql => sql.includes('FROM approval_ready_index i WHERE')).length,
    legacyReads: () => trace.filter(sql => sql.includes('FROM approval_cards ac') && sql.includes('LEFT JOIN flow_runs fr')).length,
    comparisonReads: () => trace.filter(sql => sql.includes('FROM approval_cards ac') && sql.includes('AND EXISTS')).length };
}

const scoped = '/resolved?botId=bot-a&limit=1';

describe('mounted ready poll batches', () => {
  it.each([scoped, '/resolved'])('returns 200 and an empty list with just one index query per empty batch (%s)', async path => {
    const { raw, trace, get } = await fixture(2);
    raw.exec('DELETE FROM approval_ready_index'); // Eligible source rows must not cause a fallback.
    trace.length = 0;
    for (const response of await Promise.all([get('/r' + path), get('/r' + path)])) {
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ success: true, data: [] });
    }
    expect(trace).toEqual([
      expect.stringMatching(/^BEGIN/), expect.stringContaining('FROM approval_ready_index i WHERE'), 'COMMIT',
    ]);
  });

  it('shares one index page and two keyed lookups per matching batch; the next sees consumption', async () => {
    const { ids, raw, trace, transactions, pages, legacyReads, comparisonReads } = await fixture(2);
    const path = '/r' + scoped;
    expect(await Promise.all([ids(path), ids(path)])).toEqual([[2], [2]]);
    expect(trace).toEqual([
      expect.stringMatching(/^BEGIN/),
      expect.stringContaining('FROM approval_ready_index i WHERE'),
      expect.stringContaining('FROM approval_cards ac WHERE ac.id IN ('),
      expect.stringContaining('FROM flow_runs fr WHERE fr.flow_id = '),
      'COMMIT',
    ]);
    raw.exec('UPDATE approval_cards SET processed_at=10 WHERE id=2');
    expect(await ids(path)).toEqual([1]);
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([2, 2, 0, 0]);
  });

  it('isolates bot, global scope, limit and router even on the same database', async () => {
    const { ids, transactions, pages, legacyReads, comparisonReads } = await fixture(5);
    const paths = ['/r' + scoped, '/r/resolved?botId=bot-b&limit=1', '/r/resolved?limit=1',
      '/r/resolved?botId=bot-a&limit=2', '/s' + scoped];
    expect(await Promise.all(paths.map(ids))).toEqual([[2], [3], [3], [2, 1], [2]]);
    expect(await ids('/r/resolved?botId=other')).toEqual([]);
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([6, 6, 0, 0]);
  });

  it('batches ready separately and keeps off polls on the legacy cache', async () => {
    const { ids, transactions, pages, legacyReads, comparisonReads } = await fixture(4);
    const paths = ['/r' + scoped, '/r' + scoped, '/off' + scoped, '/off' + scoped];
    expect(await Promise.all(paths.map(ids))).toEqual(Array.from({ length: paths.length }, () => [2]));
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([1, 1, 1, 0]);
    expect(await ids('/off' + scoped)).toEqual([2]);
    expect(legacyReads()).toBe(1);
  });

  it('only OFF delivers legacy orphan, completed-at and non-normalized terminal rows', async () => {
    const { raw, ids, transactions, pages, legacyReads, comparisonReads } = await fixture(0);
    raw.exec(`INSERT INTO flow_runs (flow_id, origin_bot_id, status, completed_at)
      VALUES ('stamped', 'bot-a', 'waiting', 0), ('not-normalized', 'bot-a', ' SUCCEEDED ', NULL);
      INSERT INTO approval_cards (id, flow_id, resolved_at) VALUES
        (4, 'missing', 4), (5, 'stamped', 5), (6, 'not-normalized', 6);
      INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at) VALUES
        (4, 'bot-a', 4), (5, 'bot-a', 5), (6, 'bot-a', 6);`);
    const byBot = '/resolved?botId=bot-a';
    expect(await ids('/off' + byBot)).toEqual([6, 5, 4, 2, 1]);
    expect(await ids('/off/resolved')).toEqual([6, 5, 4, 3, 2, 1]);
    expect(await ids('/r' + byBot)).toEqual([2, 1]);
    expect(await ids('/r/resolved')).toEqual([3, 2, 1]);
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([2, 2, 2, 0]);
  });

  it.each([
    ['missing index table', 'DROP TABLE approval_ready_index', 0],
    ['stale ordering key', 'UPDATE approval_ready_index SET resolved_at = resolved_at + 100', 2],
  ] as const)('returns retryable 503 for scoped and global ready polls on %s; off still reads legacy', async (_failure, sql, expectedPages) => {
    const { raw, get, ids, transactions, pages, legacyReads, comparisonReads } = await fixture(2);
    raw.exec(sql);
    const responses = await Promise.all([get('/r' + scoped), get('/r/resolved?limit=1')]);
    for (const response of responses) {
      expect(response.status).toBe(503);
      expect(response.headers.get('Retry-After')).toBe('2');
      expect(await response.json()).toEqual({
        success: false, error: 'Service Unavailable', message: 'Approval poll temporarily unavailable',
      });
    }
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([2, expectedPages, 0, 0]);
    expect(await ids('/off' + scoped)).toEqual([2]);
    expect(await ids('/off/resolved?limit=1')).toEqual([3]);
    expect([transactions(), pages(), legacyReads(), comparisonReads()]).toEqual([2, expectedPages, 2, 0]);
  });
});
