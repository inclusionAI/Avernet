import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readAuditedRetryDagAdmission, requireAuditedRetryDagGrantScope, SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { AUDITED_RETRY_DAG_SCOPE_VERSION as dagVersion } from '../../contracts/audited-retry-dag-scope.js';
import { FlowRetryRequestRepository } from '../flow-retry-request-repository.js';
import { retryCheckpointFixture, nextRetryState, priorRetryState } from './retry-checkpoint.fixture.js';

const first = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', nodeId: 'task', reason: 'cortex-recovery:0123456789abcdef0123456789abcdef' };
const second = { ...first, retryId: 'f65ed644-b6e8-4e51-bff2-589407761d2a' };
const claim = { ...first, claimToken: '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e', engineId: 'bot-a', leaseMs: 60_000, expectedClaimGeneration: 0 };
const definitionDigest = 'a'.repeat(64);
const leafSnapshot = { id: 'wf', nodes: [{ id: 'task', dependsOn: [], executor: { type: 'cli-script' } }] };
const workflowPin = { workflowId: 'wf', workflowDigest: definitionDigest };
const leafPredecessor = { ...priorRetryState, workflowSnapshot: leafSnapshot, workflowPin };
const checkpointState = { ...nextRetryState, workflowSnapshot: leafSnapshot, workflowPin,
  recoveryRetryRequestId: first.retryId, recoveryRetryTargetNodeId: first.nodeId };
const admit = { ...claim, previousEpoch: 2, checkpointJson: JSON.stringify(checkpointState), definitionDigest, nativeRevision: 'rev-12' };
function saveLeafPredecessor(state: unknown, canonical = true) {
  f.raw.prepare('UPDATE flow_runs SET state_json=?, params_json=?').run(canonical ? JSON.stringify(state) : null,
    JSON.stringify({ input: { keep: 7 }, _clawmind_state: JSON.stringify(state) }));
  f.raw.exec('DELETE FROM retry_audit'); // Fixture trigger is reserved for admission effects.
}
let f: ReturnType<typeof retryCheckpointFixture>;
let ledger: SqlAuditedRetryLedger;
beforeEach(() => {
  f = retryCheckpointFixture(); f.seed(); saveLeafPredecessor(leafPredecessor); ledger = new SqlAuditedRetryLedger(f.db);
  f.raw.exec(`CREATE TABLE flow_retry_requests (request_id TEXT COLLATE NOCASE UNIQUE, flow_id TEXT, node_id TEXT,
    reason TEXT, status TEXT, retry_state TEXT, request_fingerprint TEXT, audit_next_seq INTEGER, gmt_create INTEGER, gmt_modified INTEGER,
    admission_fingerprint TEXT, admitted_retry_epoch INTEGER, claim_token TEXT, claim_engine TEXT, lease_expires_at_ms INTEGER,
    attempts INTEGER DEFAULT 0, result_message TEXT, claimed_at INTEGER, options_json TEXT, id INTEGER PRIMARY KEY,
    UNIQUE (flow_id,admitted_retry_epoch));
    CREATE TABLE run_logs (flow_id TEXT,node_id TEXT,level TEXT,source TEXT,message TEXT,timestamp INTEGER,seq INTEGER,
    retry_id TEXT,retry_epoch INTEGER,event_type TEXT,event_id TEXT,retry_seq INTEGER,event_details_json TEXT,
    UNIQUE (flow_id,retry_id,event_id));`);
});
afterEach(async () => { await f.close(); vi.restoreAllMocks(); });
const events = (retryId = first.retryId) => f.raw.prepare('SELECT event_type FROM run_logs WHERE retry_id=? ORDER BY retry_seq').pluck().all(retryId);
const terminalEvent = (retryId = first.retryId) => f.raw.prepare(
  "SELECT event_id, event_details_json FROM run_logs WHERE retry_id=? AND event_type='retry_finished'",
).get(retryId);

describe('readTargetAttempts', () => {
  const scope = { flowId: first.flowId, retryId: first.retryId, engineId: claim.engineId };
  beforeEach(() => {
    f.raw.exec(`DROP TABLE node_executions;
      CREATE TABLE node_executions (flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE,
        node_id TEXT COLLATE NOCASE, attempt INTEGER, status TEXT);`);
  });

  it('returns zero only for no exact matches, then the unpaginated maximum without mutating the ledger', async () => {
    await ledger.register(first); await ledger.claim(claim);
    const insert = f.raw.prepare('INSERT INTO node_executions VALUES (?, ?, ?, ?, ?)');
    insert.run('flow', 'wf', 'TASK', 88, 'succeeded');
    insert.run('FLOW', 'wf', 'task', 99, 'succeeded');
    insert.run('another-flow', 'wf', 'task', 111, 'failed');
    insert.run('flow', 'wf', 'other', 122, 'failed');
    const readRequest = () => f.raw.prepare('SELECT * FROM flow_retry_requests').get();
    const original = { run: f.row(), request: readRequest(), events: events() };
    expect(await ledger.readTargetAttempts(scope)).toEqual({ retryId: first.retryId, maxAttempt: 0 });
    insert.run('flow', 'wf', 'task', 501, 'running');
    for (let attempt = 1; attempt <= 275; attempt++) insert.run('flow', 'wf', 'task', attempt, 'failed');
    expect(await ledger.readTargetAttempts(scope)).toEqual({ retryId: first.retryId, maxAttempt: 501 });
    expect({ run: f.row(), request: readRequest(), events: events() }).toEqual(original);
    expect(f.raw.prepare('SELECT COUNT(*) FROM node_executions').pluck().get()).toBe(280);
  });

  it('requires an exact managed request and the live claimant before admission', async () => {
    await expect(ledger.readTargetAttempts(scope)).rejects.toMatchObject({ code: 'retry_not_found' });
    await ledger.register(first);
    await expect(ledger.readTargetAttempts(scope)).rejects.toMatchObject({ code: 'not_retryable' });
    await ledger.claim(claim);
    f.raw.exec("INSERT INTO flow_runs (flow_id,status,workflow_id,completed_at) VALUES ('other-flow','failed','wf',456)");
    for (const read of [{ ...scope, flowId: 'other-flow' }, { ...scope, retryId: second.retryId }]) {
      await expect(ledger.readTargetAttempts(read)).rejects.toMatchObject({ code: 'retry_not_found' });
    }
    await expect(ledger.readTargetAttempts({ ...scope, flowId: 'FLOW' })).rejects.toMatchObject({ code: 'run_not_found' });
    await expect(ledger.readTargetAttempts({ ...scope, engineId: 'BOT-A' })).rejects.toMatchObject({ code: 'stale_claim' });
    f.raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
    await expect(ledger.readTargetAttempts(scope)).rejects.toMatchObject({ code: 'stale_claim' });
    const nextClaim = { ...claim, claimToken: second.retryId, engineId: 'bot-b', expectedClaimGeneration: 1 };
    await ledger.claim(nextClaim);
    await expect(ledger.readTargetAttempts(scope)).rejects.toMatchObject({ code: 'stale_claim' });
    const newScope = { ...scope, engineId: nextClaim.engineId };
    expect(await ledger.readTargetAttempts(newScope)).toEqual({ retryId: first.retryId, maxAttempt: 0 });
    await ledger.admit({ ...admit, ...nextClaim });
    await expect(ledger.readTargetAttempts(newScope)).rejects.toMatchObject({ code: 'not_retryable' });
  });

  it.each([null, 'not an integer', 0, -1, 3.5, 2_147_483_648])('fails closed on malformed target attempt %s', async malformed => {
    await ledger.register(first); await ledger.claim(claim);
    const insert = f.raw.prepare('INSERT INTO node_executions VALUES (?, ?, ?, ?, ?)');
    insert.run('flow', 'wf', 'task', 12, 'succeeded');
    insert.run('flow', 'wf', 'task', malformed, 'failed');
    await expect(ledger.readTargetAttempts(scope)).rejects.toThrow('Invalid persisted target attempt history');
  });

  it('does not return a maximum for inconsistent workflow history or a malformed target binding', async () => {
    await ledger.register(first); await ledger.claim(claim);
    f.raw.exec("INSERT INTO node_executions VALUES ('flow','WF','task',12,'failed')");
    await expect(ledger.readTargetAttempts(scope)).rejects.toThrow('Invalid persisted target attempt history');
    f.raw.exec("UPDATE flow_retry_requests SET node_id='' WHERE flow_id='flow'");
    await expect(ledger.readTargetAttempts(scope)).rejects.toThrow('Invalid persisted retry preparation scope');
  });
});

