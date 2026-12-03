import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { NodeExecutionRepository, LegacyNodeWriteConflict } from '../node-execution-repository.js';
import { FlowRunRepository } from '../flow-run-repository.js';
import { FENCED_RETRY_PROTOCOL } from '../recovery-result-save-reservation.js';
import { FlowRetryRequestRepository, RetryRequestManagedElsewhereError } from '../flow-retry-request-repository.js';
import { resultSaveFailureId, readResultSaveFailure, RESULT_SAVE_FAILURE_REASON } from '../result-save-failure-marker.js';

const a = { nodeId: 'a', attempt: 1, dispatchToken: 'e8370104-8583-456b-b2bd-b3b4fa206382' };
const b = { nodeId: 'b', attempt: 2, dispatchToken: 'ba2098bb-9175-4268-9bed-8bf1fb2f907f' };
const c = { nodeId: 'c', attempt: 1, dispatchToken: 'ba2098bb-9175-4268-9bed-8bf1fb2f906f' };
const base = { flowId: 'flow', workflowId: 'wf', retryEpoch: 2, executorType: 'agent' };
const request = { ...base, ...a, targets: [b, a] };
const native = { workflowId: 'wf', recoveryEpoch: 2, activeNodes: [], nodeStates: Object.fromEntries([a, b].map(t => [t.nodeId,
  { status: 'failed', attempts: t.attempt, executionId: 'native-id', waitKind: 'recovery-result-save', error: RESULT_SAVE_FAILURE_REASON }])) };
let raw: Database.Database;
let db: SqliteDatabase;
let repo: NodeExecutionRepository;
let runs: FlowRunRepository;
const rows = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all() as Record<string, unknown>[];
const parent = () => raw.prepare('SELECT * FROM flow_runs').get() as Record<string, unknown>;

