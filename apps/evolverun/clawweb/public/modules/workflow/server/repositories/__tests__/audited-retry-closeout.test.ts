import express from 'express';
import type { Server } from 'node:http';
import { createHash } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import type { AuditedApprovalCardCreate } from '../../contracts/audited-retry-approval.js';
import type { ExecutedRetryOutcome, FinishAuditedRetry } from '../../contracts/audited-retry-closeout.js';
import type { RetryNodeOutcome } from '../../contracts/audited-retry-node.js';
import type { AuditedRetryCloseoutDelivery } from '../../routes/internal/audited-retry.js';
import { createInternalRunsRouter } from '../../routes/internal/runs.js';
import { appendRetryAudit, retryAuditEventId } from '../retry-audit-repository.js';
import { SqlAuditedRetryCloseout } from '../audited-retry-closeout.js';
import { ApprovalCardRepository } from '../approval-card-repository.js';
import { SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { SqlAuditedRetryNodeExecution } from '../audited-retry-node-execution.js';

const retry = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', nodeId: 'target', reason: null };
const owner = { flowId: retry.flowId, retryId: retry.retryId, engineId: 'bot-a', retryEpoch: 1,
  executionToken: '4a1aa778-f0eb-431c-beed-01cb89d02898' };
const claimToken = '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e';
const start = { ...owner, executionId: 'e83ec7bf-fe9e-4e98-ba1a-39d7cfd92c11', nodeId: retry.nodeId,
  attempt: 1, executorType: 'cli-script', inputJson: null };
const next = { ...start, executionId: 'f65ed644-b6e8-4e51-bff2-589407761d2a', attempt: 2 };
const leafDigest = 'a'.repeat(64);
const prepared = { workflowId: 'wf', recoveryRetryRequestId: retry.retryId, recoveryRetryTargetNodeId: retry.nodeId,
  retryEpoch: owner.retryEpoch, currentPhase: 'testing', retryStartedAtMs: Date.now() - 1_000, activeNodes: ['target'],
  workflowPin: { workflowDigest: leafDigest }, workflowSnapshot: { id: 'wf', nodes: [
    { id: 'target', dependsOn: ['upstream'], executor: { type: 'cli-script' } },
    { id: 'downstream', dependsOn: ['upstream'], executor: { type: 'cli-script' } }, // Independent of the retry target.
    { id: 'upstream', dependsOn: [], executor: { type: 'cli-script' } },
  ] },
  nodeStates: { target: { status: 'pending' }, downstream: { status: 'pending' }, upstream: { status: 'succeeded' } } };
const final = { ...prepared, currentPhase: 'done', activeNodes: [], nodeStates: { target: { status: 'succeeded',
  result: { privateValue: 'do not log' } }, downstream: { status: 'skipped' }, upstream: { status: 'succeeded' } } };
const finish: FinishAuditedRetry = { ...owner, executionId: start.executionId, checkpointJson: JSON.stringify(final), outcome: 'succeeded' };
const receipt = { retryId: retry.retryId, retryEpoch: 1, outcome: 'succeeded' };

let raw: Database.Database;
let db: SqliteDatabase;
let ledger: SqlAuditedRetryLedger;
let nodes: SqlAuditedRetryNodeExecution;
let store: SqlAuditedRetryCloseout;
let server: Server | undefined;
beforeEach(async () => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  const predecessor = JSON.stringify({ ...prepared, retryEpoch: 0,
    nodeStates: { ...prepared.nodeStates, target: { status: 'failed' } } });
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,node_count,result_json,
    total_duration_ms,total_token_usage,state_json,params_json) VALUES ('flow','wf','failed',0,123,456,3,'stale failure',999,123,?,?)`)
    .run(predecessor, JSON.stringify({ keep: 7, _clawmind_state: predecessor }));
  ledger = new SqlAuditedRetryLedger(db);
  await ledger.register(retry);
  await ledger.claim({ ...owner, claimToken, leaseMs: 60_000, expectedClaimGeneration: 0 });
  await ledger.admit({ ...owner, claimToken, previousEpoch: 0, definitionDigest: leafDigest, nativeRevision: 'rev1',
    checkpointJson: JSON.stringify(prepared) });
  nodes = new SqlAuditedRetryNodeExecution(db);
  await nodes.grant({ ...owner, claimToken });
  store = new SqlAuditedRetryCloseout(db);
});
afterEach(async () => {
  if (server) {
    const activeServer = server;
    await new Promise<void>(resolve => { activeServer.closeAllConnections(); activeServer.close(() => resolve()); });
    server = undefined;
  }
  await db.close();
});
const run = () => raw.prepare('SELECT * FROM flow_runs WHERE flow_id=?').get(retry.flowId) as Record<string, unknown>;
const request = () => raw.prepare('SELECT * FROM flow_retry_requests WHERE request_id=?').get(retry.retryId);
const events = () => raw.prepare(`SELECT retry_seq, event_type, event_details_json, timestamp FROM run_logs ORDER BY retry_seq`).all() as
  { retry_seq: number; event_type: string; event_details_json: string; timestamp: number }[];
const snapshot = () => ({ run: run(), request: request(), events: events() });
const finishEvents = () => events().filter(e => e.event_type === 'retry_finished');

async function complete(status: RetryNodeOutcome, execution = start) {
  const { nodeExecutionId } = await nodes.registerNode(execution);
  await nodes.authorizeDispatch({ ...execution, nodeExecutionId, expectedVersion: 1 });
  await nodes.completeNode({ ...execution, status, nodeExecutionId, expectedVersion: 1, outputJson: null,
    errorText: status === 'failed' ? 'private node error' : null, durationMs: 7 });
  return nodeExecutionId;
}

it('rolls back audited settlement on a missing ready index and removes the decision on retry', async () => {
  await complete('succeeded');
  raw.exec(`INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,status,created_at,resolved_at)
    VALUES ('flow','prior','wf','1','approved',1,2);
    INSERT INTO approval_ready_index (card_id,resolved_at) VALUES (1,2);
    ALTER TABLE approval_ready_index RENAME TO unavailable_index`);
  const before = snapshot();
  await expect(store.finish(finish)).rejects.toThrow('approval_ready_index');
  expect(snapshot()).toEqual(before);
  raw.exec('ALTER TABLE unavailable_index RENAME TO approval_ready_index');
  await expect(store.finish(finish)).resolves.toMatchObject({ status: 'finished' });
  expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([]);
});

it('settles parent, v2 tombstone and one executed event; concurrent exact requests do not rewrite', async () => {
  const nodeExecutionId = await complete('succeeded');
  expect(await Promise.all([store.finish(finish), store.finish(finish)])).toEqual([
    { status: 'finished', ...receipt }, { status: 'already_finished', ...receipt },
  ]);
  const [e] = finishEvents();
  expect(finishEvents()).toHaveLength(1);
  expect(run()).toMatchObject({ status: 'succeeded', retry_epoch: 1, started_at: 123, completed_at: Math.floor(e.timestamp / 1000),
    total_duration_ms: e.timestamp - prepared.retryStartedAtMs,
    state_json: finish.checkpointJson, current_phase: 'done', total_token_usage: null, succeeded_count: 3, failed_count: 0 });
  expect(JSON.parse(String(run().result_json))).toMatchObject({ status: 'succeeded', flowId: 'flow', phase: 'done' });
  expect(JSON.parse(String(run().params_json))).toEqual({ keep: 7, _clawmind_state: finish.checkpointJson });
  expect(request()).toMatchObject({ status: 'v2_managed', retry_state: 'succeeded', audit_next_seq: e.retry_seq + 1 });
  expect(JSON.parse(e.event_details_json)).toEqual({ retryOutcome: 'succeeded', targetNodeOutcome: 'succeeded', workflowOutcome: 'succeeded',
    executionId: start.executionId, nodeExecutionId, closeoutFingerprint: expect.stringMatching(/^[a-f0-9]{64}$/),
    settlementFingerprint: expect.stringMatching(/^[a-f0-9]{64}$/) });
  expect(e.event_details_json).not.toContain(owner.executionToken);
  expect(e.event_details_json).not.toContain('privateValue');
  const saved = snapshot();
  for (const patch of [{ checkpointJson: JSON.stringify(final, null, 2) }, { outcome: 'failed' as const }, { executionId: next.executionId }]) {
    await expect(store.finish({ ...finish, ...patch })).rejects.toMatchObject({ code: 'execution_conflict' });
  }
  raw.exec(`CREATE TRIGGER forbid_run_update BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(ABORT, 'not replay'); END;
    CREATE TRIGGER forbid_request_update BEFORE UPDATE ON flow_retry_requests BEGIN SELECT RAISE(ABORT, 'not replay'); END;`);
  await expect(store.finish(finish)).resolves.toEqual({ status: 'already_finished', ...receipt });
  expect(snapshot()).toEqual(saved);
});

it.each([
  ['failed', 'skipped'], ['succeeded', 'failed'],
] as const)('records failed retry with target %s and downstream %s after verified execution', async (target, downstream) => {
  await complete(target);
  const checkpointJson = JSON.stringify({ ...final, nodeStates: { ...final.nodeStates, target: { status: target }, downstream: { status: downstream } } });
  const input = { ...finish, outcome: 'failed' as const, checkpointJson };
  await expect(store.finish(input)).resolves.toEqual({ ...receipt, status: 'finished', outcome: 'failed' });
  await expect(store.finish(input)).resolves.toEqual({ ...receipt, status: 'already_finished', outcome: 'failed' });
  expect(run()).toMatchObject({ status: 'failed', state_json: checkpointJson, succeeded_count: 2, failed_count: 1 });
  expect(request()).toMatchObject({ status: 'v2_managed', retry_state: 'failed' });
  expect(finishEvents()).toHaveLength(1);
  expect(JSON.parse(finishEvents()[0].event_details_json)).toMatchObject({ retryOutcome: 'failed', targetNodeOutcome: target, workflowOutcome: 'failed' });
});

it.each([
  ["BEFORE UPDATE OF retry_state ON flow_retry_requests WHEN NEW.retry_state='succeeded'", "SELECT RAISE(ABORT, 'settlement offline');"],
  ["BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_finished'", "SELECT RAISE(ABORT, 'settlement offline');"],
  ["BEFORE UPDATE OF audit_next_seq ON flow_retry_requests", "SELECT RAISE(ABORT, 'settlement offline');"],
  ["AFTER UPDATE OF audit_next_seq ON flow_retry_requests", "UPDATE flow_retry_requests SET audit_next_seq=OLD.audit_next_seq WHERE request_id=NEW.request_id;"],
  ["AFTER UPDATE OF completed_at ON flow_runs WHEN NEW.status='succeeded'", "UPDATE flow_runs SET state_json='{}' WHERE id=NEW.id;"],
  ["AFTER INSERT ON run_logs WHEN NEW.event_type='retry_finished'", "UPDATE run_logs SET event_details_json='{}' WHERE event_id=NEW.event_id;"],
])('rolls back all writes, including sequence, on failed or rewritten persistence: %s', async (trigger, body) => {
  await complete('succeeded');
  const before = snapshot();
  raw.exec(`CREATE TRIGGER fail_settlement ${trigger} BEGIN ${body} END;`);
  await expect(store.finish(finish)).rejects.toThrow(/settlement offline|inconsistent authoritative|did not persist/i);
  expect(snapshot()).toEqual(before);
  raw.exec('DROP TRIGGER fail_settlement');
  await expect(store.finish(finish)).resolves.toMatchObject({ status: 'finished' });
});

it.each([
  `DELETE FROM run_logs WHERE event_type='retry_node_finished'`,
  `UPDATE run_logs SET retry_epoch=2 WHERE event_type='retry_node_finished'`,
  `UPDATE node_executions SET output_json='{}'`,
  `UPDATE node_executions SET workflow_id='other'`,
  `UPDATE flow_runs SET status='cancelled', completed_at=789`,
  `INSERT INTO run_logs (flow_id,level,source,message,timestamp,seq,retry_id,event_type,event_id,retry_seq,event_details_json)
    SELECT flow_id,'info',source,message,timestamp,0,retry_id,'retry_finished',
      'TERMINAL_ID',retry_seq+1,'{}' FROM run_logs WHERE event_type='retry_node_finished'`,
])('does not settle on inconsistent, missing or orphaned evidence: %s', async sql => {
  await complete('succeeded');
  raw.exec(sql.replace('TERMINAL_ID', retryAuditEventId({ ...retry, eventType: 'retry_finished', logicalId: 'finished' })));
  const before = snapshot();
  await expect(store.finish(finish)).rejects.toThrow();
  expect(snapshot()).toEqual(before);
});

it('does not use legacy rows, a running attempt, an older failed attempt or a skipped target as execution proof', async () => {
  raw.exec(`INSERT INTO node_executions (flow_id,workflow_id,node_id,status,attempt,version,started_at,completed_at)
    VALUES ('flow','wf','target','succeeded',99,2,900,901)`);
  const failed = { ...finish, outcome: 'failed' as const, checkpointJson: JSON.stringify({ ...final,
    nodeStates: { ...final.nodeStates, target: { status: 'failed' } } }) };
  await expect(store.finish(finish)).rejects.toMatchObject({ code: 'execution_conflict' });
  await complete('failed');
  await nodes.registerNode(next);
  await expect(store.finish(failed)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.finish({ ...finish, executionId: next.executionId })).rejects.toMatchObject({ code: 'execution_conflict' });
  await complete('skipped', next);
  await expect(store.finish({ ...finish, executionId: next.executionId })).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(finishEvents()).toHaveLength(0);
  expect(run()).toMatchObject({ status: 'running', completed_at: null });
  expect(request()).toMatchObject({ retry_state: 'admitted' });
});

it.each([
  { recoveryEpoch: 2 }, { workflowId: 'WF' }, { recoveryRetryRequestId: next.executionId }, { recoveryRetryTargetNodeId: 'TARGET' },
  { activeNodes: ['downstream'] }, { activeNodes: undefined }, { nodeStates: {} },
  { workflowSnapshot: undefined }, { workflowSnapshot: { nodes: [{ id: 'never-executed' }] } },
  { nodeStates: { ...final.nodeStates, upstream: { status: 'skipped' } } },
  { nodeStates: { target: final.nodeStates.target, upstream: final.nodeStates.upstream, substitute: { status: 'skipped' } } },
  ...['failed', 'cancelled', 'unknown', 'running', 'waiting', 'pending', 'rejected', 'blocked'].map(status => ({
    nodeStates: { ...final.nodeStates, downstream: { status } },
  })),
  { nodeStates: { ...final.nodeStates, target: { status: 'skipped' } } },
])('rejects a checkpoint that does not prove an executed success: %j', async patch => {
  await complete('succeeded');
  const before = snapshot();
  await expect(store.finish({ ...finish, checkpointJson: JSON.stringify({ ...final, ...patch }) }))
    .rejects.toMatchObject({ code: 'checkpoint_conflict' });
  expect(snapshot()).toEqual(before);
});

it('does not settle a failed target while any downstream is still blocked, running or unresolved', async () => {
  await complete('failed');
  const before = snapshot();
  for (const status of ['blocked', 'running', 'waiting', 'unknown', 'cancelled']) {
    const checkpointJson = JSON.stringify({ ...final, nodeStates: { ...final.nodeStates, target: { status: 'failed' }, downstream: { status } } });
    await expect(store.finish({ ...finish, outcome: 'failed', checkpointJson })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  }
  expect(snapshot()).toEqual(before);
});

it('uses the latest succeeded attempt rather than historical failures and can replay after a later audit event', async () => {
  await complete('failed');
  await complete('succeeded', next);
  const input = { ...finish, executionId: next.executionId };
  await expect(store.finish(input)).resolves.toMatchObject({ status: 'finished' });
  expect(run()).toMatchObject({ succeeded_count: 3, failed_count: 0 });
  await db.transaction(tx => appendRetryAudit(tx, { ...retry, eventType: 'retry_prepared', retryEpoch: null,
    logicalId: 'late-preparation', message: 'Retry prepared', details: {}, timestamp: finishEvents()[0].timestamp - 1 }));
  const settled = snapshot();
  await expect(store.finish(input)).resolves.toMatchObject({ status: 'already_finished' });
  expect(snapshot()).toEqual(settled);
});

it('does not acknowledge an old closeout once a later v2 retry advances the parent epoch', async () => {
  await complete('failed');
  const failed = { ...finish, outcome: 'failed' as const, checkpointJson: JSON.stringify({ ...final,
    nodeStates: { ...final.nodeStates, target: { status: 'failed' } } }) };
  await store.finish(failed);
  const later = { ...retry, retryId: next.executionId };
  await expect(ledger.register(later)).resolves.toMatchObject({ status: 'received' });
  const claim = { ...later, engineId: owner.engineId, claimToken };
  await ledger.claim({ ...claim, leaseMs: 60_000, expectedClaimGeneration: 0 });
  await ledger.admit({ ...claim, previousEpoch: 1, nativeRevision: 'rev2', definitionDigest: leafDigest,
    checkpointJson: JSON.stringify({ ...prepared, retryEpoch: 2, recoveryRetryRequestId: later.retryId }) });
  const newer = snapshot();
  await expect(store.finish(failed)).rejects.toMatchObject({ code: 'epoch_conflict' });
  expect(snapshot()).toEqual(newer);
});

it('requires exact path, epoch, authenticated engine and token and rejects cancelled as an outcome', async () => {
  await complete('succeeded');
  const bad: [Partial<FinishAuditedRetry>, string][] = [
    [{ flowId: 'FLOW' }, 'run_not_found'], [{ retryId: next.executionId }, 'retry_not_found'], [{ retryEpoch: 2 }, 'epoch_conflict'],
    [{ engineId: 'bot-A' }, 'stale_execution_owner'], [{ executionToken: claimToken }, 'stale_execution_owner'],
    [{ outcome: 'cancelled' as ExecutedRetryOutcome }, 'invalid_request'],
  ];
  const before = snapshot();
  for (const [patch, code] of bad) await expect(store.finish({ ...finish, ...patch })).rejects.toMatchObject({ code });
  expect(snapshot()).toEqual(before);
  await store.finish(finish);
  const after = snapshot();
  for (const [patch, code] of bad) await expect(store.finish({ ...finish, ...patch })).rejects.toMatchObject({ code });
  expect(snapshot()).toEqual(after);
});

it.each([
  `DELETE FROM run_logs WHERE event_type='retry_finished'`,
  `UPDATE run_logs SET retry_seq=0 WHERE event_type='retry_finished'`,
  `UPDATE run_logs SET timestamp=timestamp+1 WHERE event_type='retry_finished'`,
  `UPDATE flow_retry_requests SET retry_state='failed'`, `UPDATE flow_retry_requests SET status='completed'`,
  `UPDATE flow_retry_requests SET audit_next_seq=1`, `UPDATE flow_retry_requests SET admission_fingerprint='rewritten'`,
  `UPDATE flow_runs SET completed_at=987`, `UPDATE flow_runs SET status='failed'`,
  `UPDATE flow_runs SET state_json='{}'`, `UPDATE flow_runs SET params_json=NULL`, `UPDATE flow_runs SET succeeded_count=7`,
  `DELETE FROM run_logs WHERE event_type='retry_node_finished'`,
])('does not acknowledge an exact replay over inconsistent authoritative persistence: %s', async sql => {
  await complete('succeeded');
  await store.finish(finish);
  raw.exec(sql);
  const before = snapshot();
  await expect(store.finish(finish)).rejects.toThrow();
  expect(snapshot()).toEqual(before);
});

/** Exercise the real ledger/profile/node stores; a checkpoint edit cannot manufacture DAG authority. */
async function dagCloseoutFixture(decision: 'approve' | 'reject' | 'unmatched' | 'failed', options: { blocked?: 'llmEvaluate' | 'sessionKey' | 'resultAlias'; outputs?: boolean } = {}) {
  const reg = { ...retry, flowId: 'dag-flow', retryId: '58d17390-dd4f-4e7d-bb47-4edab5cef550' };
  const scopedOwner = { ...owner, ...reg };
  const grant = { ...scopedOwner, claimToken };
  const target = { ...start, ...scopedOwner, attempt: 4, executorType: 'embedded-agent' };
  const optional = { ...target, nodeId: 'review', executionId: next.executionId, attempt: 1, executorType: 'approval' };
  const pinned = {
    id: 'wf', nodes: [
      { id: 'kept', phase: 'before', dependsOn: [], executor: { type: 'cli-script' } },
      { id: 'target', phase: 'analyze', dependsOn: ['kept'], executor: { type: 'embedded-agent' },
        onResult: { branches: [{ match: { needReview: true }, branchId: 'needs-review',
          ...(options.blocked === 'llmEvaluate' && { llmEvaluate: { condition: 'synthetic' } }) }] } },
      { id: 'review', phase: 'review', dependsOn: ['target'], branchId: 'needs-review', triggerRule: 'all_done',
        executor: { type: 'approval', approvalType: 'HUMAN_CONFIRM', delivery: { private: { primary: 'card-web' } },
          approvers: [{ empId: '777' }], approvalPolicy: 'any', saveAs: {
          'workflowData.review.approved': '{{result.approved}}',
          'workflowData.review.source': '{{result.source}}',
          'workflowData.review.reviewer': '{{result.reviewer}}',
          'workflowData.review.reviewTime': '{{result.reviewTime}}',
          'workflowData.review.comment': '{{result.comment}}',
          'workflowData.review.note': '{{result.note.message}}',
          'workflowData.review.detail': '{{result.detail.reviews[0].decision}}',
          ...(options.blocked === 'sessionKey' && { 'workflowData.session': '{{sessionKey}}' }),
          ...(options.blocked === 'resultAlias' && { 'workflowData.alias': '{{result.detail}}', 'workflowData.alias.approved': '{{result.approved}}' }),
        } } },
    ],
    ...(options.outputs !== false && { outputs: { code: { from: '{{nodeOutput.target.payload.code}}' },
      approved: { from: 'workflowData.review.approved' }, label: { from: 'input={{input.params.name}}' },
      phase: { from: 'currentPhase' }, missing: { from: 'params.missing' } } }),
  };
  const definitionDigest = 'a'.repeat(64);
  const release = { workflowId: 'wf', packId: 'fixture-pack', workflowVersion: 1, deployNumber: 1, tagName: 'deploy/wf/#1' };
  const predecessor = { workflowId: release.workflowId, workflowVersion: release.workflowVersion,
    recoveryEpoch: 0, currentPhase: 'analyze', businessStatus: 'FAILED', activeNodes: [],
    workflowSnapshot: pinned, workflowPin: { ...release, source: 'deploy-history', workflowDigest: 'deploy:1:1' }, executionMode: 'private',
    params: { name: 'original' }, input: { params: { name: 'pinned input' }, files: [] },
    runInitiator: { id: 'synthetic-owner', name: 'Original' }, originSessionKey: 'session-original',
    runtimeTrace: { nested: { token: 'unchanged' } },
    workflowData: { review: { keptKey: 7 }, outputs: { stale: true }, outputWarnings: ['old'] },
    nodeStates: {
      kept: { status: 'succeeded', attempts: 2, result: { nested: { keptValue: 'original' } }, completedAt: 141 },
      target: { status: 'failed', attempts: 3, error: 'earlier error' },
      review: { status: 'pending' },
    },
  };
  const planned = (binding: typeof target, phase: string) => ({ status: 'pending', attempts: binding.attempt,
    executionId: binding.executionId, executor: binding.executorType, phase });
  const admitted = { ...predecessor, recoveryEpoch: 1, recoveryRetryRequestId: reg.retryId, recoveryRetryTargetNodeId: reg.nodeId,
    recoveryRetryScope: { version: 'owner-local-dag-v1', nodeIds: ['target', 'review'] },
    retryStartedAtMs: Date.now() - 1000, businessStatus: 'RUNNING', nodeStates: {
      kept: predecessor.nodeStates.kept, target: planned(target, 'analyze'), review: planned(optional, 'review'),
    },
  };
  const admittedBytes = JSON.stringify(admitted);
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,node_count,state_json,params_json)
    VALUES (?,'wf','failed',0,123,456,3,?,?)`).run(reg.flowId, JSON.stringify(predecessor),
    JSON.stringify({ retained: 'same', _clawmind_state: predecessor }));
  const profile = { forFlow: (id: string) => id === reg.flowId ? { ...release, engineId: owner.engineId, definitionDigest } : undefined,
    resolvePinnedSnapshot: async () => structuredClone(pinned) };
  const dagLedger = new SqlAuditedRetryLedger(db, profile);
  await dagLedger.register(reg);
  await dagLedger.claim({ ...grant, expectedClaimGeneration: 0, leaseMs: 60_000 });
  await dagLedger.admitDag({ ...grant, previousEpoch: 0, definitionDigest, nativeRevision: 'test-revision', checkpointJson: admittedBytes });
  const nodeStore = new SqlAuditedRetryNodeExecution(db, profile);
  await nodeStore.grant(grant);
  const dispatch = async (execution: typeof target) => {
    const { nodeExecutionId } = await nodeStore.registerNode(execution);
    const authorized = { ...execution, nodeExecutionId, expectedVersion: 1 as const };
    await nodeStore.authorizeDispatch(authorized);
    return authorized;
  };
  const dispatchedTarget = await dispatch(target);
  const didReview = decision === 'approve' || decision === 'reject';
  const status = decision === 'failed' ? 'failed' : 'succeeded';
  const targetOutput = { needReview: didReview || status === 'failed', payload: { code: 7, items: [{ ok: true }, null] } };
  const errorText = status === 'failed' ? 'actual execution error' : null;
  await nodeStore.completeNode({ ...dispatchedTarget, status, outputJson: JSON.stringify(targetOutput), errorText, durationMs: 1 });
  const phase = didReview ? 'review' : status === 'succeeded' ? 'analyze' : 'before';
  const settled = { ...structuredClone(admitted), currentPhase: phase, businessStatus: 'INIT',
    nodeStates: { ...admitted.nodeStates, target: { ...admitted.nodeStates.target, status, result: targetOutput, error: errorText,
      matchedBranchId: didReview ? 'needs-review' : null, completedAt: Date.now() },
    review: { ...admitted.nodeStates.review, status: 'skipped' } as Record<string, unknown> },
    workflowData: { review: { keptKey: 7 } as Record<string, unknown>,
      outputs: { code: 7, label: 'input=pinned input', phase } as Record<string, unknown>,
      outputWarnings: [...(!didReview ? ['outputs.approved: source path "workflowData.review.approved" is missing'] : []),
        'outputs.missing: source path "params.missing" is missing'] },
  };
  if (didReview) {
    const approval = await dispatch(optional);
    const providerNamespace = 'synthetic-provider';
    const key = createHash('sha256').update(JSON.stringify(['ar-approval-v1', 'card-web', providerNamespace,
      reg.flowId, reg.retryId, grant.retryEpoch, optional.nodeId, optional.attempt, optional.executionId])).digest('hex');
    const attempt = { ...approval, providerNamespace, correlationKey: `ar-approval-v1:${key}` };
    const payload: AuditedApprovalCardCreate = { workflowTitle: 'Synthetic DAG', approvalType: 'HUMAN_CONFIRM', message: 'Synthetic review',
      cardFields: {}, approvalPolicy: 'any', approverIds: ['777'], approverNames: ['Reviewer'],
      notificationIds: ['777'], notificationNames: ['Reviewer'] };
    await expect(nodeStore.approvalCard(attempt, { ...payload, approverIds: ['999'] })).rejects.toMatchObject({ code: 'execution_conflict' });
    await expect(nodeStore.approvalCard(attempt, { ...payload, approvalPolicy: 'all' })).rejects.toMatchObject({ code: 'execution_conflict' });
    expect(await nodeStore.approvalCard(attempt)).toBeNull();
    const card = await nodeStore.approvalCard(attempt, payload);
    expect(card?.status).toBe('pending');
    const detail = { reviews: [{ decision }] };
    const note = { message: 'Synthetic reviewer note' };
    const comment = JSON.stringify({ detail, note });
    expect(await new ApprovalCardRepository(db).recordAction(card!.cardId, '777', decision, comment)).toMatchObject({ ok: true });
    const resolved = await nodeStore.approvalCard(attempt);
    if (!resolved || resolved.status === 'pending') throw new Error('Fixture approval did not resolve');
    const approved = resolved.status === 'approved';
    const result = { approved, reviewer: resolved.reviewer, reviewTime: new Date(resolved.resolvedAt * 1000).toISOString(),
      source: 'card-web', comment, note, detail };
    await nodeStore.completeNode({ ...approval, status: 'succeeded', outputJson: JSON.stringify(result), errorText: null, durationMs: 1 });
    settled.nodeStates.review = { ...admitted.nodeStates.review, status: 'succeeded', result, error: null, completedAt: Date.now(), matchedBranchId: null };
    settled.workflowData.review = { keptKey: 7, approved, source: 'card-web', reviewer: resolved.reviewer,
      reviewTime: result.reviewTime, comment, note: note.message, detail: decision };
    settled.workflowData.outputs.approved = approved;
  }
  if (options.outputs === false) {
    Reflect.deleteProperty(settled.workflowData, 'outputs');
    Reflect.deleteProperty(settled.workflowData, 'outputWarnings');
  }
  const submit = (checkpoint = settled) => store.finish({ ...scopedOwner, executionId: target.executionId,
    checkpointJson: JSON.stringify(checkpoint), outcome: status });
  const snapshotDag = () => Object.fromEntries(['flow_runs', 'flow_retry_requests', 'node_executions', 'run_logs'].map(table => [table,
    raw.prepare(`SELECT * FROM ${table} WHERE flow_id=? ORDER BY rowid`).all(reg.flowId)]));
  return { reg, admitted, admittedBytes, settled, submit, snapshotDag };
}