function seedActiveWebRetry(status = 'web_claimed') {
  f.raw.prepare(`INSERT INTO flow_retry_requests (request_id, flow_id, status, gmt_create)
    VALUES ('web-retry-11111111-1111-4111-8111-111111111111', 'flow', ?, unixepoch())`).run(status);
}

it.each(['web_pending', 'web_claimed'])('records a competing audited registration as rejected while %s is fresh', async status => {
  seedActiveWebRetry(status);
  const rejection = { status: 'rejected', retryId: first.retryId, retryEpoch: null, claimGeneration: 0 };
  expect(await ledger.register(first)).toEqual(rejection);
  expect(terminalEvent()).toMatchObject({ event_details_json: expect.stringContaining('"errorCode":"retry_already_open"') });
  f.raw.prepare('UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600 WHERE status = ?').run(status);
  expect(await ledger.register(first)).toEqual(rejection); // The original registration replay never changes.
  expect(await ledger.register(second)).toMatchObject({ status: 'received' });
});

it('blocks only fresh audited lease/admission writes and preserves existing claim and admission receipts', async () => {
  await ledger.register(first);
  seedActiveWebRetry(); // Simulate overlap with a writer that registered before the Web fence existed.
  const before = f.row();
  await expect(ledger.claim(claim)).rejects.toMatchObject({ code: 'not_retryable' });
  expect(events()).toEqual(['retry_received']);
  f.raw.exec("UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600 WHERE status = 'web_claimed'");
  const claimReceipt = await ledger.claim(claim);
  f.raw.exec("UPDATE flow_retry_requests SET gmt_create = unixepoch() WHERE status = 'web_claimed'");
  expect(await ledger.claim(claim)).toEqual(claimReceipt);
  await expect(ledger.admit(admit)).rejects.toMatchObject({ code: 'not_retryable' });
  expect(f.row()).toEqual(before);
  expect(events()).toEqual(['retry_received', 'retry_claimed']);
  f.raw.exec("UPDATE flow_retry_requests SET gmt_create = unixepoch() - 600 WHERE status = 'web_claimed'");
  expect(await ledger.admit(admit)).toMatchObject({ status: 'admitted', retryEpoch: 3 });
  const admitted = f.row();
  f.raw.exec("UPDATE flow_retry_requests SET gmt_create = unixepoch() WHERE status = 'web_claimed'");
  expect(await ledger.admit(admit)).toMatchObject({ status: 'already_admitted', retryEpoch: 3 });
  expect(f.row()).toEqual(admitted);
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted']);
});

it('registers once and hides the same v2 request from legacy mailbox callers', async () => {
  const receipt = { status: 'received', retryId: first.retryId, retryEpoch: null, claimGeneration: 0 };
  expect(await ledger.register(first)).toEqual(receipt);
  expect(await ledger.register(first)).toEqual(receipt);
  await expect(ledger.register({ ...first, nodeId: 'other' })).rejects.toMatchObject({ code: 'identity_conflict' });
  expect(events()).toEqual(['retry_received']);
  const legacy = new FlowRetryRequestRepository(f.db);
  expect(await legacy.claimPending(1, 60, 'legacy', 0)).toEqual([]);
  expect(await legacy.complete(first.retryId, true, 'ok')).toBe(false);
  expect(await legacy.release(first.retryId)).toBe(false);
  await expect(legacy.create({ requestId: 'legacy', flowId: first.flowId })).rejects.toThrow('already open');
});

it('allocates a single epoch, logs competing requests, and preserves later checkpoint on replay', async () => {
  const results = await Promise.all([ledger.register(first), ledger.register(second)]);
  expect(results.map(r => [r.status, r.claimGeneration])).toEqual([['received', 0], ['rejected', 0]]);
  expect(events(second.retryId)).toEqual(['retry_received', 'retry_rejected', 'retry_finished']);
  expect(terminalEvent(second.retryId)).toEqual({
    event_id: '923c2cb8d8bacc8d757868099be1181042db5328be66a7b1a3e9b0501d13c8d9',
    event_details_json: '{"errorCode":"retry_already_open","retryOutcome":"rejected","targetNodeOutcome":"not_started","workflowOutcome":"not_started"}',
  });
  const claimReceipt = await ledger.claim(claim);
  expect(claimReceipt).toEqual({ retryId: first.retryId, claimGeneration: 1, leaseExpiresAtMs: expect.any(Number) });
  expect(await ledger.claim(claim)).toEqual(claimReceipt);
  expect(await ledger.admit(admit)).toEqual({ status: 'admitted', retryId: first.retryId, retryEpoch: 3 });
  expect(await ledger.register(first)).toEqual({ status: 'admitted', retryId: first.retryId, retryEpoch: 3, claimGeneration: 1 });
  f.raw.prepare('UPDATE flow_runs SET state_json = ?').run('{"progress":"not overwritten"}');
  expect(await ledger.admit(admit)).toEqual({ status: 'already_admitted', retryId: first.retryId, retryEpoch: 3 });
  await expect(ledger.admit({ ...admit, definitionDigest: 'b'.repeat(64) })).rejects.toMatchObject({ code: 'identity_conflict' });
  expect(f.row()).toMatchObject({ retry_epoch: 3, status: 'running', started_at: 123, state_json: '{"progress":"not overwritten"}' });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted']);
});

