import { createHash, randomUUID } from 'node:crypto';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import express from 'express';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { auditedApprovalResult, INVALID_AUDITED_APPROVAL_OUTPUT, readPinnedAuditedApprovalAuthorization, type AuditedApprovalCardCreate } from '../../contracts/audited-retry-approval.js';
import { ApprovalCardRepository } from '../../repositories/approval-card-repository.js';
import { createApprovalWorkbenchStore } from '../../repositories/approval-workbench-store.js';
import { readOrCreateRetryCard, requireRetryApprovalOutput } from '../../repositories/audited-retry-approval.js';
import { SqlAuditedRetryLedger } from '../../repositories/audited-retry-ledger.js';
import { createApprovalWorkbenchRouter } from '../approval-workbench.js';

const origin = 'https://workflow.example.test';
const scope = { flowId: 'audited', retryId: 'e1b65725-9bdc-4be8-8d81-414f36687c47', retryEpoch: 1, nodeId: 'review',
  attempt: 2, executionId: 'bceed0a0-35f1-4068-8ccd-0d957b2711e8' };
const workflowId = 'workflow';
const card = { workflowTitle: 'Synthetic workflow', approvalType: 'HUMAN_CONFIRM', message: 'Review', cardFields: [],
  approverIds: ['00123', '456'], approverNames: ['A', 'B'], notificationIds: ['00123', '456'], notificationNames: ['A', 'B'],
  approvalPolicy: 'all' as const };
const target = { id: 'target', phase: 'testing', dependsOn: [], executor: { type: 'embedded-agent' } };
const pinnedNode = { id: scope.nodeId, dependsOn: [target.id], executor: { type: 'approval', approvalType: 'HUMAN_CONFIRM',
  delivery: { private: { primary: 'card-web' } }, approvers: [{ empId: '00123', name: 'A' }, { no: '456' }], approvalPolicy: 'all' } };
const definitionDigest = 'a'.repeat(64);
const release = { workflowId, packId: 'fixture-pack', workflowVersion: 1, deployNumber: 2, tagName: 'deploy/workflow/#2' };
const predecessor = { workflowId, workflowVersion: release.workflowVersion, recoveryEpoch: 0, currentPhase: target.phase, businessStatus: 'FAILED', activeNodes: [],
  workflowSnapshot: { id: workflowId, nodes: [target, pinnedNode] }, workflowPin: { ...release, source: 'deploy-history', workflowDigest: `sha256:${definitionDigest}` }, executionMode: 'private',
  nodeStates: { [target.id]: { status: 'failed', attempts: 1 }, [scope.nodeId]: { status: 'pending', attempts: 1 } } };
const checkpoint = { ...predecessor, recoveryEpoch: scope.retryEpoch, businessStatus: 'RUNNING',
  recoveryRetryRequestId: scope.retryId, recoveryRetryTargetNodeId: target.id, retryStartedAtMs: Date.now(),
  recoveryRetryScope: { version: 'owner-local-dag-v1', nodeIds: [target.id, scope.nodeId] },
  nodeStates: { [target.id]: { status: 'pending', attempts: 2, executionId: 'd0cde20e-0cb7-45c1-8c73-5134ce859a6e' },
    [scope.nodeId]: { status: 'pending', attempts: scope.attempt, executionId: scope.executionId } } };
let raw: Database.Database;
let db: SqliteDatabase;
let server: Server;
let baseUrl: string;
let cardId: number;

beforeEach(async () => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,node_count,state_json)
    VALUES (?,?,'failed',0,unixepoch(),unixepoch(),2,?)`).run(scope.flowId, workflowId, JSON.stringify(predecessor));
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,started_at,node_count)
    VALUES ('ordinary',?,'running',unixepoch(),1)`).run(workflowId);
  const retry = { flowId: scope.flowId, retryId: scope.retryId, nodeId: target.id, reason: null };
  const owner = { ...retry, engineId: 'fixture', claimToken: randomUUID() };
  const ledger = new SqlAuditedRetryLedger(db, { forFlow: id => id === scope.flowId ? { ...release, engineId: owner.engineId, definitionDigest } : undefined,
    resolvePinnedSnapshot: async () => structuredClone(predecessor.workflowSnapshot) });
  await ledger.register(retry);
  await ledger.claim({ ...owner, expectedClaimGeneration: 0, leaseMs: 60_000 });
  await ledger.admitDag({ ...owner, previousEpoch: 0, definitionDigest, nativeRevision: 'test-revision', checkpointJson: JSON.stringify(checkpoint) });
  // The scoped node endpoint's grant and dispatch are exercised in the DAG closeout suite.
  const added = await createCard(card);
  if (!added) throw new Error('Fixture audited card creation failed');
  cardId = added.cardId;
  const app = express();
  app.use(express.json());
  app.use('/api/approval', createApprovalWorkbenchRouter(createApprovalWorkbenchStore(db), async request => {
    const userId = request.get('x-fixture-employee');
    return userId ? { userId, isAdmin: false } : null;
  }, { publicBaseUrl: origin }));
  server = await new Promise<Server>(resolve => { const active = app.listen(0, '127.0.0.1', () => resolve(active)); });
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('Fixture HTTP server did not listen');
  baseUrl = `http://127.0.0.1:${address.port}`;
});