it.each(['approve', 'reject'] as const)('DAG closeout proves complete %s results, preserves locked data and renders outputs from evidence', async decision => {
  const { reg, settled, submit, snapshotDag } = await dagCloseoutFixture(decision);
  const unchanged = snapshotDag();
  const mutations: Record<string, (value: typeof settled) => void> = {
    input: v => { v.input.params.name = 'tampered'; },
    attribution: v => { v.runInitiator.id = 'tampered'; },
    session: v => { v.originSessionKey = 'tampered'; },
    retainedRuntime: v => { v.runtimeTrace.nested.token = 'tampered'; },
    keptResult: v => { v.nodeStates.kept.result.nested.keptValue = 'tampered'; },
    keptTimestamp: v => { v.nodeStates.kept.completedAt++; },
    roster: v => { Reflect.deleteProperty(v.nodeStates, 'kept'); },
    manifest: v => { Reflect.deleteProperty(v, 'recoveryRetryScope'); },
    nodeExecution: v => { v.nodeStates.target.executionId = next.executionId; },
    nodeAttempt: v => { v.nodeStates.target.attempts++; },
    nodePhase: v => { v.nodeStates.target.phase = 'tampered'; },
    nestedActualResult: v => { v.nodeStates.target.result.payload.items[0] = { ok: false }; },
    omittedActualResult: v => { Reflect.deleteProperty(v.nodeStates.target, 'result'); },
    extraResultField: v => { Object.assign(v.nodeStates.target.result, { extra: true }); },
    actualError: v => { v.nodeStates.target.error = 'tampered'; },
    actualBranch: v => { v.nodeStates.target.matchedBranchId = null; },
    actualApprovalResult: v => { Object.assign(v.nodeStates.review.result as object, { reviewer: 'tampered' }); },
    saveAs: v => { v.workflowData.review.approved = decision === 'reject'; v.workflowData.outputs.approved = decision === 'reject'; },
    nestedApprovalSaveAs: v => { v.workflowData.review.detail = 'tampered'; },
    retainedWorkflowData: v => { v.workflowData.review.keptKey = 0; },
    output: v => { v.workflowData.outputs.code = -1; },
    forgedPhaseSource: v => { v.currentPhase = 'tampered'; v.workflowData.outputs.phase = 'tampered'; },
    warning: v => { v.workflowData.outputWarnings = []; },
    staleOutput: v => { v.workflowData.outputs.stale = true; },
  };
  for (const [label, mutate] of Object.entries(mutations)) {
    const payload = structuredClone(settled);
    mutate(payload);
    await expect(submit(payload), label).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(snapshotDag(), label).toEqual(unchanged);
  }
  await expect(submit()).resolves.toMatchObject({ status: 'finished', outcome: 'succeeded' });
  const saved = raw.prepare('SELECT state_json, params_json FROM flow_runs WHERE flow_id=?').get(reg.flowId) as { state_json: string; params_json: string };
  expect(JSON.parse(saved.state_json)).toEqual(settled);
  expect(JSON.parse(saved.params_json)).toEqual({ retained: 'same', _clawmind_state: settled });
  const complete = snapshotDag();
  await expect(submit()).resolves.toMatchObject({ status: 'already_finished' });
  expect(snapshotDag()).toEqual(complete);
});

