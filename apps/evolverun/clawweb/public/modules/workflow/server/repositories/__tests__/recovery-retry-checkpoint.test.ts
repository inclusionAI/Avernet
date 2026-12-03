import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../flow-run-repository.js';
import { RetryCheckpointInvalid } from '../flow-run-retry-checkpoint.js';
import { FENCED_RETRY_PROTOCOL } from '../recovery-result-save-reservation.js';
import { RECOVERY_RETRY_EVENT, recoveryRetryEventId, type RecoveryRetryAuthorization } from '../run-recovery-retry-admission.js';

const recovery = { requestId: 'request', nodeId: 'node' };
const prior = { workflowId: 'wf', retryEpoch: 2 };
const next = { ...prior, retryEpoch: 3, recoveryRetryRequestId: recovery.requestId, recoveryRetryProtocol: FENCED_RETRY_PROTOCOL };
let raw: Database.Database;
let db: SqliteDatabase;
let repo: FlowRunRepository;
const run = () => raw.prepare('SELECT * FROM flow_runs').get();
const receipts = () => raw.prepare('SELECT * FROM flow_events').all();
const resume = (authorize: RecoveryRetryAuthorization, state = JSON.stringify(next)) =>
  repo.resumeRecoveryRetry('flow', 3, state, recovery, authorize);
const preflight = (authorize: RecoveryRetryAuthorization) =>
  repo.hasRecoveryRetryAuthorization('flow', { epoch: 3, ...recovery }, authorize);
const twoNodeSnapshot = { id: 'wf', nodes: [{ id: 'node', dependsOn: [] }, { id: 'downstream', dependsOn: ['node'] }] };
const nextWithSnapshot = (workflowSnapshot = twoNodeSnapshot) => JSON.stringify({ ...next, workflowSnapshot });
const savedSnapshot = (workflowSnapshot: unknown, embeddedOnly = false) => {
  const state = { ...prior, workflowSnapshot };
  raw.prepare('UPDATE flow_runs SET state_json = ?, params_json = ?')
    .run(embeddedOnly ? null : JSON.stringify(state), JSON.stringify({ _clawmind_state: state }));
};
const executions = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all();
const insertUnmarkedSkipped = (nodeId: string) => raw.prepare(`INSERT INTO node_executions
  VALUES (43, 'flow', 'wf', ?, 'skipped', 1, 1, NULL, 28)`).run(nodeId);

beforeEach(async () => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  repo = new FlowRunRepository(db);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT, status TEXT,
    retry_epoch INTEGER, state_json TEXT, params_json TEXT, result_json TEXT, parent_flow_id TEXT, completed_at INTEGER, gmt_modified INTEGER);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT, workflow_id TEXT, node_id TEXT, status TEXT,
      attempt INTEGER, version INTEGER, system_context_json TEXT, started_at INTEGER);
    CREATE TABLE flow_events (event_id TEXT PRIMARY KEY, flow_id TEXT, workflow_id TEXT, node_id TEXT, event_type TEXT,
      time INTEGER, data_json TEXT, gmt_create INTEGER, gmt_modified INTEGER);`);
  raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, status, retry_epoch, state_json, params_json, completed_at)
    VALUES ('flow', 'wf', 'failed', 2, ?, ?, 30)`).run(JSON.stringify(prior), JSON.stringify({ _clawmind_state: prior }));
  raw.exec(`INSERT INTO node_executions VALUES (42, 'flow', 'wf', 'node', 'failed', 1, 3,
    '{"resultSaveRetryEpoch":2,"resultSaveDispatchToken":"prior-dispatch"}', 25)`);
});
afterEach(async () => { await db.close(); });

it.each([
  { recoveryRetryRequestId: undefined }, { recoveryRetryRequestId: 'Request' }, { recoveryRetryRequestId: ['request'] },
  { recoveryRetryProtocol: undefined }, { recoveryRetryProtocol: 'clawweb-fenced-retry.v2' },
  { recoveryRetryProtocol: FENCED_RETRY_PROTOCOL.toUpperCase() }, { recoveryRetryProtocol: [FENCED_RETRY_PROTOCOL] },
])('rejects disagreement %j before opening a transaction, including on replay', async override => {
  const invalid = JSON.stringify({ ...next, ...override });
  const authorize = vi.fn(async () => true);
  const transaction = vi.spyOn(db, 'transaction');
  const before = run();
  await expect(resume(authorize, invalid)).rejects.toBeInstanceOf(RetryCheckpointInvalid);
  expect(transaction).not.toHaveBeenCalled();
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);

  expect(await resume(authorize)).toBe('resumed');
  const admitted = run();
  const journaled = receipts();
  transaction.mockClear();
  authorize.mockClear();
  await expect(resume(authorize, invalid)).rejects.toBeInstanceOf(RetryCheckpointInvalid);
  expect(transaction).not.toHaveBeenCalled();
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(admitted);
  expect(receipts()).toEqual(journaled);
});

