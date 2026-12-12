// @vitest-environment node
import { createSecretKey } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository } from '../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { insertRunRecoveryLaunchEvidence } from '../../repositories/run-recovery-launch-evidence.js';
import { createRunRecoveryActions, RunRecoveryError, type RecoverySender } from '../run-recovery-action.js';
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest } from '../run-recovery-provenance.js';
import { createDirectRunRecoveryService } from '../run-recovery-batch/direct.js';
import { RunRecoveryBatchSource } from '../run-recovery-batch/source.js';

const workflow = 'fixture-workflow', actor = 'operator', nodeId = 'review';
const scope = { from: '1970-01-01T00:01:00.000Z', to: '1970-01-01T00:03:00.000Z', paging: true, maxRounds: 1, intervalSeconds: 60 };
const previewScope = (mode: 'retry' | 'rerun', fresh = true) => ({ ...scope, mode,
  ...(fresh && mode === 'retry' && { retryDelivery: 'new-session-message' }) });
const databases: SqliteDatabase[] = [];
afterEach(async () => { for (const db of databases.splice(0)) await db.close(); });

async function fixture() {
  const db = new SqliteDatabase(new Database(':memory:'));
  databases.push(db);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(db, 'sqlite', undefined, { runRecoveryBatchStorage: 'omit', runRecoveryLaunchOrigin: 'omit' }); }
  finally { log.mockRestore(); warn.mockRestore(); }
  const launchEvidenceKey = createSecretKey(Buffer.alloc(32, 7));
  const runs = new FlowRunRepository(db, { captureLaunchOrigin: false, launchEvidenceKey });
  const source = new RunRecoveryBatchSource(db, { exactIds: true, launchOrigin: 'legacy-no-column', launchEvidenceKey });
  const post = vi.fn<RecoverySender>(async ({ messageId }) => ({ ok: true, messageId, sessionId: `new-${messageId}` }));
  const beforePost = vi.fn(async () => {});
  const route = { fingerprint: 'a'.repeat(64) as string | undefined };
  const resolveSender = vi.fn(async () => Object.assign(async (input: Parameters<RecoverySender>[0]) => {
    await beforePost();
    if (!await input.authorizeSend?.()) return { ok: false, failureKind: 'rejected' as const };
    return post(input);
  }, { routeFingerprint: route.fingerprint }));
  const service = (fresh = true) => createDirectRunRecoveryService({ source,
    actions: createRunRecoveryActions({ flowRunRepo: runs, nodeExecRepo: new NodeExecutionRepository(db),
      deliveryMode: 'openclaw-message', resolveSender, ...(fresh && { retryInNewSession: true }) }),
    signingKey: createSecretKey(Buffer.alloc(32, 3)), now: () => 200_000 });
  const node = (flowId: string, name = nodeId, wf = workflow) => db.exec(`INSERT INTO node_executions
    (flow_id, workflow_id, node_id, executor_type, status, attempt, started_at) VALUES (?, ?, ?, 'llm', 'failed', 1, 95)`, [flowId, wf, name]);
  const credentials = (id: string) => ({ BOT_ID: id, OWNER_ID: 'owner', CLIENT_ID: `device-${id}`, BOT_TYPE: 'service', STAGE: 'verify' });
  async function row(id: string, wf = workflow) {
    await db.exec(`INSERT INTO flow_runs(flow_id, workflow_id, status, started_at, completed_at, retry_epoch, node_count, origin_bot_id,
      credentials_json, env, tag, triggered_by, input_json, params_json, engine) VALUES (?, ?, 'failed', 80, 100, 2, 1, ?, ?,
      'test', 'sample', 'workflow', ?, ?, 'openclaw')`, [id, wf, `${id}:owner`, JSON.stringify(credentials(id)),
      JSON.stringify({ message: 'describe fixture', hasMessage: true, fileCount: 0 }), JSON.stringify({ account: 'demo' })]);
    await node(id, nodeId, wf);
  }
  async function journal(id: string) {
    const origin = { originBotId: `${id}:owner`, originSessionId: 'old', originSessionKey: 'old' };
    await db.exec('UPDATE flow_runs SET origin_session_id = ?, origin_session_key = ? WHERE flow_id = ?', ['old', 'old', id]);
    const run = await runs.findFullByFlowIdStrict(id);
    await insertRunRecoveryLaunchEvidence(db, run!, recoveryLaunchOriginDigest(captureRecoveryLaunchOrigin(origin)!), launchEvidenceKey);
  }
  return { db, runs, row, journal, node, credentials, service, beforePost, post, resolveSender, route };
}

