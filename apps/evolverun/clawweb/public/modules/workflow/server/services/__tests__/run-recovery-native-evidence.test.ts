// @vitest-environment node
import { createSecretKey, type KeyObject } from 'node:crypto';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { FlowRunRepository, type FlowRunRow } from '../../repositories/flow-run-repository.js';
import { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { createRunRecoveryActions, RunRecoveryError, type PreparedRunRecovery, type RecoverySender } from '../run-recovery-action.js';
import { createDirectRunRecoveryService } from '../run-recovery-batch/direct.js';
import { RunRecoveryBatchSource } from '../run-recovery-batch/source.js';

const workflowId = 'fixture-workflow', flowId = 'shared-run', nodeId = 'review', actorId = 'operator';
const botId = 'fixture-bot:owner';
const target = { flowId, completedAt: 100, epoch: 2 };
const origin = { workflowId, originBotId: botId };
const input = (mode: 'retry' | 'rerun') => mode === 'retry'
  ? { mode, flowId, nodeId, expectedEpoch: target.epoch, requestId: 'fixture-request' } as const
  : { mode, flowId, requestId: 'fixture-request' } as const;
const scope = (mode: 'retry' | 'rerun', fresh = true) => ({ mode, paging: true, maxRounds: 1, intervalSeconds: 60,
  from: '1970-01-01T00:01:00.000Z', to: '1970-01-01T00:03:00.000Z',
  ...(fresh && mode === 'retry' && { retryDelivery: 'new-session-message' }) });
const databases: SqliteDatabase[] = [];
const directories: string[] = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const db of databases.splice(0)) await db.close();
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});

async function fixture() {
  const directory = await mkdtemp(join(tmpdir(), 'native-recovery-'));
  directories.push(directory);
  const filename = join(directory, 'shared.sqlite');
  const dbA = new SqliteDatabase(new Database(filename));
  databases.push(dbA);
  const log = vi.spyOn(console, 'log').mockImplementation(() => {});
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  try { await runMigrations(dbA, 'sqlite', undefined, { runRecoveryBatchStorage: 'omit', runRecoveryLaunchOrigin: 'omit' }); }
  finally { log.mockRestore(); warn.mockRestore(); }
  const dbB = new SqliteDatabase(new Database(filename));
  databases.push(dbB);
  const keyA = createSecretKey(Buffer.alloc(32, 1)), keyB = createSecretKey(Buffer.alloc(32, 2));
  const writer = new FlowRunRepository(dbA, { captureLaunchOrigin: false, recordLaunchOriginEvent: true, launchEvidenceKey: keyA });
  async function seed(id = flowId) {
    expect(await writer.insert({ flowId: id, workflowId, status: 'pending', startedAt: 80, engine: 'openclaw', triggeredBy: 'workflow',
      nodeCount: 1, originBotId: botId, originSessionId: 'old-session', originSessionKey: 'old-session',
      credentialsJson: JSON.stringify({ BOT_ID: 'fixture-bot', OWNER_ID: 'owner', CLIENT_ID: 'fixture-device', BOT_TYPE: 'service', STAGE: 'verify' }),
      inputJson: JSON.stringify({ message: 'fixture task', hasMessage: true, fileCount: 0 }), paramsJson: '{"city":"Paris"}',
    }, { engineLaunch: true })).toBe(true);
    await dbA.exec("UPDATE flow_runs SET status = 'failed', completed_at = 100, retry_epoch = 2 WHERE flow_id = ?", [id]);
    await dbA.exec(`INSERT INTO node_executions (flow_id, workflow_id, node_id, executor_type, status, attempt, started_at)
      VALUES (?, ?, ?, 'llm', 'failed', 1, 95)`, [id, workflowId, nodeId]);
  }
  function site(db: SqliteDatabase, launchEvidenceKey: KeyObject) {
    const runs = new FlowRunRepository(db, { captureLaunchOrigin: false, launchEvidenceKey });
    function host(sourceEvidence?: 'native-run', fresh = true) {
      const policy = sourceEvidence === undefined ? {} : { sourceEvidence };
      const sourceOptions = { exactIds: true, launchOrigin: 'legacy-no-column' as const, launchEvidenceKey, ...policy };
      const source = new RunRecoveryBatchSource(db, sourceOptions);
      const verifyNative = vi.fn(async (_phase: 'prepare' | 'send', _run: FlowRunRow, _prepared: PreparedRunRecovery) => {});
      const post = vi.fn<RecoverySender>(async ({ messageId }) => ({ ok: true, messageId, sessionId: `fresh-${messageId}` }));
      const resolveSender = vi.fn(async (run: FlowRunRow, prepared: PreparedRunRecovery) => {
        await verifyNative('prepare', run, prepared);
        return Object.assign(async (message: Parameters<RecoverySender>[0]) => {
          await verifyNative('send', run, prepared);
          if (message.authorizeSend && !await message.authorizeSend()) return { ok: false, failureKind: 'rejected' as const };
          return post(message);
        }, { routeFingerprint: 'a'.repeat(64) });
      });
      const dependencies = { flowRunRepo: runs, nodeExecRepo: new NodeExecutionRepository(db),
        deliveryMode: 'openclaw-message' as const, resolveSender };
      const actionOptions = fresh ? { ...dependencies, retryInNewSession: true as const, ...policy } : dependencies;
      const actions = createRunRecoveryActions(actionOptions);
      const direct = createDirectRunRecoveryService({ source, actions, signingKey: launchEvidenceKey, now: () => 200_000 });
      return { source, actions, direct, resolveSender, verifyNative, post, sourceOptions, actionOptions };
    }
    return { db, runs, host };
  }
  await seed();
  return { a: site(dbA, keyA), b: site(dbB, keyB), seed };
}