afterEach(async () => {
  if (server?.listening) await new Promise<void>(resolve => { server.closeAllConnections(); server.close(() => resolve()); });
  await db?.close();
});

const selection = () => new ApprovalCardRepository(db).findById(cardId);
const readDecision = () => db.transaction(tx => readOrCreateRetryCard(tx, scope, workflowId, Date.now(), pinnedNode));
function createCard(dto: AuditedApprovalCardCreate, node: unknown = pinnedNode) {
  const providerNamespace = 'test-authority';
  const key = createHash('sha256').update(JSON.stringify(['ar-approval-v1', 'card-web', providerNamespace,
    scope.flowId, scope.retryId, scope.retryEpoch, scope.nodeId, scope.attempt, scope.executionId])).digest('hex');
  return db.transaction(tx => readOrCreateRetryCard(tx, scope, workflowId, Date.now(), node, {
    ...scope, providerNamespace, correlationKey: `ar-approval-v1:${key}`, executionToken: randomUUID(),
    engineId: 'fixture', nodeExecutionId: 1, expectedVersion: 1,
  }, dto));
}
const voteRows = () => raw.prepare(`SELECT event_details_json FROM run_logs WHERE flow_id=?
  AND event_type='retry_approval_vote_resolved'`).all(scope.flowId);
const submit = (employee: string, action: 'approve' | 'reject', payload: { comment?: string; detail?: object } = {}, id = cardId) =>
  fetch(`${baseUrl}/api/approval/${id}/resolve/session`, { method: 'POST', headers: {
    'Content-Type': 'application/json', Origin: origin, 'Sec-Fetch-Site': 'same-origin', 'X-Fixture-Employee': employee,
  }, body: JSON.stringify({ action, ...payload }) });

it.each(['approve', 'reject'] as const)('binds an %s decision to the actual terminal vote, never a previous opinion', async action => {
  const earlier = await submit('123', 'approve', { comment: 'A opinion', detail: { previous: true } });
  expect(earlier.status).toBe(200);
  expect(await selection()).toMatchObject({ approved_by: '00123', status: 'pending', comment: null });
  expect(voteRows()).toHaveLength(0);
  // Try the other browser writer directly: an already accepted partial vote cannot be changed.
  expect(await new ApprovalCardRepository(db).recordAction(cardId, '123', 'reject')).toMatchObject({ ok: false });
  const terminal = action === 'approve' ? { comment: 'B opinion', detail: { terminal: true } } : {};
  expect((await submit('456', action, terminal)).status).toBe(200);
  const decided = await readDecision();
  if (!decided || decided.status === 'pending') throw new Error('Fixture approval did not resolve');
  expect(decided).toMatchObject({ reviewer: '456', status: action === 'approve' ? 'approved' : 'rejected',
    comment: action === 'approve' ? JSON.stringify({ note: 'B opinion', detail: { terminal: true } }) : null });
  const result = auditedApprovalResult(decided);
  expect(result).toMatchObject({ reviewer: '456', approved: action === 'approve', source: 'card-web',
    ...(action === 'approve' ? { note: 'B opinion', detail: { terminal: true } } : { note: '审批驳回 (456)' }) });
  expect(requireRetryApprovalOutput(decided, JSON.stringify(result))).toEqual(decided);
  expect((await submit('456', action, { comment: 'not a replacement' })).status).toBe(409);
  expect(await readDecision()).toEqual(decided);
  expect(voteRows()).toHaveLength(1);
  expect(voteRows().map(row => JSON.parse((row as { event_details_json: string }).event_details_json))).toEqual([{
    cardId, attempt: scope.attempt, decision: decided.status, voteFingerprint: expect.stringMatching(/^[0-9a-f]{64}$/),
  }]);
});

