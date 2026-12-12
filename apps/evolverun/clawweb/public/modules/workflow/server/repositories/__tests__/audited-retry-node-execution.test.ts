import { createHash } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { NodeExecutionRepository } from '../node-execution-repository.js';
import { SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { SqlAuditedRetryNodeExecution } from '../audited-retry-node-execution.js';
import { appendRetryAudit } from '../retry-audit-repository.js';

const retry = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', nodeId: 'target', reason: null };
const owner = { ...retry, engineId: 'bot-a', retryEpoch: 1, executionToken: '4a1aa778-f0eb-431c-beed-01cb89d02898' };
const claimToken = '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e';
const start = { ...owner, executionId: 'e83ec7bf-fe9e-4e98-ba1a-39d7cfd92c11', attempt: 7, executorType: 'cli-script', inputJson: '{"i":1}' };
const definitionDigest = 'a'.repeat(64);
const leaf = { workflowId: 'wf', workflowPin: { workflowDigest: definitionDigest }, workflowSnapshot: {
  id: 'wf', nodes: [{ id: 'target', dependsOn: [], executor: { type: 'cli-script' } }],
} };
const next = { ...start, executionId: 'f65ed644-b6e8-4e51-bff2-589407761d2a', attempt: 8 };
const failure = (nodeExecutionId: number) => ({ ...start, nodeExecutionId, expectedVersion: 1, status: 'failed' as const,
  outputJson: null, errorText: 'private error', durationMs: 10 });
const grant = { ...owner, claimToken };
const dispatch = (nodeExecutionId: number, execution = start) => ({ ...execution, nodeExecutionId, expectedVersion: 1 as const });
let db: SqliteDatabase;
let raw: Database.Database;
let store: SqlAuditedRetryNodeExecution;
beforeEach(async () => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,state_json) VALUES ('flow','wf','failed',0,123,456,?)`)
    .run(JSON.stringify({ ...leaf, nodeStates: { target: { status: 'failed' } } }));
  const ledger = new SqlAuditedRetryLedger(db);
  await ledger.register(retry);
  await ledger.claim({ ...grant, leaseMs: 60_000, expectedClaimGeneration: 0 });
  await ledger.admit({ ...grant, previousEpoch: 0, definitionDigest, nativeRevision: 'rev1', checkpointJson:
    JSON.stringify({ ...leaf, retryEpoch: 1, recoveryRetryRequestId: retry.retryId, recoveryRetryTargetNodeId: retry.nodeId,
      nodeStates: { target: { status: 'pending' } } }) });
  store = new SqlAuditedRetryNodeExecution(db);
});
afterEach(async () => { await db?.close(); });
const audit = () => raw.prepare('SELECT retry_seq, event_type, event_details_json, timestamp FROM run_logs ORDER BY retry_seq').all() as
  { retry_seq: number; event_type: string; event_details_json: string; timestamp: number }[];
const countNodes = () => raw.prepare('SELECT COUNT(*) FROM node_executions').pluck().get();

it('registers only the admitted cli-script leaf, without writing evidence for a foreign node or executor', async () => {
  await store.grant(grant);
  const before = audit();
  for (const patch of [{ nodeId: 'other' }, { executorType: null }, { executorType: 'embedded-agent' }, { executorType: 'approval' }]) {
    await expect(store.registerNode({ ...start, ...patch })).rejects.toMatchObject({ code: 'execution_conflict' });
  }
  expect(countNodes()).toBe(0);
  expect(audit()).toEqual(before);
  await expect(store.registerNode(start)).resolves.toMatchObject({ status: 'registered' });
});

it('does not newly authorize an unsupported leaf row staged by an older v2 writer', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  // Model the older registration with its internally consistent digest and audit.
  const unsupported = 'embedded-agent';
  raw.prepare('UPDATE node_executions SET executor_type=? WHERE id=?').run(unsupported, nodeExecutionId);
  const registration = createHash('sha256').update(JSON.stringify([start.nodeId, start.attempt, unsupported, start.inputJson])).digest('hex');
  raw.prepare('UPDATE audited_retry_node_executions SET registration_digest=? WHERE execution_id=?').run(registration, start.executionId);
  const before = audit();
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(audit()).toEqual(before);
});

it('binds exactly one grant and does not depend on the preparation clock after binding', async () => {
  const neverGranted = { ...start };
  await expect(store.registerNode(neverGranted)).rejects.toMatchObject({ code: 'stale_execution_owner' });
  const simultaneous = await Promise.allSettled([store.grant(grant), store.grant({ ...grant, executionToken: next.executionId })]);
  expect(simultaneous).toEqual([
    { status: 'fulfilled', value: { status: 'granted', retryId: retry.retryId, retryEpoch: 1 } },
    { status: 'rejected', reason: expect.objectContaining({ code: 'stale_execution_owner' }) },
  ]);
  raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
  await expect(store.grant(grant)).resolves.toMatchObject({ status: 'already_granted' });
  await expect(store.registerNode(start)).resolves.toMatchObject({ status: 'registered', version: 1 });
  expect(audit().filter(e => e.event_type === 'retry_execution_granted')).toHaveLength(1);
  expect(JSON.stringify(audit())).not.toContain(grant.executionToken);
  expect(JSON.stringify(audit())).not.toContain(claimToken);
});

it('allows the same admitted claimant to bind after preparation expiry without permitting a different owner', async () => {
  raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
  await expect(store.grant({ ...grant, claimToken: next.executionId })).rejects.toMatchObject({ code: 'stale_execution_owner' });
  await expect(store.grant({ ...grant, engineId: 'bot-b' })).rejects.toMatchObject({ code: 'stale_execution_owner' });
  expect(audit().map(row => row.event_type)).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted']);
  await expect(store.grant(grant)).resolves.toMatchObject({ status: 'granted' });
  expect(countNodes()).toBe(0);
});

it('serializes competing starts, permits a higher attempt after failed completion, and never appends another finish on replay', async () => {
  await store.grant(grant);
  const results = await Promise.allSettled([store.registerNode(start), store.registerNode({ ...next, attempt: start.attempt })]);
  expect(results[0]).toMatchObject({ status: 'fulfilled', value: { status: 'registered' } });
  expect(results[1]).toMatchObject({ status: 'rejected', reason: { code: 'execution_conflict' } });
  const registered = await store.registerNode(start);
  expect(registered.status).toBe('already_registered');
  expect(countNodes()).toBe(1);
  await expect(store.registerNode(next)).rejects.toMatchObject({ code: 'execution_conflict' });
  const failed = failure(registered.nodeExecutionId);
  await expect(store.completeNode(failed)).rejects.toMatchObject({ code: 'execution_conflict' });
  await store.authorizeDispatch(dispatch(registered.nodeExecutionId));
  await expect(store.completeNode(failed)).resolves.toMatchObject({ status: 'completed', outcome: 'failed', version: 2 });
  await expect(store.completeNode({ ...failed, errorText: 'not the original error' })).rejects.toMatchObject({ code: 'execution_conflict' });
  const registeredNext = await store.registerNode(next);
  expect(registeredNext.nodeExecutionId).not.toBe(registered.nodeExecutionId);
  await expect(store.completeNode(failed)).resolves.toMatchObject({ status: 'already_completed', outcome: 'failed', version: 2 });
  await expect(store.registerNode(start)).resolves.toEqual(registered);
  expect(countNodes()).toBe(2);
  expect(audit().map(row => row.event_type)).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted',
    'retry_execution_granted', 'retry_node_registered', 'retry_dispatch_authorized', 'retry_node_finished', 'retry_node_registered']);
  expect(JSON.stringify(audit())).not.toContain('private error');
  await store.authorizeDispatch(dispatch(registeredNext.nodeExecutionId, next));
  await expect(store.completeNode({ ...next, nodeExecutionId: registeredNext.nodeExecutionId, expectedVersion: 1, status: 'succeeded',
    outputJson: '{"privateResult":true}', errorText: null, durationMs: null })).resolves.toMatchObject({ outcome: 'succeeded' });
  expect(JSON.stringify(audit())).not.toContain('privateResult');
  await expect(store.registerNode({ ...start, attempt: 9, executionId: 'be7aee04-3fa8-4f6e-83b4-1d44ec97473e' }))
    .rejects.toMatchObject({ code: 'execution_conflict' });
});

it('rolls back the grant on its audit failure and refuses to create a new owner over orphaned grant evidence', async () => {
  const before = audit();
  raw.exec(`CREATE TRIGGER fail_grant_audit BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_execution_granted'
      BEGIN SELECT RAISE(ABORT, 'audit offline'); END;`);
  await expect(store.grant(grant)).rejects.toThrow('audit offline');
  const owners = () => raw.prepare('SELECT COUNT(*) FROM audited_retry_execution_owners').pluck().get();
  expect(owners()).toBe(0);
  expect(audit()).toEqual(before);
  raw.exec('DROP TRIGGER fail_grant_audit');
  await expect(store.grant(grant)).resolves.toMatchObject({ status: 'granted' });
  const afterGrant = audit();
  expect(afterGrant.slice(0, -1)).toEqual(before);
  expect(afterGrant.at(-1)).toMatchObject({ event_type: 'retry_execution_granted', retry_seq: before.length + 1 });
  raw.exec('DELETE FROM audited_retry_execution_owners');
  await expect(store.grant({ ...grant, executionToken: next.executionId })).rejects.toThrow('evidence exists');
  expect(owners()).toBe(0);
  expect(audit()).toEqual(afterGrant);
});

it('does not accept preexisting evidence or legacy tampering as a version-matched completion', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  raw.exec('UPDATE node_executions SET version=2');
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.completeNode({ ...failure(nodeExecutionId), expectedVersion: 2 })).rejects.toMatchObject({ code: 'execution_conflict' });
  raw.exec("UPDATE node_executions SET version=1; UPDATE run_logs SET retry_seq=0 WHERE event_type='retry_node_registered'");
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow('inconsistent retry execution audit');
  await expect(store.registerNode(start)).rejects.toThrow('inconsistent retry execution audit');
  expect(raw.prepare('SELECT status FROM node_executions').pluck().get()).toBe('running');
});

it('does not commit registration or output if the database stored different bytes', async () => {
  await store.grant(grant);
  const beforeRegistration = audit();
  raw.exec(`CREATE TRIGGER rewrite_node_input AFTER INSERT ON node_executions
    BEGIN UPDATE node_executions SET input_json='{}' WHERE id=NEW.id; END;`);
  await expect(store.registerNode(start)).rejects.toThrow('no longer matches persisted input');
  expect(countNodes()).toBe(0);
  expect(audit()).toEqual(beforeRegistration);
  raw.exec('DROP TRIGGER rewrite_node_input');
  const { nodeExecutionId } = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(nodeExecutionId));
  const beforeCompletion = audit();
  raw.exec(`CREATE TRIGGER rewrite_node_output AFTER UPDATE OF output_json ON node_executions
    BEGIN UPDATE node_executions SET output_json='{}' WHERE id=NEW.id; END;`);
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow('did not persist the expected result');
  expect(raw.prepare('SELECT status, output_json, version FROM node_executions').get()).toEqual({ status: 'running', output_json: null, version: 1 });
  expect(audit()).toEqual(beforeCompletion);
  raw.exec("DROP TRIGGER rewrite_node_output; UPDATE node_executions SET input_json='{}'");
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow('no longer matches persisted input');
  expect(audit()).toEqual(beforeCompletion);
});

it('does not hide the target from run detail when a newer epoch resets its attempt number', async () => {
  const nodes = new NodeExecutionRepository(db);
  // Model a row persisted before the v2 request owned this run. The legacy
  // repository now correctly rejects new inserts after ownership is established.
  const { insertId: oldId } = await db.exec(`INSERT INTO node_executions
    (flow_id,node_id,workflow_id,status,attempt,started_at,completed_at) VALUES (?,?,'wf','failed',12,100,456)`,
  [retry.flowId, retry.nodeId]);
  expect(oldId).toBeDefined();
  expect(await nodes.findLatestByFlowId(retry.flowId)).toEqual([expect.objectContaining({ id: oldId, attempt: 12 })]);
  await store.grant(grant);
  const registered = await store.registerNode({ ...start, attempt: 1 });
  expect(await nodes.findLatestByFlowId(retry.flowId))
    .toEqual([expect.objectContaining({ id: registered.nodeExecutionId, attempt: 1, status: 'running' })]);
  expect(await nodes.findById(oldId!)).toMatchObject({ status: 'failed', attempt: 12 });
});

const getNode = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all();
const getBindings = () => raw.prepare('SELECT * FROM audited_retry_node_executions ORDER BY attempt').all();
const getRetrySeq = () => raw.prepare('SELECT audit_next_seq FROM flow_retry_requests').pluck().get();
const dispatchRows = () => audit().filter(row => row.event_type === 'retry_dispatch_authorized');

it('records one dispatch authorization, leaves registration version 1, and acknowledges only exact read-only replays', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const input = dispatch(nodeExecutionId);
  const { flowId, engineId, executionToken } = input;
  expect(dispatchRows()).toEqual([]);
  const before = { nodes: getNode(), bindings: getBindings(), retrySeq: getRetrySeq() };
  raw.exec(`CREATE TRIGGER dispatch_must_not_update_node BEFORE UPDATE ON node_executions BEGIN SELECT RAISE(ABORT, 'no node updates'); END;
    CREATE TRIGGER dispatch_must_not_update_binding BEFORE UPDATE ON audited_retry_node_executions BEGIN SELECT RAISE(ABORT, 'no binding updates'); END;`);
  const receipt = { retryId: retry.retryId, retryEpoch: 1, executionId: start.executionId, nodeExecutionId, version: 1 };
  expect(await Promise.all([store.authorizeDispatch(input), store.authorizeDispatch(input)])).toEqual([
    { ...receipt, status: 'dispatch_authorized' }, { ...receipt, status: 'already_authorized' },
  ]);
  const [event] = dispatchRows();
  const lastSeq = getRetrySeq();
  expect(event.retry_seq).toBe(before.retrySeq);
  expect(lastSeq).toBe(event.retry_seq + 1);
  expect(JSON.parse(event.event_details_json)).toEqual({ executionId: start.executionId, nodeExecutionId, attempt: start.attempt,
    version: 1, dispatchFingerprint: expect.stringMatching(/^[a-f0-9]{64}$/) });
  expect(event.event_details_json).not.toContain(executionToken);
  expect(event.event_details_json).not.toContain('"i"');
  expect(raw.prepare("SELECT message FROM run_logs WHERE event_type='retry_dispatch_authorized'").pluck().get())
    .toBe('Retry target node dispatch authorized');
  const bad: [Partial<typeof input>, string][] = [
    [{ flowId: flowId.toUpperCase() }, 'run_not_found'], [{ retryId: next.executionId }, 'retry_not_found'],
    [{ executionId: next.executionId }, 'execution_conflict'],
    [{ nodeExecutionId: nodeExecutionId + 1 }, 'execution_conflict'], [{ retryEpoch: input.retryEpoch + 1 }, 'epoch_conflict'],
    [{ executionToken: claimToken }, 'stale_execution_owner'], [{ engineId: engineId.toUpperCase() }, 'stale_execution_owner'],
  ];
  for (const [patch, code] of bad) await expect(store.authorizeDispatch({ ...input, ...patch })).rejects.toMatchObject({ code });
  await expect(store.authorizeDispatch({ ...input, expectedVersion: 2 as 1 })).rejects.toMatchObject({ code: 'invalid_request' });
  raw.exec(`CREATE TRIGGER dispatch_replay_never_updates_seq BEFORE UPDATE OF audit_next_seq ON flow_retry_requests
    BEGIN SELECT RAISE(ABORT, 'no replay updates'); END;`);
  await expect(new SqlAuditedRetryNodeExecution(db).authorizeDispatch(input))
    .resolves.toEqual({ ...receipt, status: 'already_authorized' });
  expect({ nodes: getNode(), bindings: getBindings(), retrySeq: getRetrySeq() }).toEqual({ ...before, retrySeq: lastSeq });
  expect(dispatchRows()).toEqual([event]);
  expect(getRetrySeq()).toBe(lastSeq);
});

it('requires a distinct authorization for each attempt and only acknowledges historical evidence while its parent is live', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const first = dispatch(nodeExecutionId);
  await store.authorizeDispatch(first);
  await store.completeNode(failure(nodeExecutionId));
  const newNode = await store.registerNode(next);
  const second = dispatch(newNode.nodeExecutionId, next);
  const completion = { ...failure(newNode.nodeExecutionId), ...second };
  await expect(store.completeNode(completion)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.authorizeDispatch(first)).resolves.toMatchObject({ status: 'already_authorized', nodeExecutionId, version: 1 });
  await expect(store.authorizeDispatch(second)).resolves.toMatchObject({ status: 'dispatch_authorized', nodeExecutionId: newNode.nodeExecutionId });
  await expect(store.completeNode(completion)).resolves.toMatchObject({ status: 'completed', version: 2 });
  const evidence = dispatchRows();
  expect(evidence).toHaveLength(2);
  raw.exec("UPDATE flow_runs SET status='cancelled', completed_at=123");
  await expect(store.authorizeDispatch(second)).rejects.toMatchObject({ code: 'not_retryable' });
  expect(dispatchRows()).toEqual(evidence);
});

it.each([
  "BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_authorized' BEGIN SELECT RAISE(ABORT, 'dispatch audit offline'); END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_authorized' BEGIN DELETE FROM run_logs WHERE event_id=NEW.event_id; END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_authorized' BEGIN UPDATE run_logs SET message='changed' WHERE event_id=NEW.event_id; END",
  "BEFORE UPDATE OF audit_next_seq ON flow_retry_requests BEGIN SELECT RAISE(ABORT, 'dispatch sequence offline'); END",
  'AFTER UPDATE OF audit_next_seq ON flow_retry_requests BEGIN UPDATE flow_retry_requests SET audit_next_seq=OLD.audit_next_seq; END',
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_authorized' BEGIN UPDATE node_executions SET version=2; END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_authorized' BEGIN UPDATE audited_retry_execution_owners SET token_digest='changed'; END",
])('rolls back authorization on audit, counter, or registration failure (%s)', async trigger => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const snapshot = () => ({ audit: audit(), sequence: getRetrySeq(), nodes: getNode(), bindings: getBindings() });
  const before = snapshot();
  raw.exec(`CREATE TRIGGER reject_dispatch ${trigger}`);
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow();
  expect(snapshot()).toEqual(before);
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(snapshot()).toEqual(before);
  raw.exec('DROP TRIGGER reject_dispatch');
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).resolves.toMatchObject({ status: 'dispatch_authorized' });
});

it.each([
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_node_finished' BEGIN DELETE FROM run_logs WHERE event_id=NEW.event_id; END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_node_finished' BEGIN UPDATE run_logs SET timestamp=NEW.timestamp+1 WHERE event_id=NEW.event_id; END",
  "AFTER UPDATE OF completion_digest ON audited_retry_node_executions BEGIN UPDATE audited_retry_node_executions SET completion_digest=NULL; END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_node_finished' BEGIN UPDATE node_executions SET output_json='{}'; END",
  "AFTER INSERT ON run_logs WHEN NEW.event_type='retry_node_finished' BEGIN DELETE FROM run_logs WHERE event_type='retry_dispatch_authorized'; END",
])('rolls node completion back if writing the result invalidates durable evidence (%s)', async trigger => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(nodeExecutionId));
  const snapshot = () => ({ audit: audit(), sequence: getRetrySeq(), nodes: getNode(), bindings: getBindings() });
  const before = snapshot();
  raw.exec(`CREATE TRIGGER reject_completion ${trigger}`);
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow();
  expect(snapshot()).toEqual(before);
  raw.exec('DROP TRIGGER reject_completion');
  await expect(store.completeNode(failure(nodeExecutionId))).resolves.toMatchObject({ status: 'completed' });
});

it.each([
  "UPDATE run_logs SET retry_epoch=2 WHERE event_type='retry_dispatch_authorized'",
  "UPDATE run_logs SET retry_seq=4 WHERE event_type='retry_dispatch_authorized'",
  "UPDATE run_logs SET event_details_json='{}' WHERE event_type='retry_dispatch_authorized'",
  "UPDATE run_logs SET timestamp=timestamp+1 WHERE event_type='retry_dispatch_authorized'",
  'UPDATE flow_retry_requests SET audit_next_seq=6',
])('fails closed on inconsistent dispatch evidence: %s', async sql => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(nodeExecutionId));
  raw.exec(sql);
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow('Inconsistent retry dispatch audit');
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow('Inconsistent retry dispatch audit');
  expect(raw.prepare('SELECT version FROM node_executions').pluck().get()).toBe(1);
});

it.each([true, false])('orders racing authorization and completion without bypassing the gate (authorize first=%s)', async authorizeFirst => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const authorization = () => store.authorizeDispatch(dispatch(nodeExecutionId));
  const completion = () => store.completeNode({ ...failure(nodeExecutionId), status: 'skipped', errorText: null });
  const results = await Promise.allSettled(authorizeFirst ? [authorization(), completion()] : [completion(), authorization()]);
  const [dispatchResult, completeResult] = authorizeFirst ? results : [...results].reverse();
  expect(dispatchResult).toMatchObject({ status: 'fulfilled', value: { status: 'dispatch_authorized' } });
  if (authorizeFirst) expect(completeResult).toMatchObject({ status: 'fulfilled', value: { status: 'completed', outcome: 'skipped' } });
  else {
    expect(completeResult).toMatchObject({ status: 'rejected', reason: { code: 'execution_conflict' } });
    expect(audit().filter(row => row.event_type === 'retry_node_finished')).toHaveLength(0);
    await expect(completion()).resolves.toMatchObject({ status: 'completed', outcome: 'skipped' });
  }
  expect(audit().slice(-2).map(row => row.event_type)).toEqual(['retry_dispatch_authorized', 'retry_node_finished']);
});

it('cannot authorize against missing registration or registration bytes changed after dispatch', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(nodeExecutionId));
  const fingerprint = createHash('sha256').update(JSON.stringify([start.nodeId, start.attempt, start.executorType, '{}'])).digest('hex');
  raw.exec("UPDATE node_executions SET input_json='{}'");
  raw.prepare('UPDATE audited_retry_node_executions SET registration_digest=?').run(fingerprint);
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow('Inconsistent retry dispatch audit');
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toThrow('Inconsistent retry dispatch audit');
  raw.exec("DELETE FROM run_logs WHERE event_type='retry_node_registered'");
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow('Missing or inconsistent retry execution audit');
  expect(dispatchRows()).toHaveLength(1);
});

it('allows intervening audit events but does not issue a fresh permit over a deleted dispatch', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const observe = (logicalId: string) => db.transaction(tx => appendRetryAudit(tx, {
    flowId: retry.flowId, retryId: retry.retryId, retryEpoch: 1, nodeId: retry.nodeId,
    eventType: 'retry_prepared', logicalId, timestamp: Date.now(), message: 'Preparation observed', details: {},
  }));
  await observe('after-registration');
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).resolves.toMatchObject({ status: 'dispatch_authorized' });
  await observe('after-dispatch');
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).resolves.toMatchObject({ status: 'already_authorized' });
  raw.exec("DELETE FROM run_logs WHERE event_type='retry_dispatch_authorized'");
  const before = audit();
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow('incomplete audit tail');
  expect(audit()).toEqual(before);
});

it('does not authorize a running row over orphaned completion evidence', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  await db.transaction(tx => appendRetryAudit(tx, {
    flowId: retry.flowId, retryId: retry.retryId, retryEpoch: 1, nodeId: retry.nodeId,
    eventType: 'retry_node_finished', logicalId: start.executionId, timestamp: Date.now(),
    message: 'Retry target node result committed', details: { attempt: start.attempt, executionId: start.executionId,
      nodeExecutionId, version: 2, outcome: 'failed' },
  }));
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toThrow('orphaned completion evidence');
  expect(dispatchRows()).toEqual([]);
});

it('never retroactively authorizes or advances from a completed row without dispatch evidence', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(nodeExecutionId));
  await store.completeNode(failure(nodeExecutionId));
  raw.exec("DELETE FROM run_logs WHERE event_type='retry_dispatch_authorized'");
  const before = audit();
  await expect(store.completeNode(failure(nodeExecutionId))).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.authorizeDispatch(dispatch(nodeExecutionId))).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.registerNode(next)).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(audit()).toEqual(before);
  expect(countNodes()).toBe(1);
});


it('records an exact unresolved dispatch once, leaves the run unchanged and allows conclusive evidence later', async () => {
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const input = dispatch(nodeExecutionId);
  await expect(store.recordUnknownOutcome(input)).rejects.toMatchObject({ code: 'execution_conflict' });
  await store.authorizeDispatch(input);
  await expect(store.recordUnknownOutcome({ ...input, executionToken: claimToken })).rejects.toMatchObject({ code: 'stale_execution_owner' });
  const before = { nodes: getNode(), bindings: getBindings(), rows: audit() };
  raw.exec(`CREATE TRIGGER fail_unknown BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_dispatch_outcome_unknown'
    BEGIN SELECT RAISE(ABORT, 'audit offline'); END;`);
  await expect(store.recordUnknownOutcome(input)).rejects.toThrow('audit offline');
  expect({ nodes: getNode(), bindings: getBindings(), rows: audit() }).toEqual(before);
  raw.exec('DROP TRIGGER fail_unknown');
  const results = await Promise.all([store.recordUnknownOutcome(input), store.recordUnknownOutcome(input)]);
  expect(results.map(result => result.status)).toEqual(['outcome_unknown_recorded', 'already_recorded']);
  expect(getNode()).toEqual(before.nodes);
  expect(getBindings()).toEqual(before.bindings);
  expect(audit().slice(0, -1)).toEqual(before.rows);
  const event = audit().at(-1)!;
  expect(event.event_type).toBe('retry_dispatch_outcome_unknown');
  expect(JSON.parse(event.event_details_json)).toEqual({ executionId: input.executionId, nodeExecutionId,
    attempt: start.attempt, version: 1, dispatchSeq: event.retry_seq - 1, reason: 'dispatch_result_unconfirmed' });
  expect(raw.prepare('SELECT status FROM flow_runs').pluck().get()).toBe('running');
  await expect(store.registerNode(next)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.completeNode(failure(nodeExecutionId))).resolves.toMatchObject({ status: 'completed' });
  await expect(store.recordUnknownOutcome(input)).resolves.toMatchObject({ status: 'already_recorded' });
  expect(audit().filter(row => row.event_type === 'retry_dispatch_outcome_unknown')).toEqual([event]);
});

it('cannot grant or expand a leaf admission based on an injected DAG marker', async () => {
  const clean = raw.prepare('SELECT state_json FROM flow_runs').pluck().get() as string;
  const tampered = JSON.stringify({ ...JSON.parse(clean), recoveryRetryScope: { version: 'owner-local-dag-v1', nodeIds: ['target', 'tail'] } });
  const save = raw.prepare('UPDATE flow_runs SET state_json=?');
  save.run(tampered);
  await expect(store.grant(grant)).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(audit().some(row => row.event_type === 'retry_execution_granted')).toBe(false);
  save.run(clean);
  await store.grant(grant);
  save.run(tampered);
  await expect(store.grant(grant)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.registerNode({ ...next, nodeId: 'tail' })).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(countNodes()).toBe(0);
});
