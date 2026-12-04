// @vitest-environment node
import { createSecretKey } from 'node:crypto';
import { expect, it, vi } from 'vitest';
import type { FlowRunRow } from '../../repositories/flow-run-repository.js';
import { createRunRecoveryActions, RunRecoveryError, type RecoverySender } from '../run-recovery-action.js';
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest } from '../run-recovery-provenance.js';
import { createDirectRunRecoveryService } from '../run-recovery-batch/direct.js';
import { MAX_RECOVERY_ITEMS } from '../run-recovery-batch/policy.js';

const workflow = 'test-workflow', actor = 'operator', flowId = 'test-run', nodeId = 'failed-node';
const target = { flowId, completedAt: 100, epoch: 0 };
const scope = { mode: 'retry', from: '1970-01-01T00:01:00.000Z', to: '1970-01-01T00:03:00.000Z', maxRounds: 1, intervalSeconds: 60 };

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
    candidates: vi.fn(async () => [target]), failed: vi.fn(async () => target),
    failedNodes: vi.fn(async () => [nodeId]), sourceFingerprint: vi.fn<() => Promise<string | null>>(async () => 'digest-fixture'),
  };
  const options = { source, actions, signingKey: createSecretKey(Buffer.alloc(32, 1)), now: () => now };
  const service = createDirectRunRecoveryService(options);
  return { source, service, options, post, read, row, resolveSender, transportBeforeGuard, setTime: (current: number) => { now = current; } };
}

it.each(['rerun', 'retry'] as const)('previews without sending and dispatches %s once through the same OpenClaw action', async mode => {
  const { service, source, post, options } = fixture();
  const preview = await service.preview(workflow, actor, { ...scope, mode });
  expect(source.candidates).toHaveBeenCalledWith(workflow, 60, 180, MAX_RECOVERY_ITEMS + 1);
  expect(preview.items).toEqual([{ flowId, completedAt: target.completedAt, nodeId: mode === 'retry' ? nodeId : null,
    status: 'ready', detail: null, round: 0, newFlowId: null }]);
  expect(post).not.toHaveBeenCalled();
  // A different request/instance can verify the same preview with only the same signing key and reads.
  const fresh = createDirectRunRecoveryService(options);
  const result = await fresh.send(workflow, actor, flowId, preview.snapshot![flowId]);
  expect(result).toMatchObject({ flowId, status: 'sent', detail: '已发送', newFlowId: null, round: 1 });
  expect(post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ botId: 'fixture-bot:owner',
    sessionId: mode === 'retry' ? 'original-session' : null, retryTransientErrors: false, requireExplicitAcknowledgement: true,
    message: mode === 'retry' ? '/workflow retry --flowId test-run --node failed-node'
      : expect.stringMatching(/^\/workflow run test-workflow\b/) }));
});

it('rejects absent, tampered, swapped, cross-workflow, cross-actor and expired tickets before a run lookup', async () => {
  const { service, read, post, setTime } = fixture();
  const preview = await service.preview(workflow, actor, scope);
  const ticket = preview.snapshot![flowId];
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

it('does not silently send a subset when the selected window exceeds the bound', async () => {
  const { service, source, post, read } = fixture();
  source.candidates.mockResolvedValueOnce(Array.from({ length: MAX_RECOVERY_ITEMS + 1 }, (_, i) => ({ ...target, flowId: `run-${i}` })));
  const preview = await service.preview(workflow, actor, scope);
  expect(preview).toMatchObject({ hasMore: true, snapshot: null });
  expect(preview.items).toHaveLength(MAX_RECOVERY_ITEMS);
  expect(preview.items.every(item => item.status === 'skipped')).toBe(true);
  expect(read).not.toHaveBeenCalled();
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
  expect(await service.send(workflow, actor, flowId, preview.snapshot![flowId])).toMatchObject({ status: 'skipped' });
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
  expect(await service.send(workflow, actor, flowId, preview.snapshot![flowId])).toMatchObject({ status, newFlowId: null });
  expect(post).toHaveBeenCalledTimes(1);
});


it('does not let an explicitly repeated POST reuse the BaaS acknowledgment of an earlier request', async () => {
  const { service, post } = fixture();
  const { snapshot } = await service.preview(workflow, actor, scope);
  post.mockRejectedValueOnce(new Error('lost response'));
  const ticket = snapshot![flowId];
  expect((await service.send(workflow, actor, flowId, ticket)).status).toBe('unknown');
  expect(post).toHaveBeenCalledTimes(1);
  const priorId = post.mock.calls[0][0].messageId;
  post.mockResolvedValueOnce({ ok: true, messageId: priorId, sessionId: 'original-session' });
  expect((await service.send(workflow, actor, flowId, ticket)).status).toBe('unknown');
  expect(post.mock.calls[1][0].messageId).not.toBe(priorId);
});