it.each(['retry', 'rerun'] as const)('recovers the same SQLite %s row from two websites with different evidence keys only by explicit native policy', async mode => {
  const { a, b } = await fixture();
  const [registered] = await a.db.query<{ data_json: string }>('SELECT data_json FROM flow_events WHERE flow_id = ?', [flowId]);
  expect(JSON.parse(registered.data_json)).toMatchObject({ digest: expect.any(String), mac: expect.stringMatching(/^[a-f0-9]{64}$/) });
  await expect(a.runs.findFullByFlowIdStrict(flowId, { forBotRecovery: true })).resolves.toMatchObject({ flow_id: flowId });
  await expect(b.runs.findFullByFlowIdStrict(flowId, { forBotRecovery: true })).rejects.toMatchObject({ code: 'invalid_source' });
  for (const site of [a, b]) {
    const host = site.host('native-run');
    const reads = vi.spyOn(site.db, 'query');
    const load = vi.spyOn(site.runs, 'findFullByFlowIdStrict');
    expect(await host.actions.getSource(flowId)).toEqual({ flowId, ...origin });
    expect(await host.actions.inspectRetrySource!(flowId, origin)).toBeUndefined();
    expect(await host.actions.inspectRerunSource!(flowId, origin)).toBeUndefined();
    expect(host.resolveSender).not.toHaveBeenCalled(); // metadata checks are not native authentication
    const prepared = await host.actions.prepare(input(mode), origin);
    expect(load.mock.calls.every(call => JSON.stringify(call) === JSON.stringify([
      flowId, { forBotRecovery: true, includeRecoveryLaunchEvidence: false },
    ]))).toBe(true);
    expect(prepared).toMatchObject({ botId, sessionId: null, retryInNewSession: true, mode });
    expect(await host.actions.dispatch(prepared)).toMatchObject({ outcome: 'sent' });
    const preview = await host.direct.preview(workflowId, actorId, scope(mode));
    expect(preview.items).toMatchObject([{ flowId, status: 'ready' }]);
    expect(await host.direct.send(workflowId, actorId, flowId, preview.snapshot[flowId])).toMatchObject({ status: 'sent' });
    expect(host.resolveSender).toHaveBeenCalledTimes(3); // single, preview, send preparation
    expect(host.verifyNative.mock.calls.map(([phase]) => phase)).toEqual(['prepare', 'send', 'prepare', 'prepare', 'send']);
    for (const [, run, command] of host.verifyNative.mock.calls) {
      expect(run).toMatchObject({ flow_id: flowId, origin_bot_id: botId });
      expect(command).toMatchObject({ mode, flowId, botId, sessionId: null });
    }
    expect(host.post).toHaveBeenCalledTimes(2);
    for (const [message] of host.post.mock.calls) expect(message).toMatchObject({ botId, sessionId: null,
      retryTransientErrors: false, requireExplicitAcknowledgement: true,
      message: mode === 'retry' ? `/workflow retry --flowId ${flowId} --node ${nodeId}` : '/workflow run fixture-workflow --city Paris "fixture task"' });
    expect(reads.mock.calls.some(([sql]) => /\bflow_events\b/.test(sql))).toBe(false);
    reads.mockRestore(); load.mockRestore();
  }
  expect(await a.db.query('SELECT data_json FROM flow_events WHERE flow_id = ?', [flowId])).toEqual([registered]);
});

