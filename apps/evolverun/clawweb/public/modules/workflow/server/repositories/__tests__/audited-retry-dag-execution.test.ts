import { createHash } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { AUDITED_RETRY_DAG_SCOPE_VERSION } from '../../contracts/audited-retry-dag-scope.js';
import { SqlAuditedRetryCloseout } from '../audited-retry-closeout.js';
import { SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { SqlAuditedRetryNodeExecution } from '../audited-retry-node-execution.js';

const retry = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', nodeId: 'target', reason: null };
const owner = { ...retry, engineId: 'bot-a', retryEpoch: 1, executionToken: '4a1aa778-f0eb-431c-beed-01cb89d02898' };
const grant = { ...owner, claimToken: '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e' };
const start = { ...owner, executionId: 'e83ec7bf-fe9e-4e98-ba1a-39d7cfd92c11', attempt: 7, executorType: 'embedded-agent', inputJson: '{"i":1}' };
const downstream = { ...start, executionId: 'f65ed644-b6e8-4e51-bff2-589407761d2a', nodeId: 'tail', executorType: 'cli-script' };
const failure = (nodeExecutionId: number) => ({ ...start, nodeExecutionId, expectedVersion: 1, status: 'failed' as const,
  outputJson: null, errorText: 'private error', durationMs: 10 });
const dispatch = (nodeExecutionId: number, execution = start) => ({ ...execution, nodeExecutionId, expectedVersion: 1 as const });
const definitionDigest = 'a'.repeat(64);
const release = { workflowId: 'wf', packId: 'fixture-pack', workflowVersion: 1, deployNumber: 2, tagName: 'deploy/wf/#2' };
const workflowSnapshot = { id: 'wf', nodes: [
  { id: 'target', phase: 'work', dependsOn: [], executor: { type: start.executorType } },
  { id: 'tail', phase: 'finish', dependsOn: ['target'], executor: { type: downstream.executorType } },
] };
const profile = {
  forFlow: (flowId: string) => flowId === retry.flowId ? { ...release, engineId: owner.engineId, definitionDigest } : undefined,
  resolvePinnedSnapshot: async () => workflowSnapshot,
};
const original = { workflowId: release.workflowId, workflowVersion: release.workflowVersion, workflowSnapshot,
  workflowPin: { ...release, source: 'deploy-history', workflowDigest: `sha256:${definitionDigest}` },
  recoveryEpoch: 0, activeNodes: [], nodeStates: { target: { status: 'failed', attempts: 6 }, tail: { status: 'pending' } } };
const plannedState = (input: typeof start): { executionId: string; attempts: number; status: string; error?: string } =>
  ({ executionId: input.executionId, attempts: input.attempt, status: 'pending' });
const admittedCheckpoint = () => ({ ...original, recoveryEpoch: owner.retryEpoch, recoveryRetryRequestId: retry.retryId,
  recoveryRetryTargetNodeId: retry.nodeId, recoveryRetryScope: { version: AUDITED_RETRY_DAG_SCOPE_VERSION, nodeIds: ['target', 'tail'] },
  currentPhase: 'work', businessStatus: 'RUNNING', retryStartedAtMs: 1234,
  nodeStates: { target: plannedState(start), tail: plannedState(downstream) } });
const admittedBytes = JSON.stringify(admittedCheckpoint());
let db: SqliteDatabase;
let raw: Database.Database;
let store: SqlAuditedRetryNodeExecution;

beforeEach(async () => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,state_json,node_count)
    VALUES ('flow','wf','failed',0,123,456,?,2)`).run(JSON.stringify(original));
  const ledger = new SqlAuditedRetryLedger(db, profile);
  await ledger.register(retry);
  await ledger.claim({ ...grant, leaseMs: 60_000, expectedClaimGeneration: 0 });
  await ledger.admitDag({ ...grant, previousEpoch: 0, definitionDigest, nativeRevision: 'rev1', checkpointJson: admittedBytes });
  store = new SqlAuditedRetryNodeExecution(db, profile);
});
afterEach(async () => { await db?.close(); });

const audit = () => raw.prepare('SELECT event_type FROM run_logs ORDER BY retry_seq').all() as { event_type: string }[];
const countNodes = () => raw.prepare('SELECT COUNT(*) FROM node_executions').pluck().get();
const saveCheckpoint = (json: string | null) => raw.prepare('UPDATE flow_runs SET state_json=?').run(json);
const conflict = { code: 'execution_conflict' };
const snapshot = () => ['flow_runs', 'flow_retry_requests', 'node_executions', 'audited_retry_execution_owners', 'audited_retry_node_executions', 'run_logs']
  .map(table => raw.prepare(`SELECT * FROM ${table} ORDER BY rowid`).all());
function editAdmissionDetails(event: 'retry_admitted' | 'retry_preparation_confirmed', edit: (details: Record<string, unknown>) => void) {
  const details = JSON.parse(raw.prepare('SELECT event_details_json FROM run_logs WHERE event_type=?').pluck().get(event) as string);
  edit(details);
  raw.prepare('UPDATE run_logs SET event_details_json=? WHERE event_type=?').run(JSON.stringify(details), event);
}

it('binds equal-numbered attempts on separate DAG nodes, refuses an unready or changed attempt, and proves every result at finish', async () => {
  await store.grant(grant);
  const checkpoint = admittedCheckpoint();
  await expect(store.registerNode(downstream)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.registerNode({ ...start, attempt: start.attempt + 1 })).rejects.toMatchObject({ code: 'execution_conflict' });
  const original = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(original.nodeExecutionId));
  await store.completeNode({ ...failure(original.nodeExecutionId), status: 'succeeded', errorText: null });
  checkpoint.nodeStates.target.status = 'succeeded';
  checkpoint.nodeStates.tail.status = 'succeeded';
  const closeout = new SqlAuditedRetryCloseout(db);
  const finish = () => ({ ...start, outcome: 'succeeded' as const, checkpointJson: JSON.stringify(checkpoint) });
  await expect(closeout.finish(finish())).rejects.toMatchObject({ code: 'execution_conflict' });
  const tail = await store.registerNode(downstream);
  expect(tail.nodeExecutionId).not.toBe(original.nodeExecutionId);
  await store.authorizeDispatch(dispatch(tail.nodeExecutionId, downstream));
  await store.completeNode({ ...failure(tail.nodeExecutionId), ...downstream, status: 'succeeded', errorText: null });
  await expect(closeout.finish(finish())).resolves.toMatchObject({ status: 'finished', outcome: 'succeeded' });
  await expect(closeout.finish(finish())).resolves.toMatchObject({ status: 'already_finished' });
  expect(raw.prepare("SELECT node_id FROM run_logs WHERE event_type='retry_node_finished' ORDER BY retry_seq").pluck().all()).toEqual(['target', 'tail']);
  expect(audit().filter(row => row.event_type === 'retry_finished')).toHaveLength(1);
  // Historical finish has no admitted checkpoint bytes, but must still bind the audit to the request.
  editAdmissionDetails('retry_preparation_confirmed', details => { details.checkpointDigest = 'f'.repeat(64); });
  const afterEdit = snapshot();
  await expect(closeout.finish(finish())).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(afterEdit);
});

it('audits real dependency skips without fabricating a dispatch or attempt; audit failure rolls back settlement', async () => {
  await store.grant(grant);
  const checkpoint = admittedCheckpoint();
  const original = await store.registerNode(start);
  await store.authorizeDispatch(dispatch(original.nodeExecutionId));
  await store.completeNode(failure(original.nodeExecutionId));
  await expect(store.registerNode(downstream)).rejects.toMatchObject({ code: 'execution_conflict' });
  checkpoint.nodeStates.target.status = 'failed';
  checkpoint.nodeStates.target.error = 'private error';
  checkpoint.nodeStates.tail.status = 'skipped';
  const closeout = new SqlAuditedRetryCloseout(db);
  const finish = { ...start, outcome: 'failed' as const, checkpointJson: JSON.stringify(checkpoint) };
  raw.exec(`CREATE TRIGGER fail_scoped_skip BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_node_skipped'
    BEGIN SELECT RAISE(ABORT,'skip audit offline'); END;`);
  await expect(closeout.finish(finish)).rejects.toThrow('skip audit offline');
  expect(raw.prepare('SELECT status FROM flow_runs').pluck().get()).toBe('running');
  raw.exec('DROP TRIGGER fail_scoped_skip');
  await expect(closeout.finish(finish)).resolves.toMatchObject({ status: 'finished', outcome: 'failed' });
  await expect(closeout.finish(finish)).resolves.toMatchObject({ status: 'already_finished' });
  expect(countNodes()).toBe(1);
  expect(audit().map(row => row.event_type).slice(-3)).toEqual(['retry_node_finished', 'retry_node_skipped', 'retry_finished']);
});

it('checks exact admission bytes on first grant and on both first and replayed node operations', async () => {
  async function refuseThenRestore(operation: () => Promise<unknown>) {
    // Semantically equivalent JSON must still fail the immutable byte check.
    saveCheckpoint(admittedBytes + ' ');
    const before = snapshot();
    await expect(operation()).rejects.toMatchObject(conflict);
    expect(snapshot()).toEqual(before);
    saveCheckpoint(admittedBytes);
  }
  await refuseThenRestore(() => store.grant(grant));
  await expect(store.grant(grant)).resolves.toMatchObject({ status: 'granted' });
  await refuseThenRestore(() => store.grant(grant));
  await expect(store.grant(grant)).resolves.toMatchObject({ status: 'already_granted' });
  await refuseThenRestore(() => store.registerNode(start));
  const registered = await store.registerNode(start);
  await refuseThenRestore(() => store.registerNode(start));
  await expect(store.registerNode(start)).resolves.toMatchObject({ status: 'already_registered' });
  const input = dispatch(registered.nodeExecutionId);
  await refuseThenRestore(() => store.authorizeDispatch(input));
  await expect(store.authorizeDispatch(input)).resolves.toMatchObject({ status: 'dispatch_authorized' });
  await refuseThenRestore(() => store.authorizeDispatch(input));
  await expect(store.authorizeDispatch(input)).resolves.toMatchObject({ status: 'already_authorized' });
  await refuseThenRestore(() => store.recordUnknownOutcome(input));
  await expect(store.recordUnknownOutcome(input)).resolves.toMatchObject({ status: 'outcome_unknown_recorded' });
  await refuseThenRestore(() => store.recordUnknownOutcome(input));
  await expect(store.recordUnknownOutcome(input)).resolves.toMatchObject({ status: 'already_recorded' });
  await store.completeNode(failure(registered.nodeExecutionId));
  await refuseThenRestore(() => store.authorizeDispatch(input));
  await refuseThenRestore(() => store.recordUnknownOutcome(input));
  await expect(store.authorizeDispatch(input)).resolves.toMatchObject({ status: 'already_authorized' });
  await expect(store.recordUnknownOutcome(input)).resolves.toMatchObject({ status: 'already_recorded' });
});

it('never downgrades admitted DAG authority when the marker disappears, even without a local DAG profile', async () => {
  const { recoveryRetryScope: _removed, ...withoutMarker } = admittedCheckpoint();
  saveCheckpoint(JSON.stringify(withoutMarker));
  await expect(new SqlAuditedRetryNodeExecution(db).grant(grant)).rejects.toMatchObject(conflict);
  saveCheckpoint(admittedBytes);
  await store.grant(grant);
  const registered = await store.registerNode(start);
  const input = dispatch(registered.nodeExecutionId);
  await store.authorizeDispatch(input);
  await store.recordUnknownOutcome(input);
  saveCheckpoint(JSON.stringify(withoutMarker));
  const before = snapshot();
  const withoutProfile = new SqlAuditedRetryNodeExecution(db);
  await expect(withoutProfile.grant(grant)).rejects.toMatchObject(conflict);
  await expect(withoutProfile.registerNode(start)).rejects.toMatchObject(conflict);
  await expect(withoutProfile.authorizeDispatch(input)).rejects.toMatchObject(conflict);
  await expect(withoutProfile.recordUnknownOutcome(input)).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(before);
});

it('cannot register an unready downstream node by rewriting its dependencies and binding in shared state', async () => {
  await store.grant(grant);
  const forged = { ...downstream, executionId: '10000000-0000-0000-0000-000000000005' };
  const checkpoint = structuredClone(admittedCheckpoint());
  checkpoint.workflowSnapshot.nodes[1].dependsOn = [];
  checkpoint.nodeStates.tail.executionId = forged.executionId;
  saveCheckpoint(JSON.stringify(checkpoint));
  const before = snapshot();
  await expect(store.registerNode(forged)).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(before);
});

it.each(['missing', 'changed binding', 'changed definition', 'changed native revision', 'changed request fingerprint'] as const)(
  'refuses %s admission authority even with exact checkpoint bytes and valid execution receipts', async damage => {
    await store.grant(grant);
    const registered = await store.registerNode(start);
    const input = dispatch(registered.nodeExecutionId);
    await store.authorizeDispatch(input);
    await store.recordUnknownOutcome(input);
    if (damage === 'missing') raw.exec("DELETE FROM run_logs WHERE event_type='retry_admitted'");
    else if (damage === 'changed definition') {
      // Both receipts still agree structurally. No profile check is needed to detect this rewrite.
      raw.prepare("UPDATE run_logs SET event_details_json=REPLACE(event_details_json, ?, ?) WHERE event_type IN ('retry_admitted', 'retry_preparation_confirmed')")
        .run(definitionDigest, 'b'.repeat(64));
    } else if (damage === 'changed native revision') {
      editAdmissionDetails('retry_preparation_confirmed', details => { details.nativeRevisionDigest = 'b'.repeat(64); });
    } else if (damage === 'changed request fingerprint') {
      raw.exec(`UPDATE flow_retry_requests SET admission_fingerprint=SUBSTR(admission_fingerprint,1,LENGTH(admission_fingerprint)-1)
        || CASE SUBSTR(admission_fingerprint,-1) WHEN 'A' THEN 'Q' ELSE 'A' END`);
    } else {
      const details = raw.prepare("SELECT event_details_json FROM run_logs WHERE event_type='retry_admitted'").pluck().get() as string;
      const evidence = JSON.parse(details);
      evidence.initialBindings[1].executorKind = 'approval'; // valid shape, but not the admitted node/plan
      raw.prepare("UPDATE run_logs SET event_details_json=? WHERE event_type='retry_admitted'").run(JSON.stringify(evidence));
    }
    const before = snapshot();
    const withoutProfile = new SqlAuditedRetryNodeExecution(db);
    await expect(withoutProfile.grant(grant)).rejects.toMatchObject(conflict);
    await expect(withoutProfile.registerNode(start)).rejects.toMatchObject(conflict);
    await expect(withoutProfile.authorizeDispatch(input)).rejects.toMatchObject(conflict);
    await expect(withoutProfile.recordUnknownOutcome(input)).rejects.toMatchObject(conflict);
    expect(snapshot()).toEqual(before);
  });

it('cannot make changed checkpoint bytes authoritative by also changing their audit digest', async () => {
  const forged = admittedBytes + ' ';
  const originalDigest = createHash('sha256').update(admittedBytes).digest('hex');
  const forgedDigest = createHash('sha256').update(forged).digest('hex');
  const rewrite = (json: string, digest: string) => {
    saveCheckpoint(json);
    editAdmissionDetails('retry_preparation_confirmed', details => { details.checkpointDigest = digest; });
  };
  rewrite(forged, forgedDigest);
  const beforeGrant = snapshot();
  await expect(store.grant(grant)).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(beforeGrant);
  rewrite(admittedBytes, originalDigest);
  await store.grant(grant);
  const { nodeExecutionId } = await store.registerNode(start);
  const input = dispatch(nodeExecutionId);
  await store.authorizeDispatch(input);
  rewrite(forged, forgedDigest);
  const beforeReplay = snapshot();
  await expect(store.grant(grant)).rejects.toMatchObject(conflict);
  await expect(store.registerNode(start)).rejects.toMatchObject(conflict);
  await expect(store.authorizeDispatch(input)).rejects.toMatchObject(conflict);
  await expect(store.recordUnknownOutcome(input)).rejects.toMatchObject(conflict);
  await expect(new SqlAuditedRetryLedger(db, profile).admitDag({ ...grant, previousEpoch: 0, definitionDigest,
    nativeRevision: 'rev1', checkpointJson: forged })).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(beforeReplay);
});

it('cannot downgrade a DAG commitment by removing the scope from both audit projections and the checkpoint', async () => {
  const { recoveryRetryScope: _removed, ...withoutMarker } = admittedCheckpoint();
  saveCheckpoint(JSON.stringify(withoutMarker));
  editAdmissionDetails('retry_preparation_confirmed', details => {
    delete details.scopeVersion;
    delete details.nativeRevisionDigest;
  });
  editAdmissionDetails('retry_admitted', details => {
    delete details.recoveryRetryScope;
    delete details.initialBindings;
  });
  const before = snapshot();
  await expect(new SqlAuditedRetryNodeExecution(db).grant(grant)).rejects.toMatchObject(conflict);
  expect(snapshot()).toEqual(before);
});

it.each(['retry_execution_granted', 'retry_node_registered', 'retry_dispatch_authorized', 'retry_dispatch_outcome_unknown'] as const)(
  'rolls back %s and all its writes if the checkpoint changes during the append', async kind => {
    if (kind !== 'retry_execution_granted') await store.grant(grant);
    const registration = kind === 'retry_dispatch_authorized' || kind === 'retry_dispatch_outcome_unknown'
      ? await store.registerNode(start) : undefined;
    const operation = registration && dispatch(registration.nodeExecutionId);
    if (kind === 'retry_dispatch_outcome_unknown') await store.authorizeDispatch(operation!);
    const before = snapshot();
    raw.exec(`CREATE TRIGGER rewrite_after_append AFTER INSERT ON run_logs WHEN NEW.event_type='${kind}'
      BEGIN UPDATE flow_runs SET state_json=state_json || ' ' WHERE flow_id=NEW.flow_id; END;`);
    const attempt = kind === 'retry_execution_granted' ? store.grant(grant) : kind === 'retry_node_registered' ? store.registerNode(start)
      : kind === 'retry_dispatch_authorized' ? store.authorizeDispatch(operation!) : store.recordUnknownOutcome(operation!);
    await expect(attempt).rejects.toMatchObject(conflict);
    expect(snapshot()).toEqual(before);
  });
