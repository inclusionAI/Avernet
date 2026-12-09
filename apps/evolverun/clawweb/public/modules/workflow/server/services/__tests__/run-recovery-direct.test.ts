// @vitest-environment node
import { createSecretKey } from 'node:crypto';
import { expect, it, vi } from 'vitest';
import type { FlowRunRow } from '../../repositories/flow-run-repository.js';
import { createRunRecoveryActions, RunRecoveryError, type RecoverySender } from '../run-recovery-action.js';
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest } from '../run-recovery-provenance.js';
import { createDirectRunRecoveryService, DIRECT_RECOVERY_PAGE_SIZE } from '../run-recovery-batch/direct.js';
import { MAX_RECOVERY_ITEMS } from '../run-recovery-batch/policy.js';

const workflow = 'test-workflow', actor = 'operator', flowId = 'test-run', nodeId = 'failed-node';
const target = { flowId, completedAt: 100, epoch: 0 };
const scope = { paging: true, mode: 'retry', from: '1970-01-01T00:01:00.000Z', to: '1970-01-01T00:03:00.000Z', maxRounds: 1, intervalSeconds: 60 };

function fixture() {
  let now = 200_000;
  const origin = { originBotId: 'fixture-bot:owner', originSessionId: 'original-session', originSessionKey: 'original-session' };
  const row = {
    flow_id: flowId, workflow_id: workflow, status: 'failed', origin_bot_id: origin.originBotId,
    origin_session_id: origin.originSessionId, origin_session_key: origin.originSessionKey,
    input_json: '{"message":"fixture launch"}', params_json: null, credentials_json: null, state_json: null,
    recovery_launch_origin_digest: recoveryLaunchOriginDigest(captureRecoveryLaunchOrigin(origin)!),
  } as FlowRunRow;
  const post = vi.fn<RecoverySender>().mockImplementation(async input => ({ ok: true, messageId: input.messageId,
    sessionId: input.sessionId ?? 'fresh-session' }));
  const transportBeforeGuard = vi.fn(async () => {});
  const resolveSender = vi.fn(async () => async (input: Parameters<RecoverySender>[0]) => {
    await transportBeforeGuard();
    if (input.authorizeSend && !await input.authorizeSend()) return { ok: false, failureKind: 'uncertain' as const };
    return post(input);
  });
  const read = vi.fn(async () => row);
  const actions = createRunRecoveryActions({ deliveryMode: 'openclaw-message', resolveSender,
    flowRunRepo: { findFullByFlowIdStrict: read },
    nodeExecRepo: { findExecutionRecordsByFlowIdStrict: vi.fn(async () => [{
      flow_id: flowId, workflow_id: workflow, node_id: nodeId, status: 'failed',
    } as never]) } });
  const source = {
    candidates: vi.fn(async (_wf: string, _from: number, _to: number, _limit: number) => [target]),
    rangeCandidates: vi.fn(async (_wf: string, _from: number, _to: number, _limit: number, _before?: string) => [{ id: '1', target }]),
    failed: vi.fn(async (_wf: string, _id: string) => target), failedNodes: vi.fn(async () => [nodeId]),
    sourceFingerprint: vi.fn(async (_wf: string, _id: string): Promise<string | null> => 'digest-fixture'),
  };
  const options = { source, actions, signingKey: createSecretKey(Buffer.alloc(32, 1)), now: () => now };
  const service = createDirectRunRecoveryService(options);
  return { source, service, options, post, read, row, resolveSender, transportBeforeGuard, setTime: (current: number) => { now = current; } };
}

it.each(['rerun', 'retry'] as const)('previews without sending and dispatches %s once through the same OpenClaw action', async mode => {
  const { service, source, post, options } = fixture();
  const preview = await service.preview(workflow, actor, { ...scope, mode });
  expect(source.rangeCandidates).toHaveBeenCalledWith(workflow, 60, 180, DIRECT_RECOVERY_PAGE_SIZE + 1, undefined);
  expect(preview).toMatchObject({ hasMore: false, continuation: null });
  expect(preview.items).toEqual([{ flowId, completedAt: target.completedAt, nodeId: mode === 'retry' ? nodeId : null,
    status: 'ready', detail: null, round: 0, newFlowId: null }]);
  expect(post).not.toHaveBeenCalled();
  // A different request/instance can verify the same preview with only the same signing key and reads.
  const fresh = createDirectRunRecoveryService(options);
  const result = await fresh.send(workflow, actor, flowId, preview.snapshot[flowId]);
  expect(result).toMatchObject({ flowId, status: 'sent', detail: '已发送', newFlowId: null, round: 1 });
  expect(post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ botId: 'fixture-bot:owner',
    sessionId: mode === 'retry' ? 'original-session' : null, retryTransientErrors: false, requireExplicitAcknowledgement: true,
    message: mode === 'retry' ? '/workflow retry --flowId test-run --node failed-node'
      : expect.stringMatching(/^\/workflow run test-workflow\b/) }));
});