it('rejects an oversized canonical result before persisting votes, then permits a corrected submission', async () => {
  expect((await submit('123', 'approve')).status).toBe(200);
  const before = await selection();
  const rejected = await submit('456', 'approve', { comment: 'ok', detail: { field: 'x'.repeat(40_000) } });
  expect(rejected.status).toBe(400);
  expect(await rejected.json()).toMatchObject({ code: INVALID_AUDITED_APPROVAL_OUTPUT });
  expect(voteRows()).toHaveLength(0);
  expect(await selection()).toEqual(before);
  expect((await submit('456', 'approve', { comment: 'short' })).status).toBe(200);
  expect(await readDecision()).toMatchObject({ status: 'approved', reviewer: '456', comment: 'short' });
});

it('rolls back the terminal vote if the persisted binding does not match; does not trust unstamped terminal cards', async () => {
  expect((await submit('123', 'approve')).status).toBe(200);
  const before = await selection();
  raw.exec(`CREATE TRIGGER damage_vote AFTER INSERT ON run_logs WHEN NEW.event_type='retry_approval_vote_resolved'
    BEGIN UPDATE approval_cards SET comment='not the terminal vote' WHERE id=${cardId}; END;`);
  expect((await submit('456', 'reject', { comment: 'original terminal' })).status).toBe(503);
  expect(await selection()).toEqual(before);
  expect(voteRows()).toHaveLength(0);
  raw.exec('DROP TRIGGER damage_vote');
  expect((await submit('456', 'reject')).status).toBe(200);
  raw.prepare(`DELETE FROM run_logs WHERE flow_id=? AND event_type='retry_approval_vote_resolved'`).run(scope.flowId);
  await expect(readDecision()).rejects.toMatchObject({ code: 'execution_conflict' });
});

it('retains legacy comment coalescing and does not impose the audited byte budget on an ordinary card', async () => {
  const ordinary = await new ApprovalCardRepository(db).create({ ...card, flowId: 'ordinary', workflowId, nodeId: 'review' });
  const legacyDetail = { field: 'x'.repeat(40_000) };
  expect((await submit('123', 'approve', { comment: 'legacy comment', detail: legacyDetail }, ordinary)).status).toBe(200);
  expect((await submit('456', 'reject', {}, ordinary)).status).toBe(200);
  expect(await new ApprovalCardRepository(db).findById(ordinary)).toMatchObject({ status: 'rejected',
    comment: JSON.stringify({ note: 'legacy comment', detail: legacyDetail }) });
});

it('serializes competing terminal actions, without overwriting the winning decision on replay', async () => {
  expect((await submit('123', 'approve')).status).toBe(200);
  const responses = await Promise.all([
    submit('456', 'approve', { comment: 'approve response' }),
    submit('456', 'reject', { comment: 'reject response' }),
  ]);
  expect(responses.map(r => r.status).sort()).toEqual([200, 409]);
  const winner = responses[0].status === 200 ? ['approved', 'approve response'] : ['rejected', 'reject response'];
  expect(await readDecision()).toMatchObject({ status: winner[0], reviewer: '456', comment: winner[1] });
  expect(voteRows()).toHaveLength(1);
});

it('binds literal pinned IDs (including zero padding and no alias) and a default any policy', () => {
  expect(readPinnedAuditedApprovalAuthorization({ ...pinnedNode, executor: { ...pinnedNode.executor, approvalPolicy: undefined } }))
    .toEqual({ approverIds: ['00123', '456'], approvalPolicy: 'any' });
});

it.each([
  [{ approverIds: ['00123', 'attacker'] }], [{ approverIds: ['00123'] }],
  [{ approverIds: ['123', '456'] }], [{ approverIds: ['456', '00123'] }], [{ approvalPolicy: 'any' as const }],
])('fails before creating any card or waiting event for altered authorization %j', async override => {
  raw.prepare("DELETE FROM run_logs WHERE flow_id=? AND event_type='retry_approval_waiting'").run(scope.flowId);
  raw.prepare('DELETE FROM approval_cards WHERE id=?').run(cardId);
  await expect(createCard({ ...card, ...override })).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(raw.prepare('SELECT id FROM approval_cards').all()).toEqual([]);
  expect(raw.prepare("SELECT event_id FROM run_logs WHERE event_type='retry_approval_waiting'").all()).toEqual([]);
  const actual = await createCard(card);
  expect(actual).toMatchObject({ status: 'pending' });
  expect(await createCard(card)).toEqual(actual);
});