it('fences an expired claim after a new owner takes over', async () => {
  await ledger.register(first); await ledger.claim(claim);
  f.raw.prepare('UPDATE flow_retry_requests SET lease_expires_at_ms=1').run();
  const newClaim = { ...claim, engineId: 'bot-b', claimToken: second.retryId, expectedClaimGeneration: 1 };
  await ledger.claim(newClaim);
  await expect(ledger.admit(admit)).rejects.toMatchObject({ code: 'stale_claim' });
  await expect(ledger.admit({ ...admit, claimToken: newClaim.claimToken })).rejects.toMatchObject({ code: 'stale_claim' });
  expect(await ledger.admit({ ...admit, ...newClaim })).toMatchObject({ status: 'admitted' });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted']);
});

it('CAS-fences A after B expires; only the exact current live claim can replay', async () => {
  await ledger.register(first);
  await expect(ledger.claim({ ...claim, expectedClaimGeneration: 1 })).rejects.toMatchObject({ code: 'stale_claim' });
  const a = await ledger.claim(claim);
  expect(await ledger.claim(claim)).toEqual(a);
  await expect(ledger.claim({ ...claim, engineId: 'bot-b' })).rejects.toMatchObject({ code: 'stale_claim' });
  await expect(ledger.claim({ ...claim, leaseMs: 90_000 })).rejects.toMatchObject({ code: 'stale_claim' });
  await expect(ledger.claim({ ...claim, expectedClaimGeneration: 1 })).rejects.toMatchObject({ code: 'stale_claim' });
  const expire = f.raw.prepare('UPDATE flow_retry_requests SET lease_expires_at_ms = 1 WHERE request_id = ?');
  expire.run(first.retryId);
  const claimB = { ...claim, engineId: 'bot-b', claimToken: second.retryId, expectedClaimGeneration: 1 };
  const b = await ledger.claim(claimB);
  expect(b).toEqual({ retryId: first.retryId, claimGeneration: 2, leaseExpiresAtMs: expect.any(Number) });
  expect(await ledger.claim(claimB)).toEqual(b);
  expect(await ledger.register(first)).toEqual({ status: 'claimed', retryId: first.retryId, retryEpoch: null, claimGeneration: 2 });
  expire.run(first.retryId);
  await expect(ledger.claim(claim)).rejects.toMatchObject({ code: 'stale_claim' });
  await expect(ledger.claim(claimB)).rejects.toMatchObject({ code: 'stale_claim' });
  await expect(ledger.claim({ ...claimB, expectedClaimGeneration: 2 })).rejects.toMatchObject({ code: 'stale_claim' });
  expect(f.raw.prepare('SELECT claim_engine, attempts, lease_expires_at_ms FROM flow_retry_requests').get())
    .toEqual({ claim_engine: 'bot-b', attempts: 2, lease_expires_at_ms: 1 });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_claimed']);
  const c = await ledger.claim({ ...claim, engineId: 'bot-c', claimToken: '068076bd-2773-4224-a407-b107928df3ee', expectedClaimGeneration: 2 });
  expect(c).toEqual({ retryId: first.retryId, claimGeneration: 3, leaseExpiresAtMs: expect.any(Number) });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_claimed', 'retry_claimed']);
});

it('consumes one generation for competing claims and does not overflow the signed INT limit', async () => {
  await ledger.register(first);
  for (const invalid of [-1, 1.5, 2_147_483_647, NaN]) {
    await expect(ledger.claim({ ...claim, expectedClaimGeneration: invalid })).rejects.toMatchObject({ code: 'invalid_request' });
  }
  const competitor = { ...claim, engineId: 'bot-b', claimToken: second.retryId };
  const concurrent = await Promise.allSettled([ledger.claim(claim), ledger.claim(competitor)]);
  expect(concurrent.filter(r => r.status === 'fulfilled')).toHaveLength(1);
  expect(concurrent.filter(r => r.status === 'rejected')).toEqual([{ status: 'rejected', reason: expect.objectContaining({ code: 'stale_claim' }) }]);
  f.raw.prepare('UPDATE flow_retry_requests SET attempts=2147483646,lease_expires_at_ms=1').run();
  const last = { ...claim, engineId: 'bot-c', claimToken: '068076bd-2773-4224-a407-b107928df3ee', expectedClaimGeneration: 2_147_483_646 };
  const receipt = await ledger.claim(last);
  expect(receipt.claimGeneration).toBe(2_147_483_647);
  expect(await ledger.claim(last)).toEqual(receipt);
  expect(await ledger.register(first)).toMatchObject({ claimGeneration: 2_147_483_647 });
  await expect(ledger.claim({ ...last, expectedClaimGeneration: receipt.claimGeneration })).rejects.toMatchObject({ code: 'invalid_request' });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_claimed']);
});

it('rolls back the checkpoint and binding when audit persistence fails', async () => {
  await ledger.register(first); await ledger.claim(claim); const before = f.row();
  f.raw.exec(`CREATE TRIGGER reject_audit BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_admitted'
      BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END;`);
  await expect(ledger.admit(admit)).rejects.toThrow('audit unavailable');
  expect(f.row()).toEqual(before);
  expect(f.raw.prepare('SELECT retry_state,admitted_retry_epoch,audit_next_seq FROM flow_retry_requests').get())
    .toEqual({ retry_state: 'claimed', admitted_retry_epoch: null, audit_next_seq: 3 });
  expect(events()).toEqual(['retry_received', 'retry_claimed']);
});

it('records a terminal rejection for an owned stale checkpoint without reopening the run', async () => {
  await ledger.register(first); await ledger.claim(claim);
  f.raw.prepare('UPDATE flow_runs SET retry_epoch=3').run();
  await expect(ledger.admit(admit)).rejects.toMatchObject({ code: 'epoch_conflict' });
  expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_admission_failed', 'retry_finished']);
  expect(f.row()).toMatchObject({ status: 'failed', completed_at: 456 });
  expect(await ledger.register(first)).toMatchObject({ status: 'rejected' });
});

