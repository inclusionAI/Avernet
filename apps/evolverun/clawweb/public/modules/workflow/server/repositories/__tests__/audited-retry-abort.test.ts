import express from 'express';
import type { Server } from 'node:http';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import type { AbortAuditedRetry } from '../../contracts/audited-retry-closeout.js';
import type { AuditedRetryCloseoutDelivery } from '../../routes/internal/audited-retry.js';
import { createInternalRunsRouter } from '../../routes/internal/runs.js';
import { SqlAuditedRetryCloseout } from '../audited-retry-closeout.js';
import { SqlAuditedRetryLedger } from '../audited-retry-ledger.js';
import { SqlAuditedRetryNodeExecution } from '../audited-retry-node-execution.js';
import { hasAuditedRetryOwner } from '../legacy-retry-write-fence.js';

const retry = { flowId: 'flow', retryId: 'c57f61d4-1478-48d9-ab6e-1f4d1074c433', nodeId: 'target', reason: null };
const identity = { flowId: retry.flowId, retryId: retry.retryId, engineId: 'bot-a' };
const claimToken = '0ef08ef8-cf4a-4191-bfc7-18c32a0b468e';
const executionToken = '4a1aa778-f0eb-431c-beed-01cb89d02898';
const owner = { ...identity, retryEpoch: 4, executionToken, claimToken };
const claim = { ...identity, claimToken, leaseMs: 60_000, expectedClaimGeneration: 0 };
const definitionDigest = 'b'.repeat(64);
const leaf = { workflowId: 'wf', workflowPin: { workflowDigest: definitionDigest }, workflowSnapshot: {
  id: 'wf', nodes: [{ id: 'target', dependsOn: [], executor: { type: 'cli-script' } }],
} };
const prepare = { ...identity, claimToken, previousEpoch: 3, definitionDigest, nativeRevision: 'r4',
  checkpointJson: JSON.stringify({ ...leaf, retryEpoch: 4, recoveryRetryRequestId: retry.retryId,
    recoveryRetryTargetNodeId: retry.nodeId, nodeStates: { target: { status: 'pending' } } }) };
const unclaimed = { ...identity, retryEpoch: null, claimToken: null, outcome: 'cancelled', errorCode: null } as const satisfies AbortAuditedRetry;
const claimed = { ...unclaimed, claimToken };
const admitted = { ...claimed, retryEpoch: 4 };
const failure = { ...claimed, outcome: 'failed', errorCode: 'pack_unavailable' } as const satisfies AbortAuditedRetry;
let raw: Database.Database;
let db: SqliteDatabase;
let ledger: SqlAuditedRetryLedger;
let nodes: SqlAuditedRetryNodeExecution;
let store: SqlAuditedRetryCloseout;
let server: Server | undefined;
beforeEach(async () => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw);
  await runMigrations(db, 'sqlite');
  raw.prepare(`INSERT INTO flow_runs (flow_id,workflow_id,status,retry_epoch,started_at,completed_at,result_json,state_json)
    VALUES ('flow','wf','failed',3,123,456,'the previous result',?)`).run(JSON.stringify({ ...leaf, retryEpoch: 3, nodeStates: { target: { status: 'failed' } } }));
  ledger = new SqlAuditedRetryLedger(db);
  nodes = new SqlAuditedRetryNodeExecution(db);
  store = new SqlAuditedRetryCloseout(db);
  await ledger.register(retry);
});
afterEach(async () => {
  if (server) {
    const active = server;
    await new Promise<void>(resolve => { active.closeAllConnections(); active.close(() => resolve()); });
    server = undefined;
  }
  await db.close();
});
const parent = () => raw.prepare('SELECT * FROM flow_runs WHERE flow_id=?').get(retry.flowId) as Record<string, unknown>;
const mailbox = () => raw.prepare('SELECT * FROM flow_retry_requests WHERE request_id=?').get(retry.retryId);
const events = () => raw.prepare('SELECT * FROM run_logs WHERE retry_id=? ORDER BY retry_seq').all(retry.retryId) as
  { retry_seq: number; retry_epoch: number | null; event_type: string; event_details_json: string; timestamp: number }[];
const terminal = () => events().filter(row => row.event_type === 'retry_finished');
const snapshot = () => ({ parent: parent(), mailbox: mailbox(), events: events() });
const fence = () => db.transaction(tx => hasAuditedRetryOwner(tx, retry.flowId));
async function admit() {
  await ledger.claim(claim);
  await ledger.admit(prepare);
}