it.each([
  ['{{nodeOutput.roster.people}}'], [[{ empId: '{{initiator.id}}' }]], [[{ no: '{{params.reviewer}}' }]],
  [[{ empId: '00123' }, { empId: '123' }]], [[{ empId: 123 }]], [[]],
])('fails closed for an unverifiable pinned roster %j', async approvers => {
  raw.prepare("DELETE FROM run_logs WHERE flow_id=? AND event_type='retry_approval_waiting'").run(scope.flowId);
  raw.prepare('DELETE FROM approval_cards WHERE id=?').run(cardId);
  await expect(createCard(card, { ...pinnedNode, executor: { ...pinnedNode.executor, approvers } }))
    .rejects.toMatchObject({ code: 'execution_conflict' });
  expect(raw.prepare('SELECT id FROM approval_cards').all()).toEqual([]);
  expect(raw.prepare("SELECT event_id FROM run_logs WHERE event_type='retry_approval_waiting'").all()).toEqual([]);
});

it('will not accept a vote or recover a card with altered stored authorization', async () => {
  raw.prepare("UPDATE approval_cards SET approver_ids='00123,attacker', approval_policy='any' WHERE id=?").run(cardId);
  expect((await submit('attacker', 'approve')).status).toBe(409);
  expect((await submit('123', 'approve')).status).toBe(409);
  expect(await selection()).toMatchObject({ status: 'pending', approved_by: '', rejected_by: '' });
  expect(voteRows()).toHaveLength(0);
  await expect(readDecision()).rejects.toMatchObject({ code: 'execution_conflict' });
});


it('checks the UTF-8 byte budget including duplicated JSON fields at the completion limit', () => {
  const decision = { status: 'approved' as const, reviewer: '456', resolvedAt: 1 };
  const overhead = Buffer.byteLength(JSON.stringify(auditedApprovalResult({ ...decision, comment: 'a' }))) - 2;
  const remaining = Math.floor((65_535 - overhead) / 2);
  const comment = '界'.repeat(Math.floor(remaining / 3)) + 'a'.repeat(remaining % 3);
  const result = auditedApprovalResult({ ...decision, comment });
  expect(result).not.toBeNull();
  expect(Buffer.byteLength(JSON.stringify(result))).toBeGreaterThanOrEqual(65_534);
  expect(auditedApprovalResult({ ...decision, comment: comment + 'a' })).toBeNull();
});

it('preserves a directly submitted comment and verifies its JSON-serializable decision exactly', async () => {
  expect((await submit('123', 'approve')).status).toBe(200);
  const comment = '{"note":"Edge numbers","detail":{"minusZero":-0,"overflow":1e1000}}';
  expect((await new ApprovalCardRepository(db).recordAction(cardId, '456', 'approve', comment)).ok).toBe(true);
  const decided = await readDecision();
  if (!decided || decided.status === 'pending') throw new Error('Fixture approval did not resolve');
  const result = { approved: true, reviewer: '456', reviewTime: new Date(decided.resolvedAt * 1000).toISOString(),
    source: 'card-web', comment, note: 'Edge numbers', detail: { minusZero: -0, overflow: Infinity } };
  expect(requireRetryApprovalOutput(decided, JSON.stringify(result))).toEqual(decided);
});


it('does not trust a rewritten checkpoint with a matching substituted card roster', async () => {
  const changed = { ...checkpoint, workflowSnapshot: { id: workflowId, nodes: [target,
    { ...pinnedNode, executor: { ...pinnedNode.executor, approvers: [{ empId: 'attacker' }], approvalPolicy: 'any' } }] } };
  raw.prepare('UPDATE flow_runs SET state_json=? WHERE flow_id=?').run(JSON.stringify(changed), scope.flowId);
  raw.prepare("UPDATE approval_cards SET approver_ids='attacker', approval_policy='any' WHERE id=?").run(cardId);
  expect((await submit('attacker', 'approve')).status).toBe(409);
  expect(await selection()).toMatchObject({ status: 'pending', approved_by: '' });
  expect(voteRows()).toHaveLength(0);
});


it('rejects a terminal vote over a pending card with inconsistent voter evidence', async () => {
  raw.prepare("UPDATE approval_cards SET approved_by='attacker' WHERE id=?").run(cardId);
  const before = await selection();
  expect((await submit('456', 'approve')).status).toBe(409);
  expect(await selection()).toEqual(before);
  expect(voteRows()).toHaveLength(0);
});