const finishedRejection = ['retry_received', 'retry_claimed', 'retry_admission_failed', 'retry_finished'];
it.each([
  ['epoch-only', { retryEpoch: 3 }],
  ['missing workflow', { ...checkpointState, workflowId: undefined }],
  ['missing retry identity', { ...checkpointState, recoveryRetryRequestId: undefined }],
  ['missing target identity', { ...checkpointState, recoveryRetryTargetNodeId: undefined }],
  ['wrong workflow', { ...checkpointState, workflowId: 'WF' }],
  ['wrong retry identity', { ...checkpointState, recoveryRetryRequestId: second.retryId }],
  ['wrong target identity', { ...checkpointState, recoveryRetryTargetNodeId: 'TASK' }],
  ['wrong epoch', { ...checkpointState, retryEpoch: 2 }],
])('audits an authorized %s checkpoint rejection without mutating the original run', async (_case, checkpoint) => {
  await ledger.register(first); await ledger.claim(claim);
  const before = f.row();
  await expect(ledger.admit({ ...admit, checkpointJson: JSON.stringify(checkpoint) })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  expect(f.row()).toEqual(before);
  expect(f.raw.prepare('SELECT COUNT(*) FROM retry_audit').pluck().get()).toBe(0);
  expect(events()).toEqual(finishedRejection);
  expect(f.raw.prepare("SELECT event_details_json FROM run_logs WHERE event_type='retry_admission_failed'").pluck().all())
    .toEqual(['{"code":"checkpoint_conflict","previousEpoch":2}']);
  expect(terminalEvent()).toEqual({
    event_id: '63014fbeb0f76be45d627ad5af6b2a70b58eb94da94bfa4b139c4711f35a21e4',
    event_details_json: '{"errorCode":"checkpoint_conflict","retryOutcome":"rejected","targetNodeOutcome":"not_started","workflowOutcome":"not_started"}',
  });
  expect(await ledger.register(first)).toEqual({ status: 'rejected', retryId: first.retryId, retryEpoch: null, claimGeneration: 1 });
  await expect(ledger.admit(admit)).rejects.toMatchObject({ code: 'stale_claim' });
  expect(events()).toEqual(finishedRejection);
});

describe('v2 leaf admission from the locked canonical pin', () => {
  const script = leafSnapshot.nodes[0];
  const child = { id: 'child', dependsOn: ['task'], executor: { type: 'cli-script' } };
  it.each([
    { name: 'target with a downstream node', patch: { workflowSnapshot: { ...leafSnapshot, nodes: [script, child] } } },
    { name: 'non-script target', patch: { workflowSnapshot: { ...leafSnapshot, nodes: [{ ...script, executor: { type: 'embedded-agent' } }] } } },
    { name: 'target absent from the pin', patch: { workflowSnapshot: { ...leafSnapshot, nodes: [{ ...script, id: 'other' }] } } },
    { name: 'target not previously failed', patch: { nodeStates: { task: { status: 'succeeded' } } } },
    { name: 'target absent from the predecessor states', patch: { nodeStates: {} } },
    { name: 'different saved digest', patch: { workflowPin: { ...workflowPin, workflowDigest: 'b'.repeat(64) } } },
    { name: 'missing saved pin', patch: { workflowPin: undefined } },
    { name: 'embedded-only predecessor', patch: {}, canonical: false },
  ])('rejects $name even when the caller agrees with the saved snapshot and pin', async test => {
    const saved = { ...leafPredecessor, ...test.patch };
    saveLeafPredecessor(saved, !('canonical' in test) || test.canonical);
    await ledger.register(first); await ledger.claim(claim);
    const before = f.row();
    await expect(ledger.admit({ ...admit, checkpointJson: JSON.stringify({ ...checkpointState,
      workflowSnapshot: saved.workflowSnapshot, workflowPin: saved.workflowPin }) })).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row()).toEqual(before);
    expect(events()).toEqual(finishedRejection);
    expect(f.raw.prepare('SELECT COUNT(*) FROM retry_audit').pluck().get()).toBe(0);
  });

  it.each([
    { workflowSnapshot: { ...leafSnapshot, nodes: [{ ...script, phase: 'replacement' }] } },
    { workflowPin: { ...workflowPin, source: 'replacement' } },
    { nodeStates: { task: { status: 'succeeded' } } },
  ])('rejects a substituted pin/snapshot or a non-pending target even for a valid saved leaf', async patch => {
    await ledger.register(first); await ledger.claim(claim);
    const before = f.row();
    await expect(ledger.admit({ ...admit, checkpointJson: JSON.stringify({ ...checkpointState, ...patch }) }))
      .rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row()).toEqual(before);
    expect(events()).toEqual(finishedRejection);
  });
});

it("cannot close someone else's retry with an invalid checkpoint; rejection is atomic with both audit writes", async () => {
  await ledger.register(first); await ledger.claim(claim);
  const malformed = { ...admit, checkpointJson: '{' };
  await expect(ledger.admit({ ...malformed, claimToken: second.retryId })).rejects.toMatchObject({ code: 'stale_claim' });
  expect(events()).toEqual(['retry_received', 'retry_claimed']);
  const before = f.row();
  f.raw.exec(`CREATE TRIGGER reject_terminal BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_finished'
    BEGIN SELECT RAISE(ABORT, 'terminal audit unavailable'); END;`);
  await expect(ledger.admit(malformed)).rejects.toThrow('terminal audit unavailable');
  expect(f.row()).toEqual(before);
  expect(events()).toEqual(['retry_received', 'retry_claimed']);
  expect(await ledger.register(first)).toMatchObject({ status: 'claimed', claimGeneration: 1 });
  f.raw.exec('DROP TRIGGER reject_terminal');
  await expect(ledger.admit(malformed)).rejects.toMatchObject({ code: 'checkpoint_conflict' });
  expect(events()).toEqual(finishedRejection);
});

