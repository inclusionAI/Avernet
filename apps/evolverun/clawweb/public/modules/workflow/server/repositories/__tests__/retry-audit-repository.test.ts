import Database from 'better-sqlite3';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { dialectFor } from '@avernet/clawweb-shared/server/db/dialect';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { retryAuditMigrations } from '@avernet/clawweb-shared/server/schema-retry-audit';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import {
  appendRetryAudit, findRetryAuditEvent, RetryAuditConflictError, retryAuditEventId, type RetryAuditEvent,
} from '../retry-audit-repository.js';

const retryId = '11111111-2222-4333-8333-444444444444';
const anotherRetryId = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
const event: RetryAuditEvent = {
  flowId: 'flow', retryId, retryEpoch: null, eventType: 'retry_received', logicalId: 'received',
  nodeId: 'content-analysis', timestamp: 1_700_000_000_123, message: 'Retry received',
  details: { z: 'safe', a: [{ y: false, x: 2 }] },
};

let db: SqliteDatabase;
beforeEach(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  for (const version of [73, 95]) for (const ddl of migrations.find(m => m.version === version)!.sql) {
    await db.exec(db.dialect.renderDdl(ddl));
  }
  await retryAuditMigrations[0].migrate!(db);
  await db.exec('INSERT INTO flow_retry_requests (flow_id,request_id) VALUES (?, ?), (?, ?)',
    [event.flowId, retryId, event.flowId, anotherRetryId]);
});
afterEach(async () => { await db.close(); });
const append = (e: RetryAuditEvent) => db.transaction(tx => appendRetryAudit(tx, e));
const counter = async () => (await db.query<{ audit_next_seq: number | null }>(
  'SELECT audit_next_seq FROM flow_retry_requests WHERE request_id = ?', [retryId]))[0].audit_next_seq;

describe('appendRetryAudit on SQLite', () => {
  it('allocates per-request sequences and preserves timestamps and legacy columns', async () => {
    const later = { ...event, eventType: 'retry_admitted', logicalId: 'admitted', retryEpoch: 1, timestamp: event.timestamp - 100 };
    const second = { ...event, retryId: anotherRetryId };
    for (const [e, retrySeq] of [[event, 1], [later, 2], [second, 1]] as const) {
      await expect(append(e)).resolves.toEqual({ eventId: retryAuditEventId(e), retrySeq, inserted: true });
    }
    expect(retryAuditEventId(event)).toMatch(/^[a-f0-9]{64}$/);
    const rows = await db.query('SELECT seq, retry_seq, retry_epoch, timestamp, retry_id FROM run_logs ORDER BY id');
    expect(rows).toEqual([
      { seq: 0, retry_seq: 1, retry_epoch: null, timestamp: event.timestamp, retry_id: retryId },
      { seq: 0, retry_seq: 2, retry_epoch: 1, timestamp: later.timestamp, retry_id: retryId },
      { seq: 0, retry_seq: 1, retry_epoch: null, timestamp: second.timestamp, retry_id: anotherRetryId },
    ]);
    expect(await counter()).toBe(3);
    expect(await findRetryAuditEvent(db, event)).toMatchObject({ retry_seq: 1, event_id: retryAuditEventId(event) });
    await expect(findRetryAuditEvent(db, { ...event, flowId: 'unrelated' })).resolves.toBeNull();
  });

  it('acknowledges replay without advancing the counter or replacing the original timestamp', async () => {
    await append(event);
    await expect(append({ ...event, timestamp: event.timestamp + 1, details: { a: [{ x: 2, y: false }], z: 'safe' } }))
      .resolves.toEqual({ eventId: retryAuditEventId(event), retrySeq: 1, inserted: false });
    expect(await counter()).toBe(2);
    expect(await db.query('SELECT timestamp, event_details_json FROM run_logs')).toEqual([
      { timestamp: event.timestamp, event_details_json: '{"a":[{"x":2,"y":false}],"z":"safe"}' },
    ]);
  });

  it.each([{ retryEpoch: 2 }, { nodeId: 'other' }, { message: 'other' }, { details: { z: false } }])(
    'rejects mismatched duplicate payload %j without updating the stored event', async patch => {
      await append(event);
      const rows = await db.query('SELECT * FROM run_logs');
      await expect(append({ ...event, ...patch })).rejects.toBeInstanceOf(RetryAuditConflictError);
      expect(await counter()).toBe(2);
      expect(await db.query('SELECT * FROM run_logs')).toEqual(rows);
    });

  it('allows only one terminal event regardless of producer logical ID or outcome', async () => {
    const finished = { ...event, eventType: 'retry_finished', logicalId: 'finish-A', details: { outcome: 'failed' } };
    const replay = { ...finished, logicalId: 'finish-B' };
    const commit = await append(finished);
    await expect(append(replay)).resolves.toEqual({ ...commit, inserted: false });
    await expect(append({ ...replay, details: { outcome: 'success' } })).rejects.toBeInstanceOf(RetryAuditConflictError);
    expect(await db.query('SELECT event_type, retry_seq FROM run_logs')).toEqual([{ event_type: 'retry_finished', retry_seq: 1 }]);
  });

  it('does not create an event for another run or missing request', async () => {
    await expect(append({ ...event, flowId: 'wrong-flow' })).rejects.toThrow('matching persisted request');
    expect(await counter()).toBeNull();
    expect(await db.query('SELECT id FROM run_logs')).toEqual([]);
  });

  it.each([
    { retryId: '' }, { retryId: retryId.toUpperCase().replace('4444', 'ABCD') }, { retryEpoch: Infinity },
    { details: { bad: undefined } }, { details: { tooLong: '中'.repeat(22_000) } }, { timestamp: Number.NaN },
  ])('rejects invalid audit content without consuming a sequence: %s', async patch => {
    await expect(append({ ...event, ...patch })).rejects.toThrow(/retry audit/i);
    expect(await counter()).toBeNull();
  });

  it('rolls back an earlier business write and the allocated sequence when audit insert fails', async () => {
    await db.exec(`CREATE TRIGGER reject_audit BEFORE INSERT ON run_logs BEGIN SELECT RAISE(ABORT, 'log write failed'); END`);
    await expect(db.transaction(async tx => {
      await tx.exec("UPDATE flow_retry_requests SET retry_state = 'received' WHERE request_id = ?", [retryId]);
      await appendRetryAudit(tx, event);
    })).rejects.toThrow('log write failed');
    expect(await db.query('SELECT retry_state, audit_next_seq FROM flow_retry_requests WHERE request_id = ?', [retryId]))
      .toEqual([{ retry_state: null, audit_next_seq: null }]);
    expect(await db.query('SELECT event_id FROM run_logs')).toEqual([]);
    await db.exec('DROP TRIGGER reject_audit');
    await expect(append(event)).resolves.toMatchObject({ retrySeq: 1, inserted: true });
  });

  it('rolls back a just-inserted event when updating the sequence fails', async () => {
    await db.exec(`CREATE TRIGGER reject_counter BEFORE UPDATE OF audit_next_seq ON flow_retry_requests
      BEGIN SELECT RAISE(ABORT, 'counter write failed'); END`);
    await expect(append(event)).rejects.toThrow('counter write failed');
    expect(await counter()).toBeNull();
    expect(await db.query('SELECT event_id FROM run_logs')).toEqual([]);
  });

  it('serializes concurrent attempts including replay on the same database facade', async () => {
    const events = [event, event, { ...event, eventType: 'retry_claimed', logicalId: 'claim:1' }];
    const results = await Promise.all(events.map(append));
    expect(results.map(r => [r.retrySeq, r.inserted])).toEqual([[1, true], [1, false], [2, true]]);
    expect(await counter()).toBe(3);
  });
});