it('restores outstanding decisions at audited admission and removes them on admitted abort', async () => {
  raw.exec(`INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,status,created_at,resolved_at)
    VALUES ('flow','prior','wf','1','approved',1,2)`);
  await admit();
  expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([{ card_id: 1 }]);
  await store.abort(admitted);
  expect(await db.query('SELECT card_id FROM approval_ready_index')).toEqual([]);
});

it('cancels an unclaimed registration without writing the previously failed parent or leaving a legacy fence', async () => {
  expect(await fence()).toBe(true);
  raw.exec(`CREATE TRIGGER never_update_parent BEFORE UPDATE ON flow_runs BEGIN SELECT RAISE(ABORT, 'no parent write'); END;`);
  const before = parent();
  const receipt = { retryId: retry.retryId, retryEpoch: null, outcome: 'cancelled' };
  await expect(store.abort(unclaimed)).resolves.toEqual({ ...receipt, status: 'aborted' });
  expect(parent()).toEqual(before);
  expect(await fence()).toBe(false);
  expect(mailbox()).toMatchObject({ status: 'v2_rejected', retry_state: 'cancelled', audit_next_seq: 3 });
  expect(terminal()).toHaveLength(1);
  expect(terminal()[0].retry_epoch).toBeNull();
  expect(JSON.parse(terminal()[0].event_details_json)).toMatchObject({ retryOutcome: 'cancelled', targetNodeOutcome: 'not_started', workflowOutcome: 'not_started' });
  const saved = snapshot();
  raw.exec(`CREATE TRIGGER never_update_request BEFORE UPDATE ON flow_retry_requests BEGIN SELECT RAISE(ABORT, 'no replay write'); END;`);
  await expect(store.abort(unclaimed)).resolves.toEqual({ ...receipt, status: 'already_aborted' });
  await expect(store.abort({ ...unclaimed, engineId: 'bot-b' })).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(snapshot()).toEqual(saved);
});

it('records explicit preparation failure only for the current credential and never rewrites the failed parent', async () => {
  await ledger.claim(claim);
  const before = snapshot();
  for (const patch of [{ claimToken: null }, { claimToken: executionToken }, { engineId: 'bot-b' }]) {
    await expect(store.abort({ ...failure, ...patch })).rejects.toMatchObject({ code: 'stale_claim' });
  }
  expect(snapshot()).toEqual(before);
  await expect(store.abort(failure)).resolves.toMatchObject({ status: 'aborted', outcome: 'failed', retryEpoch: null });
  expect(parent()).toEqual(before.parent);
  expect(mailbox()).toMatchObject({ status: 'v2_rejected', retry_state: 'failed' });
  expect(terminal()).toHaveLength(1);
  const [finished] = terminal();
  expect(events().map(e => e.event_type)).toEqual(['retry_received', 'retry_claimed', 'retry_preparation_aborted', 'retry_finished']);
  expect(JSON.parse(finished.event_details_json)).toMatchObject({ retryOutcome: 'failed', targetNodeOutcome: 'not_started',
    workflowOutcome: 'not_started', errorCode: 'pack_unavailable', failureStage: 'prepare' });
  expect(finished.event_details_json).not.toContain(claimToken);
  const after = snapshot();
  await expect(store.abort({ ...failure, errorCode: 'pack_incompatible' })).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.abort(claimed)).rejects.toMatchObject({ code: 'execution_conflict' });
  await expect(store.abort(failure)).resolves.toMatchObject({ status: 'already_aborted' });
  expect(snapshot()).toEqual(after);
});

it('rejects the expired pre-admission claimant while an exact current admitted cancellation does not depend on its old lease', async () => {
  await ledger.claim(claim);
  const validExpiry = raw.prepare('SELECT lease_expires_at_ms FROM flow_retry_requests').pluck().get();
  raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
  await expect(store.abort(claimed)).rejects.toMatchObject({ code: 'stale_claim' });
  raw.prepare('UPDATE flow_retry_requests SET lease_expires_at_ms=?').run(validExpiry);
  await ledger.admit(prepare);
  raw.exec('UPDATE flow_retry_requests SET lease_expires_at_ms=1');
  await expect(store.abort(admitted)).resolves.toMatchObject({ status: 'aborted', outcome: 'cancelled' });
});