it('keeps fixed previews and the old response shape for assets that do not opt in', async () => {
  const { service, source, post } = fixture();
  const { paging: _paging, ...oldScope } = scope;
  const rows = Array.from({ length: DIRECT_RECOVERY_PAGE_SIZE + 1 }, (_, i) => ({ ...target, flowId: i ? `run-${i}` : flowId }));
  source.candidates.mockResolvedValueOnce(rows);
  const preview = await service.preview(workflow, actor, oldScope);
  expect(preview.items).toHaveLength(DIRECT_RECOVERY_PAGE_SIZE + 1);
  expect(preview).toMatchObject({ hasMore: false, snapshot: { [flowId]: expect.any(String) } });
  expect(preview).not.toHaveProperty('continuation');
  expect(source.candidates).toHaveBeenCalledWith(workflow, 60, 180, MAX_RECOVERY_ITEMS + 1);
  expect(source.rangeCandidates).not.toHaveBeenCalled();
  source.candidates.mockResolvedValueOnce(Array.from({ length: MAX_RECOVERY_ITEMS + 1 }, (_, i) => ({ ...target, flowId: `run-${i}` })));
  const overLimit = await service.preview(workflow, actor, oldScope);
  expect(overLimit).toMatchObject({ hasMore: true, snapshot: null });
  expect(overLimit.items).toHaveLength(MAX_RECOVERY_ITEMS);
  expect(overLimit).not.toHaveProperty('continuation');
  expect(post).not.toHaveBeenCalled();
});

it('rejects absent, tampered, swapped, cross-workflow, cross-actor and expired tickets before a run lookup', async () => {
  const { service, read, post, setTime } = fixture();
  const preview = await service.preview(workflow, actor, scope);
  const ticket = preview.snapshot[flowId];
  read.mockClear();
  for (const args of [[workflow, actor, flowId, ''], [workflow, actor, flowId, `${ticket}x`],
    [workflow, actor, flowId, `${ticket[0] === 'x' ? 'y' : 'x'}${ticket.slice(1)}`],
    [workflow, actor, 'other-run', ticket], [workflow, 'other-operator', flowId, ticket],
    ['other-workflow', actor, flowId, ticket]] as const) {
    await expect(service.send(...args)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
  }
  setTime(preview.expiresAt);
  await expect(service.send(workflow, actor, flowId, ticket)).rejects.toMatchObject({ code: 'RECOVERY_PREVIEW_EXPIRED' });
  expect(read).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
});

it.each(['retry', 'rerun'] as const)('scans a >200-run scope in bounded pages for %s, even if the first page is all skipped', async mode => {
  const { service, source, options, post, setTime } = fixture();
  // Every row has the same completion second. The last one has enough evidence to send.
  const rows = Array.from({ length: 205 }, (_, i) => ({ id: String(205 - i),
    target: { ...target, flowId: i === 204 ? flowId : `run-${i}` } }));
  source.rangeCandidates.mockImplementation(async (_wf, _from, _to, limit, before) =>
    rows.filter(row => before === undefined || BigInt(row.id) < BigInt(before)).slice(0, limit));
  source.failed.mockImplementation(async (_, id) => rows.find(row => row.target.flowId === id)!.target);
  source.sourceFingerprint.mockImplementation(async (_, id) => id === flowId ? 'digest-fixture' : null);
  let page = await service.preview(workflow, actor, { ...scope, mode, to: '1970-01-01T00:05:00.000Z' });
  const firstExpiry = page.expiresAt;
  expect(page).toMatchObject({ hasMore: true, snapshot: {}, continuation: expect.any(String) });
  expect(page.items).toHaveLength(DIRECT_RECOVERY_PAGE_SIZE);
  expect(page.items.every(item => item.status === 'skipped' && item.detail?.includes('原始运行信息'))).toBe(true);
  expect(source.sourceFingerprint).toHaveBeenCalledTimes(DIRECT_RECOVERY_PAGE_SIZE);
  expect(source.rangeCandidates).toHaveBeenCalledExactlyOnceWith(workflow, 60, 199, DIRECT_RECOVERY_PAGE_SIZE + 1, undefined);
  setTime(210_000);
  // A stateless continuation works on another instance and keeps the original time bounds.
  const fresh = createDirectRunRecoveryService(options);
  const seen = page.items.map(item => item.flowId);
  for (let i = 1; page.continuation && i < 20; i++) {
    page = await fresh.preview(workflow, actor, { continuation: page.continuation });
    expect(source.rangeCandidates).toHaveBeenLastCalledWith(workflow, 60, 199, DIRECT_RECOVERY_PAGE_SIZE + 1,
      String(206 - DIRECT_RECOVERY_PAGE_SIZE * i));
    seen.push(...page.items.map(item => item.flowId));
  }
  expect(seen).toEqual(rows.map(row => row.target.flowId));
  expect(page).toMatchObject({ hasMore: false, continuation: null, snapshot: { [flowId]: expect.any(String) } });
  expect(page.expiresAt).toBeGreaterThan(firstExpiry);
  expect(post).not.toHaveBeenCalled();
  expect(await fresh.send(workflow, actor, flowId, page.snapshot[flowId])).toMatchObject({ status: 'sent' });
  expect(post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ sessionId: mode === 'retry' ? 'original-session' : null }));
});

