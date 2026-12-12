import Database from 'better-sqlite3';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { SqlRetryAuditIngestion } from '../retry-audit-ingestion.js';
import { retryAuditEventId } from '../retry-audit-repository.js';

const scope = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', producerId: 'db7cb84a-72a4-41cc-924e-aae80f1b2314', engineId: 'bot-a' };
const other = { ...scope, flowId: 'second', retryId: '055324e3-2799-47eb-b554-d72e140dd246' };
const nodeId = 'task';
function observation(producerSeq = 1, scoped = scope, failed = false) {
  const { flowId, retryId, producerId } = scoped;
  const key = { flowId, retryId, eventType: failed ? 'retry_preparation_failed' : 'retry_prepared', logicalId: `prepare:${producerSeq}` };
  return { ...key, producerId, producerSeq, schemaVersion: 1, eventId: retryAuditEventId(key),
    occurredAtMs: 1234, retryEpoch: null, details: failed ? { nodeId, errorCode: 'pack_unavailable' } : { nodeId, durationMs: 44 } };
}
let raw: Database.Database;
let db: SqliteDatabase;
let ledger: SqlAuditedRetryLedger;
let store: SqlRetryAuditIngestion;
const logs = () => raw.prepare('SELECT flow_id, retry_seq, event_type, timestamp, event_details_json FROM run_logs ORDER BY flow_id, retry_seq').all();
const receipts = () => raw.prepare('SELECT producer_seq FROM retry_audit_producer_receipts ORDER BY producer_seq').pluck().all();
const nextSequence = () => raw.prepare('SELECT audit_next_seq FROM flow_retry_requests WHERE request_id=?').pluck().get(scope.retryId);
beforeEach(async () => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  for (const flowId of [scope.flowId, other.flowId]) raw.prepare(`INSERT INTO flow_runs
    (flow_id,workflow_id,status,retry_epoch,started_at,completed_at) VALUES (?,'wf','failed',2,123,456)`).run(flowId);
  ledger = new SqlAuditedRetryLedger(db); store = await SqlRetryAuditIngestion.create(db);
  await ledger.register({ ...scope, nodeId, reason: null });
});
afterEach(() => db.close());

it('binds a producer to one trusted engine without creating bindings for absent or legacy retry requests', async () => {
  await expect(store.ingest(scope, observation())).rejects.toMatchObject({ code: 'producer_not_found' });
  await expect(store.register({ ...scope, flowId: 'FLOW' })).rejects.toMatchObject({ code: 'retry_not_found' });
  await expect(store.register(other)).rejects.toMatchObject({ code: 'retry_not_found' });
  expect(raw.prepare('SELECT count(*) FROM retry_audit_producers').pluck().get()).toBe(0);
  const winner = await Promise.allSettled([store.register(scope), store.register({ ...scope, engineId: 'bot-b' })]);
  expect(winner).toEqual([{ status: 'fulfilled', value: { producerId: scope.producerId, durableThrough: 0 } },
    { status: 'rejected', reason: expect.objectContaining({ code: 'producer_conflict' }) }]);
  await expect(store.ingest({ ...scope, engineId: 'bot-b' }, observation())).rejects.toMatchObject({ code: 'producer_conflict' });
  expect(receipts()).toEqual([]);
});

it('serializes exact delivery, rejects mutated occurrences and gaps, and preserves both sequence scopes', async () => {
  await store.register(scope);
  await ledger.register({ ...other, nodeId, reason: null });
  const one = observation(); const two = observation(2, other, true);
  await expect(store.ingest(other, two)).rejects.toMatchObject({ code: 'sequence_gap' });
  const firstReceipt = { durable: true, producerId: scope.producerId, producerSeq: 1, eventId: one.eventId, durableThrough: 1 };
  expect(await Promise.all([store.ingest(scope, one), store.ingest(scope, { ...one, details: { durationMs: 44, nodeId } })]))
    .toEqual([firstReceipt, firstReceipt]);
  expect(await store.ingest(other, two)).toMatchObject({ durable: true, producerSeq: 2, eventId: two.eventId, durableThrough: 2 });
  expect(await store.ingest(scope, one)).toEqual({ ...firstReceipt, durableThrough: 2 });
  expect(await store.register(other)).toEqual({ producerId: scope.producerId, durableThrough: 2 });
  for (const changed of [{ ...one, occurredAtMs: 999 }, { ...one, details: { nodeId, durationMs: 55 } }])
    await expect(store.ingest(scope, changed)).rejects.toMatchObject({ code: 'event_conflict' });
  await expect(store.ingest(scope, { ...one, producerSeq: 3 })).rejects.toMatchObject({ code: 'event_conflict' });
  expect(receipts()).toEqual([1, 2]);
  expect(logs()).toEqual([
    expect.objectContaining({ flow_id: scope.flowId, retry_seq: 1, event_type: 'retry_received' }),
    { flow_id: scope.flowId, retry_seq: 2, event_type: 'retry_prepared', timestamp: 1234,
      event_details_json: JSON.stringify({ durationMs: 44, logicalId: 'prepare:1', nodeId, producerId: scope.producerId, producerSeq: 1 }) },
    expect.objectContaining({ flow_id: other.flowId, retry_seq: 1, event_type: 'retry_received' }),
    { flow_id: other.flowId, retry_seq: 2, event_type: 'retry_preparation_failed', timestamp: 1234,
      event_details_json: JSON.stringify({ errorCode: 'pack_unavailable', logicalId: 'prepare:2', nodeId, producerId: scope.producerId, producerSeq: 2 }) },
  ]);
  expect(raw.prepare('SELECT status, retry_epoch FROM flow_runs WHERE flow_id = ?').get(scope.flowId)).toEqual({ status: 'failed', retry_epoch: 2 });
});