it('rejects a two-node retry with an unmarked skipped descendant at authorization preflight and admission', async () => {
  savedSnapshot(twoNodeSnapshot);
  insertUnmarkedSkipped('downstream');
  const before = run(), history = executions();
  const authorize = vi.fn(async () => true);
  const tx = vi.spyOn(db, 'transaction');
  expect(await preflight(authorize)).toBe(false);
  expect(tx).not.toHaveBeenCalled();
  expect(await resume(authorize, nextWithSnapshot())).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(before);
  expect(executions()).toEqual(history);
  expect(receipts()).toEqual([]);
});

it('admits a two-node retry when the exact descendant has no history, using the saved embedded snapshot', async () => {
  savedSnapshot(twoNodeSnapshot, true);
  const before = run(), history = executions();
  const authorize = vi.fn(async () => true);
  expect(await preflight(authorize)).toBe(true);
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
  expect(await resume(authorize, nextWithSnapshot())).toBe('resumed');
  expect(authorize).toHaveBeenCalledTimes(2);
  expect(run()).toMatchObject({ state_json: nextWithSnapshot(), status: 'running', retry_epoch: 3 });
  expect(executions()).toEqual(history);
  expect(receipts()).toMatchObject([{ node_id: 'node', event_id: recoveryRetryEventId(3, recovery.requestId) }]);
});

it('rechecks descendant history inside the admission transaction after a successful preflight', async () => {
  savedSnapshot(twoNodeSnapshot);
  const authorize = vi.fn(async () => true);
  expect(await preflight(authorize)).toBe(true);
  authorize.mockClear();
  insertUnmarkedSkipped('downstream');
  const before = run(), history = executions();
  expect(await resume(authorize, nextWithSnapshot())).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(before);
  expect(executions()).toEqual(history);
  expect(receipts()).toEqual([]);
});

it('checks transitive descendants irrespective of snapshot order and ignores nodes outside the segment', async () => {
  const snapshot = { ...twoNodeSnapshot, nodes: [{ id: 'tail', dependsOn: ['downstream'] }, ...twoNodeSnapshot.nodes,
    { id: 'unrelated', dependsOn: [] }] };
  savedSnapshot(snapshot);
  insertUnmarkedSkipped('tail');
  const authorize = vi.fn(async () => true);
  expect(await preflight(authorize)).toBe(false);
  expect(await resume(authorize, nextWithSnapshot(snapshot))).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  // Leave inconclusive history outside the retry scope and a marked attempt in it.
  raw.exec(`UPDATE node_executions SET node_id = 'unrelated' WHERE id = 43;
    INSERT INTO node_executions VALUES (44, 'flow', 'wf', 'tail', 'succeeded', 3, 2,
      '{"resultSaveRetryEpoch":1,"resultSaveDispatchToken":"tail-older"}', 27);`);
  const history = executions();
  expect(await preflight(authorize)).toBe(true);
  expect(await resume(authorize, nextWithSnapshot(snapshot))).toBe('resumed');
  expect(executions()).toEqual(history);
});

it('does not let a device retry change, remove or introduce a workflow snapshot', async () => {
  const authorize = vi.fn(async () => true);
  const beforeWithoutSnapshot = run();
  expect(await preflight(authorize)).toBe(true);
  authorize.mockClear();
  expect(await resume(authorize, nextWithSnapshot())).toBe('conflict');
  expect(run()).toEqual(beforeWithoutSnapshot);
  savedSnapshot(twoNodeSnapshot);
  const before = run();
  const edited = { ...twoNodeSnapshot, nodes: twoNodeSnapshot.nodes.slice(0, 1) };
  expect(await resume(authorize, nextWithSnapshot(edited))).toBe('conflict');
  expect(await resume(authorize)).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
});

it.each([null, { ...twoNodeSnapshot, id: 'WF' }, { ...twoNodeSnapshot, nodes: [{ id: 'downstream', dependsOn: [] }] },
  { ...twoNodeSnapshot, nodes: [{ id: 'node', dependsOn: ['missing'] }] }])('does not treat an invalid saved snapshot as absent: %j', async snapshot => {
  savedSnapshot(snapshot);
  const before = run();
  const authorize = vi.fn(async () => true);
  expect(await preflight(authorize)).toBe(false);
  expect(await resume(authorize, JSON.stringify({ ...next, workflowSnapshot: snapshot }))).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
});

it('keeps the legacy checkpoint path independent of the device-only segment guard', async () => {
  savedSnapshot(twoNodeSnapshot);
  insertUnmarkedSkipped('downstream');
  const history = executions();
  expect(await repo.resumeForRetry('flow', 3, JSON.stringify({ ...prior, retryEpoch: 3, workflowSnapshot: twoNodeSnapshot }))).toBe('resumed');
  expect(executions()).toEqual(history);
  expect(receipts()).toEqual([]);
});