it('rejects expired, modified, cross-scope, or incorrectly typed continuation tokens before querying the next page', async () => {
  const { service, source, post, setTime } = fixture();
  source.rangeCandidates.mockResolvedValueOnce(Array.from({ length: DIRECT_RECOVERY_PAGE_SIZE + 1 }, (_, i) =>
    ({ id: String(90 - i), target: i === 0 ? target : { ...target, flowId: `other-${i}` } })));
  const preview = await service.preview(workflow, actor, scope);
  const continuation = preview.continuation!;
  const ticket = preview.snapshot[flowId];
  source.rangeCandidates.mockClear();
  for (const [wf, user, body] of [
    [workflow, actor, { continuation: `${continuation}x` }],
    [workflow, actor, { continuation: `${continuation[0] === 'x' ? 'y' : 'x'}${continuation.slice(1)}` }],
    [workflow, actor, { continuation, to: scope.to }],
    [workflow, actor, { continuation: ticket }],
    [workflow, 'other-actor', { continuation }],
    ['other-workflow', actor, { continuation }],
  ] as const) await expect(service.preview(wf, user, body)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
  await expect(service.send(workflow, actor, flowId, continuation)).rejects.toMatchObject({ code: 'INVALID_RECOVERY_CONFIRMATION' });
  setTime(preview.expiresAt);
  await expect(service.preview(workflow, actor, { continuation })).rejects.toMatchObject({ code: 'RECOVERY_PREVIEW_EXPIRED' });
  expect(source.rangeCandidates).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
  for (const input of [{ ...scope, maxRounds: 2 }, { ...scope, executionScope: 'range' }]) {
    await expect(service.preview(workflow, actor, input)).rejects.toMatchObject({ code: 'RECOVERY_MANUAL_ONLY' });
  }
});

it('issues no ticket for missing launch evidence, ambiguous failure or an unverified original session', async () => {
  const { service, source, resolveSender, post, read, row } = fixture();
  source.sourceFingerprint.mockResolvedValueOnce(null);
  source.failedNodes.mockResolvedValueOnce([nodeId, 'another-node']);
  resolveSender.mockRejectedValueOnce(new RunRecoveryError('original_session_unavailable'));
  for (const detail of [/原始运行信息/, /多个失败节点/, /无法确认原 OpenClaw 会话/]) {
    const preview = await service.preview(workflow, actor, scope);
    expect(preview.items[0]).toMatchObject({ status: 'skipped', detail: expect.stringMatching(detail) });
    expect(preview.snapshot).toEqual({});
  }
  read.mockResolvedValue({ ...row, recovery_launch_origin_digest: null });
  expect((await service.preview(workflow, actor, scope)).snapshot).toEqual({});
  expect(post).not.toHaveBeenCalled();
});

it.each(['generation', 'origin', 'node'] as const)('rechecks changed %s even after transport preparation', async field => {
  const { service, source, post, transportBeforeGuard } = fixture();
  const preview = await service.preview(workflow, actor, scope);
  transportBeforeGuard.mockImplementationOnce(async () => {
    if (field === 'generation') source.failed.mockResolvedValue({ ...target, epoch: 1 });
    if (field === 'origin') source.sourceFingerprint.mockResolvedValue('updated');
    if (field === 'node') source.failedNodes.mockResolvedValue(['new-node']);
  });
  expect(await service.send(workflow, actor, flowId, preview.snapshot[flowId])).toMatchObject({ status: 'skipped' });
  expect(post).not.toHaveBeenCalled();
});

it.each([
  [{ ok: true, messageId: 'wrong-id', sessionId: 'original-session' }, 'unknown'],
  [{ ok: false, failureKind: 'rejected' }, 'failed'],
  [null, 'unknown'],
] as const)('distinguishes unconfirmed and rejected transport results without resending: %j', async (receipt, status) => {
  const { service, post } = fixture();
  if (receipt) post.mockResolvedValueOnce(receipt);
  else post.mockRejectedValueOnce(new Error('timeout'));
  const preview = await service.preview(workflow, actor, scope);
  expect(await service.send(workflow, actor, flowId, preview.snapshot[flowId])).toMatchObject({ status, newFlowId: null });
  expect(post).toHaveBeenCalledTimes(1);
});


it('does not let an explicitly repeated POST reuse the BaaS acknowledgment of an earlier request', async () => {
  const { service, post } = fixture();
  const { snapshot } = await service.preview(workflow, actor, scope);
  post.mockRejectedValueOnce(new Error('lost response'));
  const ticket = snapshot[flowId];
  expect((await service.send(workflow, actor, flowId, ticket)).status).toBe('unknown');
  expect(post).toHaveBeenCalledTimes(1);
  const priorId = post.mock.calls[0][0].messageId;
  post.mockResolvedValueOnce({ ok: true, messageId: priorId, sessionId: 'original-session' });
  expect((await service.send(workflow, actor, flowId, ticket)).status).toBe('unknown');
  expect(post.mock.calls[1][0].messageId).not.toBe(priorId);
});