it.each(['unmatched', 'failed'] as const)('DAG closeout proves the %s branch skip without fabricating a node result', async decision => {
  const { reg, settled, submit, snapshotDag } = await dagCloseoutFixture(decision);
  const unchanged = snapshotDag();
  const fabricatedResult = structuredClone(settled);
  fabricatedResult.nodeStates.review.result = { approved: true };
  await expect(submit(fabricatedResult)).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  if (decision === 'failed') {
    const badError = structuredClone(settled);
    badError.nodeStates.target.error = 'not the recorded error';
    await expect(submit(badError)).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  }
  expect(snapshotDag()).toEqual(unchanged);
  await expect(submit()).resolves.toMatchObject({ status: 'finished' });
  await expect(submit()).resolves.toMatchObject({ status: 'already_finished' });
  expect(raw.prepare('SELECT event_type FROM run_logs WHERE flow_id=? ORDER BY retry_seq').pluck().all(reg.flowId).slice(-3))
    .toEqual(['retry_node_finished', 'retry_node_skipped', 'retry_finished']);
  expect(raw.prepare('SELECT COUNT(*) FROM node_executions WHERE flow_id=?').pluck().get(reg.flowId)).toBe(1);
});

it('DAG closeout rejects modified locked admission bytes, even with an equal mirror and matching submitted input', async () => {
  const { reg, admitted, admittedBytes, settled, submit, snapshotDag } = await dagCloseoutFixture('unmatched');
  const originalMirror = raw.prepare('SELECT params_json FROM flow_runs WHERE flow_id=?').pluck().get(reg.flowId);
  const save = raw.prepare('UPDATE flow_runs SET state_json=?,params_json=? WHERE flow_id=?');
  const rewritten = { ...admitted, input: { ...admitted.input, params: { name: 'copied into both checkpoints' } } };
  for (const [bytes, mirror, payload] of [
    [admittedBytes + ' ', originalMirror, settled],
    [JSON.stringify(rewritten), JSON.stringify({ retained: 'same', _clawmind_state: rewritten }), { ...settled, input: rewritten.input }],
  ] as const) {
    save.run(bytes, mirror, reg.flowId);
    const before = snapshotDag();
    await expect(submit(payload)).rejects.toMatchObject({ code: 'execution_conflict' });
    expect(snapshotDag()).toEqual(before);
  }
  save.run(admittedBytes, originalMirror, reg.flowId);
  await expect(submit()).resolves.toMatchObject({ status: 'finished' });
});