beforeEach(async () => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw); repo = new NodeExecutionRepository(db); runs = new FlowRunRepository(db);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT, status TEXT, retry_epoch INTEGER,
    completed_at INTEGER, result_json TEXT, state_json TEXT, params_json TEXT, gmt_modified INTEGER, failed_count INTEGER,
    started_at INTEGER, input_json TEXT, current_phase TEXT, total_duration_ms INTEGER, total_token_usage INTEGER, succeeded_count INTEGER);
    CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, node_id TEXT COLLATE NOCASE,
      workflow_id TEXT, attempt INTEGER, status TEXT, version INTEGER, completed_at INTEGER, error_text TEXT, system_context_json TEXT,
      input_json TEXT, output_json TEXT, token_usage_json TEXT, duration_ms INTEGER, executor_type TEXT, node_title TEXT,
      progress_message TEXT, session_key TEXT, session_id TEXT, embedded_session_key TEXT, resolved_prompt TEXT, started_at INTEGER,
      gmt_create INTEGER, gmt_modified INTEGER);
    INSERT INTO flow_runs VALUES ('flow', 'wf', 'running', 2, NULL, NULL, '{}', '{"keep":7,"_clawmind_state":{}}', 1, 3,
      1, NULL, NULL, NULL, NULL, 0);`);
  for (const target of [a,b,c]) expect(await repo.registerResultSaveDispatch({ ...base, ...target, systemContext: { preserve: true } })).toBe('applied');
  raw.exec(`UPDATE node_executions SET output_json = '{"preserved":true}', token_usage_json = '{"total":42}', duration_ms = 59`);
});
afterEach(async () => { await db.close(); });

it('atomically fails the exact sibling roster and parent, preserving data and native mirror; stale replays cannot rewrite', async () => {
  const before = rows(); const prior = parent();
  const stateJson = JSON.stringify(native);
  expect(await repo.failResultSave({ ...request, stateJson })).toBe('applied');
  const after = rows(); const final = parent();
  expect(after).toEqual([ ...before.slice(0, 2).map(row => ({ ...row, status: 'failed', error_text: RESULT_SAVE_FAILURE_REASON,
    version: 2, completed_at: final.completed_at, gmt_modified: expect.any(Number) })), before[2] ]);
  expect(final).toEqual({ ...prior, status: 'failed', completed_at: expect.any(Number), gmt_modified: expect.any(Number), failed_count: 5,
    state_json: stateJson, params_json: JSON.stringify({ keep: 7, _clawmind_state: native }),
    result_json: JSON.stringify({ reason: 'result_save_failed', resultSaveUnconfirmed: true, error: RESULT_SAVE_FAILURE_REASON, retryEpoch: 2,
      failureId: resultSaveFailureId('flow', 2, [b,a]), attempts: [a,b] }) });
  raw.exec("CREATE TRIGGER no_rewrite_parent BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(ABORT, 'rewrite'); END; CREATE TRIGGER no_rewrite_node BEFORE UPDATE ON node_executions BEGIN SELECT RAISE(ABORT, 'rewrite'); END;");
  expect(await repo.failResultSave({ ...base, ...b, targets: [a,b], stateJson })).toBe('already_applied');
  expect(await repo.failResultSave({ ...base, ...a })).toBe('conflict');
  expect(await repo.failResultSave({ ...request, targets: [a,b,c] })).toBe('conflict');
  expect(await repo.failResultSave({ ...request, stateJson: JSON.stringify({ ...native, changed: true }) })).toBe('conflict');
  expect(rows()).toEqual(after); expect(parent()).toEqual(final);
});

it('commits failure when optional native mirror is omitted; blocks ordinary retry and writers from reopening it', async () => {
  expect(await repo.failResultSave(request)).toBe('applied');
  const before = rows(); const prior = parent();
  expect(prior.state_json).toBe('{}');
  expect(await repo.failResultSave(request)).toBe('already_applied');
  expect(await runs.resumeForRetry('flow', 3)).toBe('conflict');
  expect(await runs.resumeForRetry('flow', 3, JSON.stringify({ workflowId: 'wf', recoveryEpoch: 3 }))).toBe('conflict');
  expect(await runs.resumeRecoveryRetry('flow', 3, JSON.stringify({ workflowId: 'wf', recoveryEpoch: 3,
    recoveryRetryRequestId: 'retry', recoveryRetryProtocol: FENCED_RETRY_PROTOCOL }),
  { requestId: 'retry', nodeId: 'a' }, async () => true)).toBe('conflict');
  expect(await runs.updateStatus('flow', 'running', 2)).toBe(false);
  expect(await runs.updateCompletion('flow', { status: 'succeeded', completedAt: 5, retryEpoch: 2 })).toBe(false);
  expect(await runs.abort('flow', 'late cancel', 2)).toBe(false);
  expect(await repo.registerResultSaveDispatch({ ...base, ...c })).toBe('conflict');
  const completion = { status: 'succeeded', completedAt: 5, systemContextJson: JSON.stringify({ resultSaveDispatchToken: a.dispatchToken, resultSaveRetryEpoch: 2 }) };
  await expect(repo.updateCompletionByFlowNode('flow', 'a', 1, completion)).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  await expect(repo.insert({ ...base, ...c, status: 'running', startedAt: 5 })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  await expect(repo.reconcileStaleRunning('flow', 'failed', undefined, 2)).rejects.toThrow('reconciliation conflict');
  // Mailbox registration refuses even before needing the remaining mailbox schema.
  await expect(new FlowRetryRequestRepository(db).create({ flowId: 'flow', requestId: 'retry' })).rejects.toBeInstanceOf(RetryRequestManagedElsewhereError);
  expect(rows()).toEqual(before); expect(parent()).toEqual(prior);
});

it.each([
  "UPDATE flow_runs SET status = 'cancelled', completed_at = 5", "UPDATE flow_runs SET status = 'succeeded', completed_at = 5",
  "UPDATE flow_runs SET status = 'failed', completed_at = 5, result_json = '{}';", 'UPDATE flow_runs SET retry_epoch = 3',
  "UPDATE node_executions SET status='succeeded', completed_at=5 WHERE node_id='b'", "UPDATE node_executions SET system_context_json = '{}' WHERE node_id='b'",
  "UPDATE node_executions SET system_context_json = '{\"resultSaveRetryEpoch\":1}' WHERE node_id='b'",
  "INSERT INTO flow_retry_requests VALUES ('flow','v2_managed')",
])('refuses the entire sibling batch after %s', async sql => {
  raw.exec(sql); const before = rows(); const prior = parent();
  expect(await repo.failResultSave(request)).toBe('conflict');
  expect(rows()).toEqual(before); expect(parent()).toEqual(prior);
});

it('does not partially apply if a sibling is missing or token is wrong, or if the native mirror is inconsistent', async () => {
  const before = rows(); const prior = parent();
  expect(await repo.failResultSave({ ...request, targets: [a, { ...b, nodeId: 'missing' }] })).toBe('not_found');
  expect(await repo.failResultSave({ ...request, targets: [a, { ...b, dispatchToken: a.dispatchToken }] })).toBe('conflict');
  expect(await repo.failResultSave({ ...request, stateJson: JSON.stringify({ ...native, recoveryEpoch: 3 }) })).toBe('conflict');
  expect(rows()).toEqual(before); expect(parent()).toEqual(prior);
});

it.each(['node', 'parent'])('rolls back every mutation if a %s CAS writes zero rows', async where => {
  raw.exec(where === 'node' ? "CREATE TRIGGER fail_update BEFORE UPDATE ON node_executions WHEN OLD.node_id='b' BEGIN SELECT RAISE(IGNORE); END;"
    : "CREATE TRIGGER fail_update BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(IGNORE); END;");
  const before = rows(); const prior = parent();
  expect(await repo.failResultSave(request)).toBe('conflict');
  expect(rows()).toEqual(before); expect(parent()).toEqual(prior);
});

it('serializes racing exact replays; old block can be upgraded once to failure', async () => {
  expect(await repo.blockResultSave({ ...base, ...a })).toBe('applied');
  expect(await Promise.all([repo.failResultSave(request), repo.failResultSave(request)])).toEqual(['applied','already_applied']);
  expect(rows()[0]).toMatchObject({ status: 'failed', version: 3 });
  expect(parent().failed_count).toBe(5);
});

const businessPayload = { reason: 'result_save_failed', retryEpoch: 2, failureId: 'a'.repeat(64) };
it.each([businessPayload, { ...businessPayload, resultSaveUnconfirmed: false },
  { ...businessPayload, resultSaveUnconfirmed: true, failureId: 'invalid' },
  { ...businessPayload, resultSaveUnconfirmed: true, failureId: `${'a'.repeat(64)}\n` },
  { ...businessPayload, resultSaveUnconfirmed: true, retryEpoch: -1 },
  { ...businessPayload, resultSaveUnconfirmed: true, retryEpoch: '2' },
])('does not mistake legacy business result %j for the durable marker', async payload => {
  expect(readResultSaveFailure(JSON.stringify(payload))).toBeUndefined();
  raw.prepare("UPDATE flow_runs SET status='failed', completed_at=5, result_json=?").run(JSON.stringify(payload));
  expect(await runs.resumeForRetry('flow', 3)).toBe('resumed');
  expect(parent()).toMatchObject({ status: 'running', retry_epoch: 3 });
});

it.each([1, 2, 3, null, '1'])('only ignores higher attempts with explicit strictly older epoch (%j)', async epoch => {
  raw.prepare("INSERT INTO node_executions (flow_id,node_id,workflow_id,attempt,status,version,system_context_json) VALUES ('flow','a','wf',9,'failed',1,?)")
    .run(JSON.stringify(epoch === null ? {} : { resultSaveRetryEpoch: epoch }));
  const before = rows(); const prior = parent();
  expect(await repo.failResultSave(request)).toBe(epoch === 1 ? 'applied' : 'conflict');
  if (epoch === 1) expect(rows().at(-1)).toEqual(before.at(-1));
  else { expect(rows()).toEqual(before); expect(parent()).toEqual(prior); }
});

it.each(['canonical','embedded','incoming'])('never overwrites or authors authoritative fanout checkpoint data (%s)', async source => {
  const authority = { subworkflowFanouts: { old: { groupExecutionId: 'keep' } }, _fanoutRevision: 9 };
  if (source === 'canonical') raw.prepare('UPDATE flow_runs SET state_json=?').run(JSON.stringify(authority));
  if (source === 'embedded') raw.prepare('UPDATE flow_runs SET params_json=?').run(JSON.stringify({ _clawmind_state: authority }));
  const before = parent();
  const stateJson = JSON.stringify(source === 'incoming' ? { ...native, ...authority } : native);
  expect(await repo.failResultSave({ ...request, stateJson })).toBe('applied');
  expect(parent()).toMatchObject({ status: 'failed', state_json: before.state_json, params_json: before.params_json });
  expect(await repo.failResultSave({ ...request, stateJson })).toBe('already_applied');
});