it.each(['retry', 'rerun'] as const)('previews historical %s and sends each command once to its own Bot in a fresh conversation', async mode => {
  const f = await fixture();
  await f.row('first'); await f.row('second'); await f.row('foreign', 'other-workflow');
  await f.db.exec(`UPDATE flow_runs SET state_json = '{"originSessionKey":"unavailable"}'`);
  expect((await f.service(false).preview(workflow, actor, previewScope(mode, false))).snapshot).toEqual({});
  const preview = await f.service().preview(workflow, actor, previewScope(mode));
  expect(preview.items.map(item => [item.flowId, item.status])).toEqual([['second', 'ready'], ['first', 'ready']]);
  expect(f.post).not.toHaveBeenCalled();
  expect(f.resolveSender).toHaveBeenCalledTimes(2);
  // These session-only edits do not redirect a command that has no original-session destination.
  await f.db.exec(`UPDATE flow_runs SET origin_session_id = 'later', origin_session_key = 'different', state_json = '{"originSessionKey":"other"}'`);
  for (const { flowId } of preview.items) {
    const ticket = preview.snapshot[flowId];
    expect(Buffer.from(ticket.split('.')[0], 'base64url').toString()).not.toMatch(/:owner|device-|describe fixture|account|CLIENT_ID/);
    await expect(f.service(false).send(workflow, actor, flowId, ticket)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    await expect(f.service().send(workflow, 'other', flowId, ticket)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    await expect(f.service().send('other-workflow', actor, flowId, ticket)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    expect(await f.service().send(workflow, actor, flowId, ticket)).toMatchObject({ status: 'sent', round: 1, newFlowId: null });
    expect(f.post).toHaveBeenLastCalledWith(expect.objectContaining({ botId: `${flowId}:owner`, sessionId: null,
      lifecycleStage: 'verify', retryTransientErrors: false, requireExplicitAcknowledgement: true,
      message: mode === 'retry' ? `/workflow retry --flowId ${flowId} --node ${nodeId}`
        : '/workflow run fixture-workflow --account demo "describe fixture" --run-env="test" --run-tag="sample"' }));
  }
  expect(f.post).toHaveBeenCalledTimes(2);
});

it.each(['retry', 'rerun'] as const)('skips conflicts, non-root/trial rows and invalid signed evidence per item before resolving %s', async mode => {
  const f = await fixture();
  for (const id of ['ok', 'credential', 'checkpoint', 'child', 'trial', 'corrupt', 'mismatch', 'mode-specific']) await f.row(id);
  await f.db.exec(`UPDATE flow_runs SET origin_bot_id = 'other:owner' WHERE flow_id = 'credential'`);
  await f.db.exec(`UPDATE flow_runs SET state_json = '{"originBotId":"other:owner"}' WHERE flow_id = 'checkpoint'`);
  await f.db.exec(`UPDATE flow_runs SET parent_flow_id = 'parent' WHERE flow_id = 'child'`);
  await f.db.exec(`INSERT INTO workflow_repair_release_records (record_id, workflow_id, task_id, revision, record_kind,
    state_version, request_key, request_digest, body_json, created_at_ms, updated_at_ms)
    VALUES ('trial', ?, 'task', 1, 'trial_run', 1, 'request', 'digest', '{}', 1, 1)`, [workflow]);
  await f.journal('corrupt'); await f.journal('mismatch');
  await f.db.exec(`UPDATE flow_events SET data_json = '{}' WHERE flow_id = 'corrupt'`);
  await f.db.exec(`UPDATE flow_runs SET origin_session_id = 'patched' WHERE flow_id = 'mismatch'`);
  if (mode === 'retry') await f.node('mode-specific', 'another-failed-node');
  else await f.db.exec(`UPDATE flow_runs SET input_json = '{"command":"/workflow run other"}' WHERE flow_id = 'mode-specific'`);
  const preview = await f.service().preview(workflow, actor, previewScope(mode));
  expect(preview.items).toHaveLength(8);
  expect(preview.items.filter(item => item.status === 'ready').map(item => item.flowId)).toEqual(['ok']);
  expect(Object.keys(preview.snapshot)).toEqual(['ok']);
  expect(f.resolveSender).toHaveBeenCalledTimes(1);
  expect(f.post).not.toHaveBeenCalled();
});

it.each(['retry', 'rerun'] as const)('checks the same historical %s source before dispatch and again immediately before POST', async mode => {
  const f = await fixture(), id = 'target';
  await f.row(id);
  const service = f.service();
  const { snapshot } = await service.preview(workflow, actor, previewScope(mode));
  const ticket = snapshot[id];
  const original = await f.runs.findFullByFlowIdStrict(id);
  const changes = [
    ['origin_bot_id', 'different:owner'], ['credentials_json', JSON.stringify({ ...f.credentials(id), CLIENT_ID: 'different-device' })],
    ['credentials_json', JSON.stringify({ ...f.credentials(id), STAGE: 'draft' })], ['retry_epoch', 3], ['completed_at', 110],
    ['engine', 'other'], ['root_flow_id', 'parent'],
    ...(mode === 'rerun' ? [['input_json', '{"message":"other"}'], ['params_json', '{"account":"changed"}'],
      ['triggered_by', 'facade:alias'], ['env', 'other'], ['tag', 'other'], ['workflow_version', 7], ['workflow_deploy_number', 9]] : []),
  ] as const;
  for (const [column, value] of changes) {
    await f.db.exec(`UPDATE flow_runs SET ${column} = ? WHERE flow_id = ?`, [value, id]);
    expect((await service.send(workflow, actor, id, ticket)).status, String(column)).toBe('skipped');
    await f.db.exec(`UPDATE flow_runs SET ${column} = ? WHERE flow_id = ?`, [original![column as keyof typeof original], id]);
  }
  expect(f.resolveSender).toHaveBeenCalledTimes(1);
  f.beforePost.mockImplementationOnce(async () => {
    if (mode === 'retry') await f.node(id); // same node name and epoch, newer failed execution
    else await f.db.exec('UPDATE flow_runs SET params_json = ?', ['{"account":"changed"}']);
  });
  expect((await service.send(workflow, actor, id, ticket)).status).toBe('skipped');
  expect(f.resolveSender).toHaveBeenCalledTimes(2);
  expect(f.post).not.toHaveBeenCalled();
});

it('never prepares a changed route or substituted rerun input even if the row used by the action diverges only during its read', async () => {
  const f = await fixture(), id = 'target';
  await f.row(id);
  const service = f.service();
  const { snapshot } = await service.preview(workflow, actor, { ...scope, mode: 'rerun' });
  const original = await f.runs.findFullByFlowIdStrict(id);
  vi.spyOn(f.runs, 'findFullByFlowIdStrict').mockResolvedValueOnce({ ...original!, params_json: '{"account":"other"}' });
  expect((await service.send(workflow, actor, id, snapshot[id])).status).toBe('skipped');
  expect(f.resolveSender).toHaveBeenCalledTimes(1);
  expect(f.post).not.toHaveBeenCalled();
});

it('rejects continuation across delivery policies in either direction, even when both hosts share the signing key', async () => {
  const f = await fixture();
  for (let i = 0; i < 17; i++) await f.row(`run-${i}`);
  for (const fresh of [true, false]) {
    const preview = await f.service(fresh).preview(workflow, actor, previewScope('retry', fresh));
    expect(preview.continuation).toEqual(expect.any(String));
    await expect(f.service(fresh).preview(workflow, actor, { continuation: preview.continuation, retryDelivery: 'new-session-message' }))
      .rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    await expect(f.service(!fresh).preview(workflow, actor, { continuation: preview.continuation }))
      .rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
  }
  await expect(f.service().preview(workflow, actor, { ...previewScope('retry'), maxRounds: 2 }))
    .rejects.toMatchObject({ code: 'RECOVERY_MANUAL_ONLY' });
  expect(f.post).not.toHaveBeenCalled();
});

it('does not fall back to an older failed node when the newest execution has a conflicting workflow during dispatch', async () => {
  const f = await fixture(), id = 'target';
  await f.row(id);
  const service = f.service();
  const { snapshot } = await service.preview(workflow, actor, previewScope('retry'));
  f.beforePost.mockImplementationOnce(async () => { await f.node(id, nodeId, 'different-workflow'); });
  expect((await service.send(workflow, actor, id, snapshot[id])).status).toBe('skipped');
  expect(f.post).not.toHaveBeenCalled();
});

it('rejects incompatible delivery intent on the initial preview before any database lookup', async () => {
  const f = await fixture();
  const read = vi.spyOn(f.db, 'query');
  for (const [fresh, input] of [
    [true, previewScope('retry', false)], [false, previewScope('retry', true)],
    [true, { ...previewScope('retry'), retryDelivery: false }], [true, { ...previewScope('retry'), retryDelivery: 'other' }],
    [true, { ...previewScope('rerun'), retryDelivery: 'new-session-message' }],
    [false, { ...previewScope('rerun'), retryDelivery: 'new-session-message' }],
  ] as const) {
    await expect(f.service(fresh).preview(workflow, actor, input)).rejects.toMatchObject({ status: 409, code: 'RECOVERY_DELIVERY_CHANGED' });
  }
  expect(read).not.toHaveBeenCalled();
  expect(f.resolveSender).not.toHaveBeenCalled();
});

it.each(['retry', 'rerun'] as const)('binds the resolved %s route even if the recorded Bot and device have not changed', async mode => {
  const f = await fixture(), id = 'target', filters = previewScope(mode);
  await f.row(id);
  const service = f.service();
  const { snapshot } = await service.preview(workflow, actor, filters);
  const ticket = snapshot[id];
  expect(ticket).toEqual(expect.any(String));
  expect(JSON.parse(Buffer.from(ticket.split('.')[0], 'base64url').toString())).toHaveProperty('routeFingerprint', 'a'.repeat(64));
  f.route.fingerprint = 'b'.repeat(64); // e.g. a new publication or binding on the same device
  expect((await f.service().send(workflow, actor, id, ticket)).status).toBe('skipped');
  for (const invalid of [undefined, 'invalid']) {
    f.route.fingerprint = invalid;
    expect((await f.service().send(workflow, actor, id, ticket)).status).toBe('skipped');
    const denied = await service.preview(workflow, actor, filters);
    expect(denied.items[0].status).toBe('skipped');
    expect(denied.snapshot).toEqual({});
  }
  expect(f.beforePost).not.toHaveBeenCalled();
  expect(f.post).not.toHaveBeenCalled();
});

it.each([
  ['retry', '无法在已确认的 Bot 上核实原运行或失败节点，未发送重试命令。'],
  ['rerun', '无法在已确认的 Bot 上核实原运行或原始启动输入，未发送重跑命令。'],
] as const)('skips a native %s verification refusal at preview, send preparation or final check without posting', async (mode, detail) => {
  const f = await fixture(), id = 'example';
  await f.row(id);
  const service = f.service(), filters = previewScope(mode);
  const error = Object.assign(new RunRecoveryError('bot_run_unverified'), { message: 'private Bot response' });
  f.resolveSender.mockRejectedValueOnce(error);
  const preview = await service.preview(workflow, actor, filters);
  expect(preview.items).toMatchObject([{ status: 'skipped', detail }]);
  expect(preview.snapshot).toEqual({});

  const { snapshot } = await service.preview(workflow, actor, filters);
  f.resolveSender.mockRejectedValueOnce(error);
  expect(await service.send(workflow, actor, id, snapshot[id])).toMatchObject({ status: 'skipped', detail });
  expect(f.beforePost).not.toHaveBeenCalled();
  f.beforePost.mockRejectedValueOnce(error);
  expect(await service.send(workflow, actor, id, snapshot[id])).toMatchObject({ status: 'skipped', detail });
  expect(f.post).not.toHaveBeenCalled();
});