it.each(['other-key', 'bad-mac'] as const)('keeps default and legacy %s rejection for both actions and direct batches', async corruption => {
  const { a, b } = await fixture();
  if (corruption === 'bad-mac') {
    const [row] = await a.db.query<{ data_json: string }>('SELECT data_json FROM flow_events WHERE flow_id = ?', [flowId]);
    await a.db.exec('UPDATE flow_events SET data_json = ? WHERE flow_id = ?', [JSON.stringify({ ...JSON.parse(row.data_json), mac: '0'.repeat(64) }), flowId]);
  }
  const site = corruption === 'other-key' ? b : a;
  for (const fresh of [true, false]) {
    const host = site.host(undefined, fresh);
    for (const mode of ['retry', 'rerun'] as const) {
      await expect(host.actions.prepare(input(mode))).rejects.toMatchObject({ code: 'invalid_source' });
      const preview = await host.direct.preview(workflowId, actorId, scope(mode, fresh));
      expect(preview.items).toMatchObject([{ flowId, status: 'skipped' }]);
      expect(preview.snapshot).toEqual({});
    }
    expect(host.resolveSender).not.toHaveBeenCalled();
    expect(host.post).not.toHaveBeenCalled();
  }
  const native = site.host('native-run');
  // The explicit policy does not interpret the foreign/damaged journal at all.
  await expect(native.actions.prepare(input('retry'))).resolves.toMatchObject({ flowId });
  await expect(native.source.freshMessageSource(workflowId, target, 'retry', nodeId)).resolves.toBeTruthy();
  expect(await native.source.sourceFingerprint(workflowId, flowId)).toBeNull(); // legacy path unchanged
});

it.each(['retry', 'rerun'] as const)('keeps native %s verification mandatory during prepare and immediately before sending', async mode => {
  const { b } = await fixture();
  const host = b.host('native-run');
  const denied = new RunRecoveryError('bot_run_unverified');
  host.verifyNative.mockRejectedValueOnce(denied);
  await expect(host.actions.prepare(input(mode))).rejects.toBe(denied);
  const prepared = await host.actions.prepare(input(mode));
  host.verifyNative.mockRejectedValueOnce(denied);
  await expect(host.actions.dispatch(prepared)).rejects.toBe(denied);
  host.verifyNative.mockRejectedValueOnce(denied);
  expect((await host.direct.preview(workflowId, actorId, scope(mode))).snapshot).toEqual({});
  const preview = await host.direct.preview(workflowId, actorId, scope(mode));
  host.verifyNative.mockRejectedValueOnce(denied);
  expect(await host.direct.send(workflowId, actorId, flowId, preview.snapshot[flowId])).toMatchObject({ status: 'skipped' });
  host.verifyNative.mockImplementation(async phase => { if (phase === 'send') throw denied; });
  expect(await host.direct.send(workflowId, actorId, flowId, preview.snapshot[flowId])).toMatchObject({ status: 'skipped' });
  expect(host.verifyNative.mock.calls.filter(([phase]) => phase === 'send')).toHaveLength(2);
  expect(host.post).not.toHaveBeenCalled();
});

it('propagates run, trial and node database faults rather than treating them as missing evidence', async () => {
  const { b } = await fixture();
  const host = b.host('native-run');
  const query = b.db.query.bind(b.db);
  const failure = new Error('fixture database read failed');
  const reads = vi.spyOn(b.db, 'query');
  for (const table of ['flow_runs', 'workflow_repair_release_records', 'node_executions']) {
    reads.mockImplementation(async (sql, params) => { if (new RegExp(`\\b${table}\\b`).test(sql)) throw failure; return query(sql, params); });
    await expect(host.actions.prepare(input('retry'))).rejects.toBe(failure);
    await expect(host.source.freshMessageSource(workflowId, target, 'retry', nodeId)).rejects.toBe(failure);
    await expect(host.direct.preview(workflowId, actorId, scope('retry'))).rejects.toBe(failure);
  }
  expect(host.resolveSender).not.toHaveBeenCalled();
  expect(host.post).not.toHaveBeenCalled();
});