it.each(['llmEvaluate', 'sessionKey', 'resultAlias'] as const)('the pinned DAG rejects %s before admission or dispatch', async blocked => {
  await expect(dagCloseoutFixture('approve', { blocked })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  expect(raw.prepare("SELECT status, retry_epoch FROM flow_runs WHERE flow_id='dag-flow'").get())
    .toEqual({ status: 'failed', retry_epoch: 0 });
  expect(raw.prepare("SELECT COUNT(*) FROM node_executions WHERE flow_id='dag-flow'").pluck().get()).toBe(0);
  expect(raw.prepare("SELECT event_type FROM run_logs WHERE flow_id='dag-flow' ORDER BY retry_seq").pluck().all())
    .toEqual(['retry_received', 'retry_claimed', 'retry_admission_failed', 'retry_finished']);
});

it('DAG closeout cannot claim an arbitrary phase or business status even without workflow outputs', async () => {
  const { settled, submit, snapshotDag } = await dagCloseoutFixture('unmatched', { outputs: false });
  const unchanged = snapshotDag();
  for (const patch of [{ currentPhase: 'never-ran' }, { businessStatus: 'never-observed' }]) {
    await expect(submit({ ...settled, ...patch })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(snapshotDag()).toEqual(unchanged);
  }
  await expect(submit()).resolves.toMatchObject({ status: 'finished' });
});

it('DAG finish rolls back if terminal audit append rewrites a verified completion or its admission proof', async () => {
  const { reg, submit, snapshotDag } = await dagCloseoutFixture('unmatched');
  const unchanged = snapshotDag();
  for (const damage of [
    `UPDATE node_executions SET output_json='{}' WHERE flow_id=NEW.flow_id AND node_id='target'`,
    `UPDATE run_logs SET event_details_json='{}' WHERE flow_id=NEW.flow_id AND event_type='retry_preparation_confirmed'`,
  ]) {
    raw.exec(`CREATE TRIGGER damage_after_dag_finish AFTER INSERT ON run_logs
      WHEN NEW.event_type='retry_finished' BEGIN ${damage}; END;`);
    await expect(submit()).rejects.toThrow();
    expect(snapshotDag()).toEqual(unchanged);
    raw.exec('DROP TRIGGER damage_after_dag_finish');
  }
  await expect(submit()).resolves.toMatchObject({ status: 'finished' });
  expect(raw.prepare("SELECT COUNT(*) FROM run_logs WHERE event_type='retry_finished' AND flow_id=?").pluck().get(reg.flowId)).toBe(1);
});

it('a leaf owner cannot inject DAG scope in the submitted final checkpoint', async () => {
  await complete('succeeded');
  const unchanged = snapshot();
  await expect(store.finish({ ...finish, checkpointJson: JSON.stringify({ ...final,
    recoveryRetryScope: { version: 'owner-local-dag-v1', nodeIds: ['target', 'downstream'] },
  }) })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  expect(snapshot()).toEqual(unchanged);
  await expect(store.finish(finish)).resolves.toMatchObject({ status: 'finished' });
});

const path = `/runs/${retry.flowId}/retry-registrations/${retry.retryId}/finish`;
const { retryEpoch, executionToken: proof } = owner;
const envelope = { type: 'audited-retry.finish.v2', retry_epoch: retryEpoch, execution_token: proof,
  execution_id: start.executionId, state_json: finish.checkpointJson, outcome: finish.outcome };
async function listen(delivery?: AuditedRetryCloseoutDelivery) {
  const app = express();
  app.use(express.json());
  app.use('/runs', createInternalRunsRouter(null, null, undefined, {}, undefined, undefined, undefined, undefined, delivery));
  const http = await new Promise<Server>(resolve => { const s = app.listen(0, '127.0.0.1', () => resolve(s)); });
  server = http;
  return async (body: unknown) => {
    const response = await fetch(`http://127.0.0.1:${(http.address() as { port: number }).port}${path}`, {
      method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
    });
    return { status: response.status, headers: response.headers, body: await response.json() };
  };
}

it('keeps finish unavailable without explicit injection', async () => {
  const http = await listen();
  expect(await http(envelope)).toMatchObject({ status: 503, body: { success: false, code: 'audited_retry_unavailable' } });
});

it('uses independent auth and the exact wire envelope, then returns only the scoped receipt', async () => {
  await complete('succeeded');
  const authorize = vi.fn<AuditedRetryCloseoutDelivery['authorize']>()
    .mockResolvedValueOnce(null).mockResolvedValue({ engineId: owner.engineId });
  const write = vi.fn(store.finish.bind(store));
  const http = await listen({ authorize, store: { finish: write, abort: store.abort.bind(store) } });
  expect(await http(envelope)).toMatchObject({ status: 404 });
  expect(authorize).toHaveBeenLastCalledWith(expect.anything(), { flowId: retry.flowId, retryId: retry.retryId }, 'finish');
  for (const patch of [{ engineId: 'forged' }, { claim_token: claimToken }, { type: 'audited-retry.finish.v1' },
    { retry_epoch: 0 }, { execution_id: 1 }, { execution_id: undefined }, { state_json: {} }, { outcome: 'cancelled' }]) {
    expect(await http({ ...envelope, ...patch })).toMatchObject({ status: 400, body: { success: false, code: 'invalid_request' } });
  }
  expect(write).not.toHaveBeenCalled();
  const accepted = await http(envelope);
  expect(accepted.headers.get('cache-control')).toBe('no-store');
  expect(accepted.body).toEqual({ success: true, data: { status: 'finished', ...receipt } });
  expect(write).toHaveBeenCalledWith(finish);
  expect(await http(envelope)).toMatchObject({ status: 200, body: { success: true, data: { status: 'already_finished', ...receipt } } });
  expect(await http({ ...envelope, state_json: '{}' })).toMatchObject({ status: 409 });
});