it('returns not_admitted only for a verified denial in the transaction, with no write or receipt', async () => {
  const before = run();
  raw.exec(`CREATE TRIGGER no_checkpoint BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(ABORT, 'unexpected checkpoint write'); END;
    CREATE TRIGGER no_receipt BEFORE INSERT ON flow_events BEGIN SELECT RAISE(ABORT, 'unexpected receipt write'); END;`);
  const authorize = vi.fn<RecoveryRetryAuthorization>(async (tx, selector) => {
    expect(tx).not.toBe(db);
    expect(raw.inTransaction).toBe(true);
    expect(selector).toEqual({ flowId: 'flow', epoch: 3, ...recovery });
    return false;
  });
  expect(await resume(authorize)).toBe('not_admitted');
  expect(authorize).toHaveBeenCalledOnce();
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
});

it.each([
  "UPDATE flow_runs SET status = 'succeeded'", 'UPDATE flow_runs SET retry_epoch = 4',
  'UPDATE flow_runs SET completed_at = NULL', "UPDATE flow_runs SET parent_flow_id = 'parent'",
  "UPDATE flow_runs SET state_json = '{\"retryEpoch\":1}'", 'DELETE FROM node_executions',
  `INSERT INTO node_executions VALUES (43, 'flow', 'wf', 'node', 'succeeded', 2, 3,
    '{"resultSaveRetryEpoch":2,"resultSaveDispatchToken":"later-dispatch"}', 27)`,
  `INSERT INTO flow_events (event_id, flow_id, event_type) VALUES ('${recoveryRetryEventId(3, 'other')}', 'flow', '${RECOVERY_RETRY_EVENT}')`,
])('does not claim a definitive denial for ineligible state: %s', async setup => {
  raw.exec(setup);
  const before = run();
  const journaled = receipts();
  expect(await resume(async () => false)).toBe('conflict');
  expect(run()).toEqual(before);
  expect(receipts()).toEqual(journaled);
});

it('keeps a missing run, CAS miss, and failed proof distinct from a definitive grant denial', async () => {
  const before = run();
  const proofError = new Error('receiver proof unavailable');
  await expect(resume(async () => { throw proofError; })).rejects.toBe(proofError);
  raw.exec(`CREATE TRIGGER ignore_cas BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(IGNORE); END;`);
  expect(await resume(async () => true)).toBe('conflict');
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
  raw.exec('DELETE FROM flow_runs');
  const authorize = vi.fn(async () => false);
  expect(await resume(authorize)).toBe('not_found');
  expect(authorize).not.toHaveBeenCalled();
  expect(receipts()).toEqual([]);
});

it('commits the exact checkpoint with its receipt, but a fenced PUT cannot acknowledge a replay', async () => {
  expect(await resume(async () => true)).toBe('resumed');
  expect(run()).toMatchObject({ retry_epoch: 3, completed_at: null, status: 'running', state_json: JSON.stringify(next),
    params_json: JSON.stringify({ _clawmind_state: next }) });
  expect(receipts()).toMatchObject([{ event_id: recoveryRetryEventId(3, recovery.requestId), flow_id: 'flow', workflow_id: 'wf',
    node_id: recovery.nodeId, event_type: RECOVERY_RETRY_EVENT,
    data_json: JSON.stringify({ retryEpoch: 3, requestId: recovery.requestId, priorNodeExecutionId: '42' }) }]);
  const before = run();
  const journaled = receipts();
  raw.exec(`CREATE TRIGGER no_rewrite BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(ABORT, 'replayed checkpoint write'); END;
    CREATE TRIGGER no_new_receipt BEFORE INSERT ON flow_events BEGIN SELECT RAISE(ABORT, 'replayed receipt write'); END;`);
  const authorize = vi.fn(async () => true);
  expect(await resume(authorize)).toBe('conflict');
  expect(await resume(authorize, JSON.stringify({ ...next, checkpoint: 'changed' }))).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(await repo.resumeForRetry('flow', 3, JSON.stringify({ ...prior, retryEpoch: 3 }))).toBe('conflict');
  expect(await repo.hasRecoveryRetryReadback('flow', { epoch: 3, ...recovery })).toBe(true);
  expect(await repo.hasRecoveryRetryReadback('flow', { epoch: 3, ...recovery, requestId: 'other' })).toBe(false);
  expect(run()).toEqual(before);
  expect(receipts()).toEqual(journaled);
});

it('rolls the checkpoint back if the exact admission receipt cannot be written', async () => {
  const before = run();
  raw.exec(`CREATE TRIGGER fail_receipt BEFORE INSERT ON flow_events BEGIN SELECT RAISE(ABORT, 'receipt failed'); END;`);
  await expect(resume(async () => true)).rejects.toThrow('receipt failed');
  expect(run()).toEqual(before);
  expect(receipts()).toEqual([]);
});