it('cancels an admitted but unowned retry, preserves checkpoint and epoch and retains the v2 managed fence', async () => {
  await admit();
  const before = parent();
  const receipt = { retryId: retry.retryId, retryEpoch: 4, outcome: 'cancelled' };
  expect(await Promise.all([store.abort(admitted), store.abort(admitted)])).toEqual([
    { ...receipt, status: 'aborted' }, { ...receipt, status: 'already_aborted' },
  ]);
  expect(mailbox()).toMatchObject({ status: 'v2_managed', retry_state: 'cancelled', admitted_retry_epoch: 4 });
  expect(await fence()).toBe(true);
  expect(terminal()).toHaveLength(1);
  const [finished] = terminal();
  expect(parent()).toMatchObject({ status: 'cancelled', retry_epoch: 4, started_at: before.started_at,
    completed_at: Math.floor(finished.timestamp / 1000), state_json: before.state_json, params_json: before.params_json });
  expect(JSON.parse(finished.event_details_json)).toMatchObject({ retryOutcome: 'cancelled', targetNodeOutcome: 'not_started', workflowOutcome: 'cancelled' });
  await expect(nodes.grant(owner)).rejects.toMatchObject({ code: 'not_retryable' });
  expect(raw.prepare('SELECT COUNT(*) FROM audited_retry_execution_owners').pluck().get()).toBe(0);
});

it.each([false, true])('serializes grant versus abort without cancelling after execution permission (grant first=%s)', async grantFirst => {
  await admit();
  const first = grantFirst ? nodes.grant(owner) : store.abort(admitted);
  const second = grantFirst ? store.abort(admitted) : nodes.grant(owner);
  const [winner, loser] = await Promise.allSettled([first, second]);
  expect(winner).toMatchObject({ status: 'fulfilled', value: { status: grantFirst ? 'granted' : 'aborted' } });
  expect(loser).toMatchObject({ status: 'rejected', reason: { code: grantFirst ? 'execution_conflict' : 'not_retryable' } });
  expect(terminal()).toHaveLength(grantFirst ? 0 : 1);
  expect(parent()).toMatchObject({ status: grantFirst ? 'running' : 'cancelled' });
});

it.each([false, true])('serializes admission versus pre-admission abort (admit first=%s)', async admitFirst => {
  await ledger.claim(claim);
  const first = admitFirst ? ledger.admit(prepare) : store.abort(claimed);
  const second = admitFirst ? store.abort(claimed) : ledger.admit(prepare);
  const [winner, loser] = await Promise.allSettled([first, second]);
  expect(winner).toMatchObject({ status: 'fulfilled', value: { status: admitFirst ? 'admitted' : 'aborted' } });
  expect(loser).toMatchObject({ status: 'rejected', reason: { code: admitFirst ? 'epoch_conflict' : 'stale_claim' } });
  expect(parent()).toMatchObject({ status: admitFirst ? 'running' : 'failed', retry_epoch: admitFirst ? 4 : 3 });
});

it.each([false, true])('rejects abort with orphan execution evidence or a binding even when the owner row is missing (binding=%s)', async binding => {
  await admit();
  await nodes.grant(owner);
  if (binding) {
    await nodes.registerNode({ ...owner, executionId: 'e83ec7bf-fe9e-4e98-ba1a-39d7cfd92c11', nodeId: retry.nodeId,
      attempt: 1, executorType: 'cli-script', inputJson: null });
    raw.exec(`DELETE FROM run_logs WHERE event_type IN ('retry_execution_granted','retry_node_registered')`);
  }
  raw.exec('DELETE FROM audited_retry_execution_owners');
  const before = snapshot();
  await expect(store.abort(admitted)).rejects.toMatchObject({ code: 'execution_conflict' });
  expect(snapshot()).toEqual(before);
});

it('does not allow preparation failure after admission or treat a cancelled or settled run as live', async () => {
  await admit();
  await expect(store.abort(failure)).rejects.toMatchObject({ code: 'epoch_conflict' });
  await expect(store.abort({ ...failure, retryEpoch: 4 } as unknown as AbortAuditedRetry)).rejects.toMatchObject({ code: 'invalid_request' });
  raw.exec("UPDATE flow_runs SET status='cancelled', completed_at=543");
  await expect(store.abort(admitted)).rejects.toMatchObject({ code: 'not_retryable' });
  expect(terminal()).toHaveLength(0);
  expect(mailbox()).toMatchObject({ retry_state: 'admitted' });
});