it.each([
  ["UPDATE flow_runs SET parent_flow_id = 'parent'", 'not_eligible'],
  ["UPDATE flow_runs SET root_flow_id = 'parent'", 'not_eligible'],
  ["UPDATE flow_runs SET origin_bot_id = 'other:owner'", 'invalid_source'],
  ["UPDATE flow_runs SET state_json = '{\"flowId\":\"other\"}'", 'invalid_source'],
  ["UPDATE flow_runs SET state_json = '{\"subworkflowFanouts\":{}}'", 'not_eligible'],
  ["UPDATE flow_runs SET credentials_json = '{}'", 'invalid_source'],
] as const)('retains metadata and lineage checks without journal authority: %s', async (sql, code) => {
  const { b } = await fixture();
  await b.db.exec(sql);
  const host = b.host('native-run');
  for (const mode of ['retry', 'rerun'] as const) {
    await expect(host.actions.prepare(input(mode))).rejects.toMatchObject({ code });
    expect((await host.direct.preview(workflowId, actorId, scope(mode))).snapshot).toEqual({});
  }
  expect(host.resolveSender).not.toHaveBeenCalled();
});

it('keeps trial, failed-node and replay-input checks consistent between single and batch', async () => {
  const { b } = await fixture();
  const host = b.host('native-run');
  await b.db.exec(`INSERT INTO workflow_repair_release_records (record_id, workflow_id, task_id, revision, record_kind,
    state_version, request_key, request_digest, body_json, created_at_ms, updated_at_ms)
    VALUES (?, ?, 'task', 1, 'trial_run', 1, 'request', 'digest', '{}', 1, 1)`, [flowId, workflowId]);
  for (const mode of ['retry', 'rerun'] as const) {
    await expect(host.actions.prepare(input(mode))).rejects.toMatchObject({ code: 'not_eligible' });
    expect((await host.direct.preview(workflowId, actorId, scope(mode))).snapshot).toEqual({});
  }
  await b.db.exec('DELETE FROM workflow_repair_release_records');
  await b.db.exec("UPDATE node_executions SET status = 'succeeded'");
  await expect(host.actions.prepare(input('retry'))).rejects.toMatchObject({ code: 'not_eligible' });
  expect((await host.direct.preview(workflowId, actorId, scope('retry'))).snapshot).toEqual({});
  await b.db.exec("UPDATE flow_runs SET input_json = '{\"command\":\"/workflow run other-workflow\"}'");
  await expect(host.actions.prepare(input('rerun'))).rejects.toMatchObject({ code: 'invalid_source' });
  expect((await host.direct.preview(workflowId, actorId, scope('rerun'))).snapshot).toEqual({});
  expect(host.resolveSender).not.toHaveBeenCalled();
});