describe('opt-in audited static DAG preparation and admission', () => {
  const snapshot = { id: 'wf', outputs: { decision: 'nodeOutput.approval.decision' }, nodes: [
    { id: 'approval', phase: 'review', dependsOn: ['task', 'kept'],
      executor: { type: 'approval', approvalType: 'HUMAN_CONFIRM', delivery: { private: { primary: 'card-web' } },
        approvers: [{ no: '600' }, { empId: '601' }], approvalPolicy: 'all' },
      branchId: 'review-branch', outputContract: { required: ['decision'] } },
    { id: 'agent', phase: 'finish', dependsOn: ['task'], executor: { type: 'embedded-agent' } },
    { id: 'task', phase: 'work', dependsOn: ['kept'], executor: { type: 'cli-script' } },
    { id: 'kept', phase: 'setup', dependsOn: [], executor: { type: 'cli-script' } },
  ] };
  const recoveryRetryScope = { version: dagVersion, nodeIds: ['task', 'approval', 'agent'] };
  const release = { workflowId: 'wf', packId: 'fixture-pack', workflowVersion: 2, deployNumber: 4, tagName: 'deploy/wf/#4' };
  const originalDagState = () => ({
    workflowId: release.workflowId, workflowVersion: release.workflowVersion, workflowSnapshot: structuredClone(snapshot),
    workflowPin: { ...release, source: 'deploy-history', workflowDigest: 'deploy:2:4' },
    retryEpoch: 2, recoveryEpoch: 2, recoveryRetryRequestId: second.retryId, recoveryRetryTargetNodeId: 'kept',
    currentPhase: 'errored', businessStatus: 'FAILED', retryStartedAtMs: 10, executionMode: 'private',
    input: { text: 'original input' }, params: { ref: 'original' }, runInitiator: { id: 'original operator' },
    env: 'test', tag: 'original tag', originSessionKey: 'original session', activeNodes: [],
    actionOutputs: { kept: { value: 7 } }, workflowData: { counter: 2 }, futureRuntime: { retained: ['value'] },
    subworkflowFanouts: {}, nodeStates: {
      task: { status: 'failed', attempts: 5, manualRetries: 1, executionId: '20000000-0000-0000-0000-000000000001', error: 'original error' },
      approval: { status: 'blocked', attempts: 0 },
      agent: { status: 'pending' },
      kept: { status: 'succeeded', attempts: 50, result: { nested: { answer: 'original' } }, completedAt: 132 },
    },
  });
  const dagCheckpoint = (original = originalDagState()) => {
    const checkpoint = { ...structuredClone(original), recoveryEpoch: 3, recoveryRetryRequestId: first.retryId,
      recoveryRetryTargetNodeId: first.nodeId, recoveryRetryScope: structuredClone(recoveryRetryScope),
      currentPhase: 'work', businessStatus: 'RUNNING', retryStartedAtMs: 20,
      nodeStates: {
        task: { status: 'pending', attempts: 6, executionId: '10000000-0000-0000-0000-000000000001', phase: 'work', executor: 'cli-script', manualRetries: 2 },
        approval: { status: 'pending', attempts: 12, executionId: '10000000-0000-0000-0000-000000000002', phase: 'review', executor: 'approval' },
        agent: { status: 'pending', attempts: 1, executionId: '10000000-0000-0000-0000-000000000003', phase: 'finish', executor: 'embedded-agent' },
        kept: structuredClone(original.nodeStates.kept),
      },
    };
    if (Object.hasOwn(original, 'retryEpoch')) checkpoint.retryEpoch = 3;
    return checkpoint;
  };
  function saveOriginal(original: string | null, embedded?: unknown) {
    f.raw.prepare('UPDATE flow_runs SET state_json = ?, params_json = ?').run(original, JSON.stringify({
      input: { keep: 7 }, ...(embedded !== undefined && { _clawmind_state: embedded }),
    }));
    f.raw.exec('DELETE FROM retry_audit'); // ignore the fixture setup write
  }
  const admissionInput = (checkpoint = dagCheckpoint()) => ({ ...admit, checkpointJson: JSON.stringify(checkpoint) });
  const request = { flowId: first.flowId, retryId: first.retryId, engineId: claim.engineId };
  const readScope = { ...request, targetNodeId: first.nodeId, retryEpoch: 3 };
  const admissionRows = () => ['flow_runs', 'flow_retry_requests', 'run_logs']
    .map(table => f.raw.prepare(`SELECT * FROM ${table} ORDER BY rowid`).all());
  function setup() {
    let enabled = true;
    const profile = {
      forFlow: (flowId: string) => enabled && flowId === first.flowId
        ? { ...release, engineId: claim.engineId, definitionDigest: admit.definitionDigest } : undefined,
      resolvePinnedSnapshot: vi.fn(async (_input: { workflowId: string; definitionDigest: string }) => structuredClone(snapshot)),
    };
    const dagLedger = new SqlAuditedRetryLedger(f.db, profile);
    return { profile, dagLedger, disable: () => { enabled = false; } };
  }
  beforeEach(() => {
    const original = JSON.stringify(originalDagState());
    saveOriginal(original, original);
    f.raw.exec(`DROP TABLE node_executions;
      CREATE TABLE node_executions (flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE,
        node_id TEXT COLLATE NOCASE, attempt INTEGER, status TEXT);
      INSERT INTO node_executions VALUES ('flow','wf','task',5,'failed'), ('flow','wf','TASK',55,'failed'),
        ('FLOW','wf','task',77,'failed'), ('flow','wf','approval',11,'blocked'), ('flow','wf','kept',50,'succeeded');`);
  });

  it.each([
      { approvers: '{{input.approvers}}' },
      { approvers: [{ empId: '{{input.owner}}' }] },
      { approvers: [{ no: 'owner-{{input.id}}' }] },
      { approvers: [{ empId: '{{sessionKey}}', no: '600' }] },
      { approvers: [{ empId: '0600' }, { no: '600' }] },
      { approvers: [] },
      { approvers: [{ empId: 600 }] },
      { approvers: [{ no: ' 600 ' }] },
      { approvalPolicy: 'majority' },
      { approvalPolicy: null },
      { approvalType: 'HUMAN_REVIEW' },
      { delivery: { group: { primary: 'card-web' } } },
  ])('preflight rejects unsupported approval authorization before attempt history or admission: %j', async patch => {
    const { dagLedger, profile } = setup();
    // Both the run and its trusted release genuinely contain this definition.
    const original = originalDagState();
    Object.assign(original.workflowSnapshot.nodes[0]!.executor, patch);
    const bytes = JSON.stringify(original);
    saveOriginal(bytes, bytes);
    profile.resolvePinnedSnapshot.mockResolvedValue(original.workflowSnapshot);
    await dagLedger.register(first); await dagLedger.claim(claim);
    const before = admissionRows();
    await expect(dagLedger.prepareDag(request)).rejects.toMatchObject({ code: 'not_retryable' });
    expect(admissionRows()).toEqual(before);
    await expect(dagLedger.admitDag(admissionInput(dagCheckpoint(original)))).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row().state_json).toBe(bytes);
    expect(events()).toEqual(finishedRejection);
  });

  it('does not prepare or admit an affected private approval in a group run', async () => {
    const { dagLedger } = setup();
    const original = { ...originalDagState(), executionMode: 'group' };
    const bytes = JSON.stringify(original);
    saveOriginal(bytes, bytes);
    await dagLedger.register(first); await dagLedger.claim(claim);
    await expect(dagLedger.prepareDag(request)).rejects.toMatchObject({ code: 'not_retryable' });
    await expect(dagLedger.admitDag(admissionInput(dagCheckpoint(original)))).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row().state_json).toBe(bytes);
  });

  it('keeps an already-settled approval with historical templated identities outside the preflight', async () => {
    const { dagLedger, profile } = setup();
    const original = originalDagState();
    Object.assign(original.workflowSnapshot.nodes.find(node => node.id === 'kept')!.executor,
      { type: 'approval', approvers: '{{input.oldApprovers}}' });
    const bytes = JSON.stringify(original);
    saveOriginal(bytes, bytes);
    profile.resolvePinnedSnapshot.mockResolvedValue(original.workflowSnapshot);
    await dagLedger.register(first); await dagLedger.claim(claim);
    await expect(dagLedger.prepareDag(request)).resolves.toMatchObject({ recoveryRetryScope });
    await expect(dagLedger.admitDag(admissionInput(dagCheckpoint(original)))).resolves.toMatchObject({ status: 'admitted' });
  });

  it('serves only the live claimant and returns all exact mutable maxima, without a write or caller graph', async () => {
    const { dagLedger, profile } = setup();
    await dagLedger.register(first);
    await expect(dagLedger.prepareDag(request)).rejects.toMatchObject({ code: 'not_retryable' });
    await dagLedger.claim(claim);
    await expect(dagLedger.prepareDag({ ...request, engineId: 'different-owner' })).rejects.toMatchObject({ code: 'stale_claim' });
    expect(profile.resolvePinnedSnapshot).not.toHaveBeenCalled();
    const before = f.row();
    await expect(dagLedger.prepareDag(request)).resolves.toEqual({ retryId: first.retryId, recoveryRetryScope,
      nodeMaxAttempts: { task: 5, approval: 11, agent: 0 } });
    expect(profile.resolvePinnedSnapshot).toHaveBeenCalledExactlyOnceWith({ workflowId: 'wf', definitionDigest: admit.definitionDigest });
    expect(f.row()).toEqual(before);
    expect(events()).toEqual(['retry_received', 'retry_claimed']);
    f.raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
    await expect(dagLedger.prepareDag(request)).rejects.toMatchObject({ code: 'stale_claim' });
  });

  it('requires opt-in and the assigned digest, and keeps disabled legacy and DAG admissions separate', async () => {
    const { dagLedger, profile } = setup();
    await ledger.register(first); await ledger.claim(claim);
    const before = f.row();
    await expect(ledger.prepareDag(request)).rejects.toMatchObject({ code: 'not_retryable' });
    await expect(ledger.admitDag(admissionInput())).rejects.toMatchObject({ code: 'not_retryable' });
    await expect(dagLedger.admit(admissionInput())).rejects.toMatchObject({ code: 'not_retryable' });
    await expect(dagLedger.admitDag({ ...admissionInput(), definitionDigest: 'b'.repeat(64) })).rejects.toMatchObject({ code: 'not_retryable' });
    expect(profile.resolvePinnedSnapshot).not.toHaveBeenCalled();
    expect(f.row()).toEqual(before);
    expect(events()).toEqual(['retry_received', 'retry_claimed']);
    // Even outside a DAG profile, the old path cannot admit a DAG manifest.
    await expect(ledger.admit(admissionInput())).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row()).toEqual(before);
  });

  it('commits exact prepared bytes and durable scope/bindings, and verifies an active grant profile', async () => {
    const { dagLedger, profile, disable } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    const input = admissionInput();
    const receipt = { retryId: first.retryId, retryEpoch: 3 };
    await expect(dagLedger.admitDag(input)).resolves.toEqual({ ...receipt, status: 'admitted' });
    const grant = () => ({ ...readScope, workflowId: 'wf', checkpointJson: f.row().state_json as string });
    const expected = {
      definitionDigest: admit.definitionDigest, recoveryRetryScope,
      initialBindings: [
        { nodeId: 'task', attempt: 6, executionId: dagCheckpoint().nodeStates.task.executionId, executorKind: 'cli-script' },
        { nodeId: 'approval', attempt: 12, executionId: dagCheckpoint().nodeStates.approval.executionId, executorKind: 'approval' },
        { nodeId: 'agent', attempt: 1, executionId: dagCheckpoint().nodeStates.agent.executionId, executorKind: 'embedded-agent' },
      ],
    };
    expect(f.row()).toMatchObject({ state_json: input.checkpointJson, retry_epoch: 3, status: 'running' });
    expect(JSON.parse(f.row().params_json as string)).toEqual({ input: { keep: 7 }, _clawmind_state: input.checkpointJson });
    const changedPack = { ...profile, forFlow: () => ({ ...profile.forFlow(first.flowId)!, packId: 'different-pack' }) };
    await expect(new SqlAuditedRetryLedger(f.db, changedPack).admitDag(input)).rejects.toMatchObject({ code: 'identity_conflict' });
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant(), changedPack))).rejects.toMatchObject({ code: 'execution_conflict' });
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant(), profile))).resolves.toEqual(expected);
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant()))).rejects.toMatchObject({ code: 'not_retryable' });
    profile.resolvePinnedSnapshot.mockResolvedValueOnce({ ...snapshot, nodes: snapshot.nodes.toReversed() });
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant(), profile))).rejects.toMatchObject({ code: 'execution_conflict' });
    f.raw.prepare('UPDATE flow_runs SET state_json = ?').run(input.checkpointJson + ' ');
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant(), profile))).rejects.toMatchObject({ code: 'execution_conflict' });
    // Historical replay attests the original input but must never restore it over progress.
    f.raw.exec("UPDATE flow_runs SET status='failed',completed_at=702; UPDATE flow_retry_requests SET retry_state='failed'");
    const beforeReplay = admissionRows();
    await expect(dagLedger.admitDag(input)).resolves.toEqual({ ...receipt, status: 'already_admitted' });
    await expect(dagLedger.admit(input)).rejects.toMatchObject({ code: 'identity_conflict' });
    await expect(dagLedger.admitDag({ ...input, checkpointJson: input.checkpointJson + ' ' })).rejects.toMatchObject({ code: 'identity_conflict' });
    await expect(dagLedger.admitDag({ ...input, nativeRevision: 'changed-revision' })).rejects.toMatchObject({ code: 'identity_conflict' });
    await expect(f.db.transaction(tx => readAuditedRetryDagAdmission(tx, readScope))).resolves.toEqual(expected);
    expect(admissionRows()).toEqual(beforeReplay);
    const preparation = f.raw.prepare("SELECT event_details_json FROM run_logs WHERE event_type='retry_preparation_confirmed'").pluck().get() as string;
    expect(preparation).not.toContain(input.nativeRevision);
    expect(JSON.parse(preparation)).toMatchObject({ nativeRevisionDigest: createHash('sha256').update(input.nativeRevision).digest('hex') });
    f.raw.prepare('UPDATE flow_runs SET state_json = ?').run(input.checkpointJson);
    disable();
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, grant(), profile))).rejects.toMatchObject({ code: 'not_retryable' });
    expect(events()).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_confirmed', 'retry_admitted']);
  });

  it('fails closed if the DAG authority is deleted from the admission event', async () => {
    const { dagLedger, profile } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim); await dagLedger.admitDag(admissionInput());
    const narrowed = JSON.stringify({ previousEpoch: 2, definitionDigest: admit.definitionDigest });
    f.raw.prepare("UPDATE run_logs SET event_details_json=? WHERE event_type='retry_admitted'").run(narrowed);
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, {
      ...readScope, workflowId: 'wf', checkpointJson: f.row().state_json as string,
    }, profile))).rejects.toMatchObject({ code: 'execution_conflict' });
  });

  it('keeps valid older leaf evidence recognizable independently of the DAG profile', async () => {
    saveLeafPredecessor(leafPredecessor);
    await ledger.register(first); await ledger.claim(claim); await ledger.admit(admit);
    await expect(f.db.transaction(tx => requireAuditedRetryDagGrantScope(tx, {
      ...readScope, workflowId: 'wf', checkpointJson: f.row().state_json as string,
    }))).resolves.toBeNull();
  });

  it('does not accept an earlier unbound DAG fingerprint as admission evidence or backfill it on replay', async () => {
    const { dagLedger } = setup();
    const input = admissionInput();
    await dagLedger.register(first); await dagLedger.claim(claim); await dagLedger.admitDag(input);
    const oldFingerprint = createHash('sha256').update(JSON.stringify([dagVersion, input.previousEpoch,
      input.checkpointJson, input.definitionDigest, input.nativeRevision])).digest('hex');
    const query = f.raw.prepare("SELECT event_details_json FROM run_logs WHERE event_type='retry_preparation_confirmed'");
    const detail = JSON.parse(query.pluck().get() as string);
    delete detail.nativeRevisionDigest;
    f.raw.prepare('UPDATE flow_retry_requests SET admission_fingerprint=?').run(oldFingerprint);
    f.raw.prepare("UPDATE run_logs SET event_details_json=? WHERE event_type='retry_preparation_confirmed'").run(JSON.stringify(detail));
    const before = admissionRows();
    await expect(dagLedger.admitDag(input)).rejects.toMatchObject({ code: 'execution_conflict' });
    await expect(f.db.transaction(tx => readAuditedRetryDagAdmission(tx, readScope))).rejects.toMatchObject({ code: 'execution_conflict' });
    expect(admissionRows()).toEqual(before);
  });

  async function expectPreservationRejection(dagLedger: SqlAuditedRetryLedger, checkpoint = dagCheckpoint()) {
    const before = f.row();
    await expect(dagLedger.admitDag(admissionInput(checkpoint))).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row()).toEqual(before);
    expect(f.raw.prepare('SELECT COUNT(*) FROM retry_audit').pluck().get()).toBe(0);
    expect(events()).toEqual(finishedRejection);
    expect(f.raw.prepare('SELECT retry_state, admitted_retry_epoch, admission_fingerprint FROM flow_retry_requests').get())
      .toEqual({ retry_state: 'rejected', admitted_retry_epoch: null, admission_fingerprint: null });
    expect(f.raw.prepare("SELECT event_details_json FROM run_logs WHERE event_type='retry_admission_failed'").pluck().get())
      .toBe('{"code":"checkpoint_conflict","previousEpoch":2}');
  }

  it.each<[string, (checkpoint: ReturnType<typeof dagCheckpoint>) => void]>([
    ['kept status', c => { c.nodeStates.kept.status = 'skipped'; }],
    ['nested kept result', c => { c.nodeStates.kept.result.nested.answer = 'swapped'; }],
    ['kept completion metadata', c => { Reflect.deleteProperty(c.nodeStates.kept, 'completedAt'); }],
    ['input', c => { c.input.text = 'swapped'; }],
    ['params', c => { c.params.ref = 'swapped'; }],
    ['launch attribution', c => { c.runInitiator.id = 'swapped'; }],
    ['session attribution', c => { Reflect.deleteProperty(c, 'originSessionKey'); }],
    ['populated run marker', c => { c.env = 'prod'; }],
    ['populated runtime data', c => { Object.assign(c, { actionOutputs: {} }); }],
    ['nonliteral default', c => { Object.assign(c, { llmEvaluations: { forged: true } }); }],
    ['unknown metadata deletion', c => { Reflect.deleteProperty(c, 'futureRuntime'); }],
    ['unknown metadata addition', c => { Object.assign(c, { futureOverride: { enabled: true } }); }],
    ['retained fanout metadata deletion', c => { Reflect.deleteProperty(c, 'subworkflowFanouts'); }],
    ['pin digest', c => { c.workflowPin.workflowDigest = 'b'.repeat(64); }],
    ['phase other than the pinned target phase', c => { c.currentPhase = 'review'; }],
    ['forged business status', c => { c.businessStatus = 'SUCCEEDED'; }],
    ['missing recovery epoch', c => { Reflect.deleteProperty(c, 'recoveryEpoch'); }],
    ['dropped retry epoch alias', c => { Reflect.deleteProperty(c, 'retryEpoch'); }],
    ['invalid start time', c => { c.retryStartedAtMs = -1; }],
    ['forged pending result', c => { Object.assign(c.nodeStates.task, { result: { forged: true } }); }],
    ['forged pending executor', c => { c.nodeStates.approval.executor = 'cli-script'; }],
    ['forged pending phase', c => { c.nodeStates.approval.phase = 'work'; }],
    ['invalid manual retry counter', c => { c.nodeStates.task.manualRetries = 1; }],
    ['reused execution ID', c => { c.nodeStates.task.executionId = originalDagState().nodeStates.task.executionId; }],
  ])('rejects a submitted change to %s without writing either checkpoint', async (_name, mutate) => {
    const { dagLedger } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    const checkpoint = dagCheckpoint();
    mutate(checkpoint);
    await expectPreservationRejection(dagLedger, checkpoint);
  });

  it.each<[string, (original: ReturnType<typeof originalDagState>) => void]>([
    ['a different original workflow output', s => { s.workflowSnapshot.outputs.decision = 'nodeOutput.kept.decision'; }],
    ['a missing original snapshot', s => { Reflect.deleteProperty(s, 'workflowSnapshot'); }],
    ['an originally succeeded target', s => { s.nodeStates.task.status = 'succeeded'; }],
    ['an original roster hole hidden by an extra node', s => {
      Reflect.deleteProperty(s.nodeStates, 'agent');
      Object.assign(s.nodeStates, { unexpected: { status: 'pending' } });
    }],
    ['a higher original checkpoint attempt', s => { s.nodeStates.approval.attempts = 13; }],
    ['a different original workflow identity', s => { s.workflowId = 'another-wf'; }],
    ['a different original epoch', s => { s.retryEpoch = s.recoveryEpoch = 1; }],
    ['an original active node', s => { Object.assign(s, { activeNodes: ['agent'] }); }],
    ['populated original dynamic templates', s => { Object.assign(s, { dynamicTemplates: { synthetic: {} } }); }],
    ['malformed original runtime metadata', s => { Object.assign(s, { runtimeNodeMeta: ['must not be erased'] }); }],
  ])('rejects %s even when the submitted checkpoint agrees with the independent pin', async (_name, mutate) => {
    const { dagLedger } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    await dagLedger.prepareDag(request);
    const original = originalDagState();
    mutate(original);
    const serialized = JSON.stringify(original);
    saveOriginal(serialized, serialized);
    await expectPreservationRejection(dagLedger);
  });

  it.each(['disagreeing mirror', 'malformed mirror', 'null mirror', 'malformed canonical', 'embedded-only'])
    ('fails closed on a %s', async variant => {
      const { dagLedger } = setup();
      await dagLedger.register(first); await dagLedger.claim(claim);
      const original = originalDagState();
      const canonical = JSON.stringify(original);
      if (variant === 'disagreeing mirror') saveOriginal(canonical, { ...original, input: { text: 'mirror only' } });
      if (variant === 'malformed mirror') saveOriginal(canonical, '{');
      if (variant === 'null mirror') saveOriginal(canonical, null);
      if (variant === 'malformed canonical') saveOriginal('{', original);
      if (variant === 'embedded-only') saveOriginal(null, original);
      await expectPreservationRejection(dagLedger);
    });

  it.each(['canonical only', 'equal string mirror', 'equal object mirror'])
    ('admits exact controller changes and deliberate defaults with a %s', async mode => {
      const { dagLedger, profile } = setup();
      const original = originalDagState();
      // A pinned business status, absent legacy alias, and null/absent defaulted fields.
      Object.assign(original.workflowSnapshot.nodes[2], { businessStatus: 'RETRYING' });
      profile.resolvePinnedSnapshot.mockResolvedValueOnce(original.workflowSnapshot);
      Reflect.deleteProperty(original, 'retryEpoch');
      Object.assign(original, { env: null, loopGroups: null, actionOutputs: null, recoveryRetryScope: { version: dagVersion, nodeIds: ['kept'] } });
      original.nodeStates.kept.status = 'skipped';
      Reflect.deleteProperty(original, 'tag');
      const mirrored = Object.fromEntries(Object.entries(original).reverse());
      saveOriginal(JSON.stringify(original), mode === 'equal object mirror' ? mirrored
        : mode === 'equal string mirror' ? JSON.stringify(mirrored, null, 2) : undefined);
      const checkpoint = Object.assign(dagCheckpoint(original), { businessStatus: 'RETRYING', env: 'prod', tag: '',
        loopGroups: {}, dynamicTemplates: {}, runtimeNodeMeta: {}, orchestrationState: {}, llmEvaluations: {}, injectedNodes: [],
        flowHooks: {}, actionOutputs: {} });
      // The minimal documented binding shape also stays valid.
      for (const node of [checkpoint.nodeStates.approval, checkpoint.nodeStates.agent]) {
        Reflect.deleteProperty(node, 'phase');
        Reflect.deleteProperty(node, 'executor');
      }
      await dagLedger.register(first); await dagLedger.claim(claim);
      const input = admissionInput(checkpoint);
      await expect(dagLedger.admitDag(input)).resolves.toMatchObject({ status: 'admitted', retryEpoch: 3 });
      expect(f.row().state_json).toBe(input.checkpointJson);
      expect(JSON.parse(f.row().params_json as string)).toEqual({ input: { keep: 7 }, ...(mode !== 'canonical only' && {
        _clawmind_state: mode === 'equal object mirror' ? checkpoint : input.checkpointJson,
      }) });
    });

  it.each(['edge', 'scope', 'duplicate execution', 'invalid attempt', 'newer history'])('rejects %s before admitting', async change => {
    const { dagLedger } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    await dagLedger.prepareDag(request);
    const checkpoint = dagCheckpoint();
    if (change === 'edge') checkpoint.workflowSnapshot.nodes[0].dependsOn = ['task'];
    if (change === 'scope') checkpoint.recoveryRetryScope.nodeIds.reverse();
    if (change === 'duplicate execution') checkpoint.nodeStates.agent.executionId = checkpoint.nodeStates.approval.executionId;
    if (change === 'invalid attempt') checkpoint.nodeStates.agent.attempts = 0;
    if (change === 'newer history') f.raw.exec("INSERT INTO node_executions VALUES ('flow','wf','approval',12,'failed')");
    const before = f.row();
    await expect(dagLedger.admitDag(admissionInput(checkpoint))).rejects.toMatchObject({ code: 'checkpoint_conflict' });
    expect(f.row()).toEqual(before);
    expect(events()).toEqual(finishedRejection);
  });

  it('does not admit if authority audit persistence fails', async () => {
    const { dagLedger } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    const before = admissionRows();
    f.raw.exec(`CREATE TRIGGER reject_dag_admission BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_admitted'
      BEGIN SELECT RAISE(ABORT, 'DAG append unavailable'); END;`);
    await expect(dagLedger.admitDag(admissionInput())).rejects.toThrow('DAG append unavailable');
    expect(admissionRows()).toEqual(before);
    expect(events()).toEqual(['retry_received', 'retry_claimed']);
  });

  it.each([
    "UPDATE run_logs SET event_details_json=REPLACE(event_details_json,'nativeRevisionDigest','revision') WHERE event_type='retry_preparation_confirmed'",
    "UPDATE flow_runs SET state_json=state_json || ' '",
    "UPDATE flow_retry_requests SET admission_fingerprint=REPLACE(admission_fingerprint,'dag-admit-v1:','other:')",
  ])('rolls back an admission if persisted authority changes during append: %s', async sql => {
    const { dagLedger } = setup();
    await dagLedger.register(first); await dagLedger.claim(claim);
    const before = admissionRows();
    f.raw.exec(`CREATE TRIGGER rewrite_dag_admission AFTER INSERT ON run_logs WHEN NEW.event_type='retry_admitted'
      BEGIN ${sql}; END;`);
    await expect(dagLedger.admitDag(admissionInput())).rejects.toMatchObject({ code: 'execution_conflict' });
    expect(admissionRows()).toEqual(before);
  });
});