it.each([
  [false, "BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_finished'", "SELECT RAISE(ABORT, 'retry audit offline');"],
  [true, "BEFORE INSERT ON run_logs WHEN NEW.event_type='retry_finished'", "SELECT RAISE(ABORT, 'retry audit offline');"],
  [true, "BEFORE UPDATE OF retry_state ON flow_retry_requests", "SELECT RAISE(ABORT, 'retry request offline');"],
  [true, "AFTER UPDATE OF status ON flow_retry_requests", "UPDATE flow_retry_requests SET status='v2_rejected' WHERE request_id=NEW.request_id;"],
  [true, "AFTER UPDATE OF completed_at ON flow_runs", "UPDATE flow_runs SET completed_at=555 WHERE id=NEW.id;"],
] as const)('rolls back failed or rewritten abort persistence (admitted=%s, %s)', async (live, trigger, body) => {
  if (live) await admit();
  const before = snapshot();
  raw.exec(`CREATE TRIGGER fail_abort ${trigger} BEGIN ${body} END;`);
  await expect(store.abort(live ? admitted : unclaimed)).rejects.toThrow(/offline|did not persist/);
  expect(snapshot()).toEqual(before);
  expect(await fence()).toBe(true);
});

it.each([
  `UPDATE flow_runs SET status='running', completed_at=NULL`,
  `UPDATE flow_retry_requests SET status='v2_rejected'`,
  `UPDATE flow_retry_requests SET retry_state='admitted'`,
  `UPDATE run_logs SET event_details_json='{}' WHERE event_type='retry_finished'`,
  `DELETE FROM run_logs WHERE event_type='retry_finished'`,
])('does not acknowledge a replay over regressed state: %s', async sql => {
  await admit();
  await store.abort(admitted);
  raw.exec(sql);
  const before = snapshot();
  await expect(store.abort(admitted)).rejects.toThrow();
  expect(snapshot()).toEqual(before);
});

const path = `/runs/${retry.flowId}/retry-registrations/${retry.retryId}/abort`;
const envelope = { type: 'audited-retry.abort.v2', retry_epoch: null, claim_token: null, outcome: 'cancelled', error_code: null };
async function listen(delivery?: AuditedRetryCloseoutDelivery) {
  const app = express(); app.use(express.json());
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

it('is unavailable with no explicitly authorized delivery adapter', async () => {
  const http = await listen();
  expect(await http(envelope)).toMatchObject({ status: 503, body: { success: false, code: 'audited_retry_unavailable' } });
});

it('requires authorization, exact typed fields and an allowlisted error code only for preparation failure', async () => {
  const authorize = vi.fn<AuditedRetryCloseoutDelivery['authorize']>()
    .mockResolvedValueOnce(null).mockResolvedValue({ engineId: identity.engineId });
  const abort = vi.fn(store.abort.bind(store));
  const http = await listen({ authorize, store: { finish: store.finish.bind(store), abort } });
  expect(await http(envelope)).toMatchObject({ status: 404 });
  expect(authorize).toHaveBeenLastCalledWith(expect.anything(), { flowId: retry.flowId, retryId: retry.retryId }, 'abort');
  for (const patch of [{ engine_id: 'forged' }, { type: 'audited-retry.abort.v1' }, { retry_epoch: 4 },
    { retry_epoch: undefined }, { claim_token: undefined }, { outcome: 'failed' }, { outcome: 'succeeded' },
    { error_code: 'checkpoint_invalid' }, { outcome: 'failed', error_code: 'retry_anything' }, { error_code: undefined }]) {
    expect(await http({ ...envelope, ...patch })).toMatchObject({ status: 400, body: { success: false, code: 'invalid_request' } });
  }
  expect(abort).not.toHaveBeenCalled();
  const accepted = await http(envelope);
  expect(accepted.headers.get('cache-control')).toBe('no-store');
  expect(accepted).toMatchObject({ status: 200, body: { success: true,
    data: { status: 'aborted', retryId: retry.retryId, retryEpoch: null, outcome: 'cancelled' } } });
  expect(abort).toHaveBeenCalledWith(unclaimed);
  expect(await http(envelope)).toMatchObject({ status: 200, body: { success: true, data: { status: 'already_aborted' } } });
});