const request = { audit_next_seq: '2', flow_id: event.flowId, request_id: retryId };

it.each(['mysql', 'zdas'] as const)('locks the request row on %s and propagates unrelated write failures', async dbType => {
  const query = vi.fn<IDatabase['query']>().mockResolvedValueOnce([request]).mockResolvedValueOnce([]);
  const failure = new Error('log insert unavailable');
  const exec = vi.fn<IDatabase['exec']>().mockRejectedValueOnce(failure);
  const tx: IDatabase = { query, exec, dbType, dialect: dialectFor(dbType), transaction: async fn => fn(tx), close: async () => {} };
  await expect(appendRetryAudit(tx, event)).rejects.toBe(failure);
  expect(query.mock.calls).toEqual([
    [expect.stringMatching(/FROM flow_retry_requests .* FOR UPDATE$/), [event.flowId, retryId]],
    [expect.stringMatching(/FROM run_logs .* event_id = \?$/), [event.flowId, retryId, retryAuditEventId(event)]],
  ]);
  expect(exec).toHaveBeenCalledTimes(1);
});

it.each([true, false])('does not advance MySQL sequence on duplicate INSERT after a stale snapshot (found: %s)', async found => {
  const eventId = retryAuditEventId(event);
  const old = { event_id: eventId, retry_seq: '1', retry_epoch: null, event_type: event.eventType,
    event_details_json: '{"a":[{"x":2,"y":false}],"z":"safe"}', node_id: event.nodeId, message: event.message };
  const query = vi.fn<IDatabase['query']>().mockResolvedValueOnce([request]).mockResolvedValueOnce([]).mockResolvedValueOnce(found ? [old] : []);
  const error = Object.assign(new Error('duplicate key'), { code: 'ER_DUP_ENTRY' });
  const exec = vi.fn<IDatabase['exec']>().mockRejectedValueOnce(error);
  const tx: IDatabase = { query, exec, dbType: 'mysql', dialect: dialectFor('mysql'), transaction: async fn => fn(tx), close: async () => {} };
  if (found) await expect(appendRetryAudit(tx, event)).resolves.toEqual({ eventId, retrySeq: 1, inserted: false });
  else await expect(appendRetryAudit(tx, event)).rejects.toBe(error);
  expect(query).toHaveBeenNthCalledWith(3, expect.stringMatching(/FROM run_logs .* FOR UPDATE$/), [event.flowId, retryId, eventId]);
  expect(exec).toHaveBeenCalledTimes(1);
});