it.each(['retry', 'rerun'] as const)('isolates %s tickets and continuation tokens across evidence policies even without a journal', async mode => {
  const { a, seed } = await fixture();
  for (let i = 0; i < 16; i++) await seed(`extra-${i}`);
  await a.db.exec('DELETE FROM flow_events');
  const defaultHost = a.host(), nativeHost = a.host('native-run'); // same signing key, same database
  expect(await defaultHost.source.freshMessageSource(workflowId, target, mode, mode === 'retry' ? nodeId : null))
    .toEqual(await nativeHost.source.freshMessageSource(workflowId, target, mode, mode === 'retry' ? nodeId : null));
  for (const [issuer, receiver] of [[defaultHost, nativeHost], [nativeHost, defaultHost]]) {
    const preview = await issuer.direct.preview(workflowId, actorId, scope(mode));
    expect(preview.continuation).toEqual(expect.any(String));
    const [id, ticket] = Object.entries(preview.snapshot)[0];
    const reads = vi.spyOn(a.db, 'query');
    const resolutions = receiver.resolveSender.mock.calls.length, probes = receiver.verifyNative.mock.calls.length;
    await expect(receiver.direct.send(workflowId, actorId, id, ticket)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    await expect(receiver.direct.preview(workflowId, actorId, { continuation: preview.continuation }))
      .rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
    expect(reads).not.toHaveBeenCalled();
    expect(receiver.resolveSender).toHaveBeenCalledTimes(resolutions);
    expect(receiver.verifyNative).toHaveBeenCalledTimes(probes);
    expect(receiver.post).not.toHaveBeenCalled();
    reads.mockRestore();
  }
  expect(defaultHost.post).not.toHaveBeenCalled();
  expect(nativeHost.post).not.toHaveBeenCalled();
});

it('rejects mismatched source/actions policies before reading the shared database', async () => {
  const { a } = await fixture();
  const native = a.host('native-run'), standard = a.host(), legacy = a.host(undefined, false);
  const reads = vi.spyOn(a.db, 'query');
  for (const [source, actions] of [[native.source, standard.actions], [standard.source, native.actions], [native.source, legacy.actions]] as const) {
    expect(() => createDirectRunRecoveryService({ source, actions, signingKey: createSecretKey(Buffer.alloc(32, 9)) }))
      .toThrow('source evidence policy');
  }
  expect(reads).not.toHaveBeenCalled();
});

it('rejects invalid native policy combinations and unknown policy values at construction', () => {
  const resolveSender = vi.fn();
  const valid = { flowRunRepo: null, nodeExecRepo: null, deliveryMode: 'openclaw-message', retryInNewSession: true,
    resolveSender, sourceEvidence: 'native-run' };
  for (const override of [
    { retryInNewSession: undefined }, { retryInNewSession: false }, { retryInNewSession: 'true' },
    { deliveryMode: undefined }, { deliveryMode: 'other' }, { resolveSender: undefined },
    { resolveSender: undefined, sendIntervention: vi.fn() }, { sendIntervention: vi.fn() }, { supportsFencedRetry: vi.fn() },
    { sourceEvidence: null }, { sourceEvidence: 'skip-verification' },
  ]) expect(() => createRunRecoveryActions({ ...valid, ...override } as never)).toThrow();
  expect(resolveSender).not.toHaveBeenCalled();
});


it.each([undefined, 'native-run'] as const)('fixes source evidence policy at construction, including the %s default', async sourceEvidence => {
  const { a } = await fixture();
  const host = a.host(sourceEvidence);
  const changed = sourceEvidence === undefined ? 'native-run' : undefined;
  Object.assign(host.actionOptions, { sourceEvidence: changed });
  Object.assign(host.sourceOptions, { sourceEvidence: changed });
  expect(host.actions.sourceEvidence).toBe(sourceEvidence);
  expect(host.source.sourceEvidence).toBe(sourceEvidence);
  expect(Reflect.set(host.actions, 'sourceEvidence', changed)).toBe(false);
  expect(Reflect.set(host.source, 'sourceEvidence', changed)).toBe(false);
  const load = vi.spyOn(a.runs, 'findFullByFlowIdStrict');
  await host.actions.getSource(flowId);
  expect(load).toHaveBeenCalledExactlyOnceWith(flowId, { forBotRecovery: true,
    ...(sourceEvidence === 'native-run' && { includeRecoveryLaunchEvidence: false }) });
  const reads = vi.spyOn(a.db, 'query');
  await host.source.freshMessageSource(workflowId, target, 'retry', nodeId);
  expect(reads.mock.calls.some(([sql]) => /\bflow_events\b/.test(sql))).toBe(sourceEvidence === undefined);
});

it('rejects unknown source policies rather than silently normalizing them to a default', () => {
  const db = { query: vi.fn() };
  for (const sourceEvidence of [null, false, 'skip-verification']) {
    expect(() => new RunRecoveryBatchSource(db as never, { exactIds: true, sourceEvidence } as never)).toThrow('source evidence policy');
  }
  expect(db.query).not.toHaveBeenCalled();
});

it.each(['retry', 'rerun'] as const)('does not erase column launch-origin contradictions under native %s policy', async mode => {
  const { a } = await fixture();
  await a.db.exec('ALTER TABLE flow_runs ADD COLUMN launch_origin_json TEXT');
  await a.db.exec('UPDATE flow_runs SET launch_origin_json = ?', [JSON.stringify({ botId: 'other:owner', sessionId: 'old-session', sessionKey: 'old-session' })]);
  const resolveSender = vi.fn();
  const actions = createRunRecoveryActions({ flowRunRepo: new FlowRunRepository(a.db), nodeExecRepo: new NodeExecutionRepository(a.db),
    retryInNewSession: true, deliveryMode: 'openclaw-message', sourceEvidence: 'native-run', resolveSender });
  const source = new RunRecoveryBatchSource(a.db, { exactIds: true, sourceEvidence: 'native-run' });
  await expect(actions.prepare(input(mode))).rejects.toMatchObject({ code: 'invalid_source' });
  await expect(source.freshMessageSource(workflowId, target, mode, mode === 'retry' ? nodeId : null))
    .rejects.toMatchObject({ code: 'invalid_source' });
  expect(resolveSender).not.toHaveBeenCalled();
});