it('rejects caller-supplied lifecycle outcomes, arbitrary values, malformed or cross-scope evidence', async () => {
  await store.register(scope);
  const one = observation();
  for (const event of [
    { ...one, eventType: 'retry_finished', eventId: retryAuditEventId({ ...one, eventType: 'retry_finished' }) },
    { ...one, eventType: 'retry_driver_started', eventId: retryAuditEventId({ ...one, eventType: 'retry_driver_started' }) },
    { ...one, details: { ...one.details, reason: 'private' } },
    { ...one, details: { ...one.details, nodeId: 'TASK' } },
    { ...one, details: { ...one.details, failureStage: 'prepare' } },
    { ...one, eventId: 'a'.repeat(64) }, { ...one, schemaVersion: 2 }, { ...one, retryEpoch: 2 },
    { ...one, flowId: other.flowId }, { ...one, retryId: other.retryId }, { ...one, producerId: other.retryId },
    { ...observation(1, scope, true), details: {} },
    { ...observation(1, scope, true), details: { errorCode: 'arbitrary_text' } },
  ]) await expect(store.ingest(scope, event)).rejects.toMatchObject({ code: 'invalid_request' });
  expect(receipts()).toEqual([]);
  expect(logs()).toHaveLength(1);
  expect(nextSequence()).toBe(2);
});

it.each([
  ['INSERT ON run_logs'], ['INSERT ON retry_audit_producer_receipts'], ['UPDATE ON retry_audit_producers'],
])('rolls back the evidence, request sequence and ACK after a failing %s', async (clause) => {
  await store.register(scope);
  raw.exec(`CREATE TRIGGER fail_ingest BEFORE ${clause} BEGIN SELECT RAISE(ABORT, 'injected failure'); END;`);
  await expect(store.ingest(scope, observation())).rejects.toThrow('injected failure');
  expect(receipts()).toEqual([]);
  expect(logs()).toHaveLength(1);
  expect(nextSequence()).toBe(2);
  raw.exec('DROP TRIGGER fail_ingest');
  expect(await store.register(scope)).toMatchObject({ durableThrough: 0 });
  await expect(store.ingest(scope, observation())).resolves.toMatchObject({ durable: true, durableThrough: 1 });
  expect(nextSequence()).toBe(3);
});

it('does not attest a receipt when its audit record went missing', async () => {
  await store.register(scope);
  await store.ingest(scope, observation());
  raw.prepare('DELETE FROM run_logs WHERE event_id=?').run(observation().eventId);
  await expect(store.ingest(scope, observation())).rejects.toThrow('receipt without run log');
  expect(nextSequence()).toBe(3);
});

it('does not attest a receipt when the persisted log occurrence or payload was changed', async () => {
  await store.register(scope);
  const original = observation();
  await store.ingest(scope, original);
  raw.prepare('UPDATE run_logs SET timestamp=? WHERE event_id=?').run(999, original.eventId);
  await expect(store.ingest(scope, original)).rejects.toThrow('receipt does not match run log');
  raw.prepare(`UPDATE run_logs SET timestamp=?, event_details_json='{}' WHERE event_id=?`).run(original.occurredAtMs, original.eventId);
  await expect(store.ingest(scope, original)).rejects.toThrow('receipt does not match run log');
  expect(nextSequence()).toBe(3);
});

it('never interprets an empty stored timestamp as zero or attests a row with missing retry order', async () => {
  await store.register(scope);
  const original = { ...observation(), occurredAtMs: 0 };
  await store.ingest(scope, original);
  raw.prepare("UPDATE run_logs SET timestamp='' WHERE event_id=?").run(original.eventId);
  await expect(store.ingest(scope, original)).rejects.toThrow('receipt does not match run log');
  raw.prepare('UPDATE run_logs SET timestamp=0, retry_seq=NULL WHERE event_id=?').run(original.eventId);
  await expect(store.ingest(scope, original)).rejects.toThrow('receipt does not match run log');
});

it('refuses to construct the upload adapter on partial schema', async () => {
  raw.exec('DROP TABLE retry_audit_producer_receipts');
  await expect(SqlRetryAuditIngestion.create(db)).rejects.toThrow('producer schema is not ready');
  expect(raw.prepare('SELECT count(*) FROM retry_audit_producers').pluck().get()).toBe(0);
});

it('does not leave v2 requests that cannot upload because their flow ID is unsupported', async () => {
  raw.prepare('UPDATE flow_runs SET flow_id = ? WHERE flow_id = ?').run('legacy/flow', other.flowId);
  await expect(ledger.register({ ...other, flowId: 'legacy/flow', nodeId, reason: null })).rejects.toMatchObject({ code: 'invalid_request' });
  expect(raw.prepare('SELECT count(*) FROM flow_retry_requests WHERE flow_id = ?').pluck().get('legacy/flow')).toBe(0);
});
