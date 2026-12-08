import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useCallbackCompensationBatch } from '../useCallbackCompensationBatch';
import { useCallbackCompensation } from '../useCallbackCompensation';
import * as compensation from '../../../models/callbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import { callbackCompensationCanExecute } from '../../../models/callbackCompensation';
import { callbackCompensationProgress } from '../../../models/callbackCompensationProgress';
import type { CallbackCompensationPreview, CallbackCompensationRange } from '../../../models/callbackCompensationTypes';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationContext as context,
  callbackCompensationDeferred as deferred,
  callbackCompensationPreview as base,
} from '../../../components/callback-compensation/__tests__/fixtures';

vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { preview: vi.fn(), execute: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
const scope = { workflowId: capabilities.workflowId, environment: capabilities.environment };
const range: CallbackCompensationRange = { configId: 'cfg', from: '2026-11-01T00:00:00Z', to: '2026-11-30T00:00:00Z', limit: 20 };
function page(index: number, nextCursor?: string, count = 2): CallbackCompensationPreview {
  return { ...base, previewId: `preview-${index}`, items: Array.from({ length: count }, (_, n) => ({
    ...base.items[0], itemId: `item-${index}-${n}`, flowId: `run-${index}-${n}`,
    runStatus: 'cancelled', notifyEvent: 'workflow_cancelled',
  })), summary: { eligible: count, review: 0, delivered: 0, ineligible: 0 },
  ...(nextCursor ? { nextCursor } : {}) };
}
const denied = vi.fn();
function setup() {
  return renderHook(({ ready }) => useCallbackCompensationBatch(scope, ready, denied), { initialProps: { ready: true } });
}
beforeEach(() => {
  vi.resetAllMocks();
  service.execute.mockImplementation(async (_scope, input) => ({
    itemId: input.itemId, flowId: input.flowId, state: 'received', httpStatus: 200, auditPending: false,
  }));
});

afterEach(() => vi.restoreAllMocks());

it.each(['ids', 'time'] as const)('binds resend to frozen %s selection, not editable mode or entire-range authorization', async (selection) => {
  const frozen = selection === 'ids' ? { configId: 'cfg', flowIds: ['run-1-0', 'run-1-1'] } : range;
  // Deliberately disagree with editable mode to pin the policy to the preview's frozen input.
  vi.spyOn(compensation, 'callbackCompensationRange').mockReturnValue(frozen);
  service.preview.mockResolvedValue(page(1));
  const { result } = renderHook(() => useCallbackCompensation(context, capabilities, denied));
  act(() => result.current.updateRange({ mode: selection === 'ids' ? 'time' : 'ids', runIds: 'stale-editable-id' }));
  act(() => result.current.generatePreview());
  await waitFor(() => expect(result.current.previewRange).toEqual({ ...frozen, limit: 20 }));
  act(() => result.current.setExecutionMode('range'));
  act(() => result.current.confirm());
  act(() => { result.current.setAcknowledged(true); result.current.setReceiptAcknowledged(true); });
  await act(async () => result.current.execute());
  expect(result.current.batch.batch).toMatchObject({ status: 'completed', execution: { mode: 'range' } });
  expect(service.execute).toHaveBeenCalledTimes(2);
  for (const [, input] of service.execute.mock.calls) {
    if (selection === 'ids') expect(input.resend).toBe(true);
    else expect(input).not.toHaveProperty('resend');
  }
});

it('uses a frozen original range and live cursors to process three actual pages after one authorization', async () => {
  const first = page(1, 'cursor-2'), second = page(2, 'cursor-3'), third = page(3);
  service.preview.mockResolvedValueOnce(first).mockResolvedValueOnce(second).mockResolvedValueOnce(third);
  const { result } = setup();
  const entered = { ...range, cursor: 'manually-viewed-page-3' };
  await act(async () => { await result.current.execute(third, [], undefined, entered); });
  expect(service.preview.mock.calls.map(call => call[1])).toEqual([range, { ...range, cursor: 'cursor-2' }, { ...range, cursor: 'cursor-3' }]);
  expect(entered.cursor).toBe('manually-viewed-page-3');
  expect(service.execute.mock.calls.map(call => call[1].flowId)).toEqual([
    'run-1-0', 'run-1-1', 'run-2-0', 'run-2-1', 'run-3-0', 'run-3-1',
  ]);
  expect(result.current.batch).toMatchObject({ status: 'completed', execution: {
    mode: 'range', phase: 'completed', batchNumber: 3, batchProcessed: 2, batchTotal: 2,
    scanned: 6, discovered: 6, scanComplete: true,
  } });
  expect(callbackCompensationProgress(result.current.batch)).toMatchObject({ total: 6, terminal: 6, allReceived: true });
  expect(result.current.canStartNew).toBe(true);
});

it('automatically advances across a page with no eligible records without sending review items', async () => {
  const first = page(1, 'cursor-2');
  first.items = first.items.map(item => ({ ...item, status: 'review', reasons: ['FANOUT_REQUIRES_REVIEW'] }));
  first.summary = { eligible: 0, review: 2, delivered: 0, ineligible: 0 };
  service.preview.mockResolvedValueOnce(first).mockResolvedValueOnce(page(2, 'cursor-3')).mockResolvedValueOnce(page(3, undefined, 0));
  const { result } = setup();
  await act(async () => { await result.current.execute(first, [], undefined, range); });
  expect(service.preview).toHaveBeenCalledTimes(3);
  expect(service.execute.mock.calls.map(call => call[1].flowId)).toEqual(['run-2-0', 'run-2-1']);
  expect(result.current.batch).toMatchObject({ status: 'completed', execution: { scanned: 4, discovered: 2, scanComplete: true } });
});

it.each(['unknown', 'audit'] as const)('stops after a real %s outcome and never previews or sends later pages', async kind => {
  const first = page(1, 'cursor-2'), second = page(2, 'cursor-3');
  service.preview.mockResolvedValueOnce(first).mockResolvedValueOnce(second);
  service.execute.mockImplementation(async (_scope, input) => ({
    itemId: input.itemId, flowId: input.flowId,
    state: input.flowId === 'run-2-0' ? 'unknown' : 'received', httpStatus: 200,
    auditPending: input.flowId === 'run-2-0' && kind === 'audit',
  }));
  const { result } = setup();
  await act(async () => { await result.current.execute(first, [], undefined, range); });
  expect(service.execute).toHaveBeenCalledTimes(3);
  expect(service.preview).toHaveBeenCalledTimes(2);
  expect(result.current.batch).toMatchObject({ status: 'stopped', execution: { phase: 'stopped', scanComplete: false } });
  expect(result.current.batch!.items.at(-1)).toMatchObject({ state: 'skipped' });
  expect(callbackCompensationProgress(result.current.batch).allReceived).toBe(false);
  expect(result.current.error).toContain('不会重试');
});

it('stops while the next preview is pending without treating a read as an unknown send', async () => {
  const pending = deferred<CallbackCompensationPreview>();
  const first = page(1, 'cursor-2');
  service.preview.mockResolvedValueOnce(first).mockReturnValueOnce(pending.promise);
  const { result } = setup();
  let execution!: Promise<void>;
  act(() => { execution = result.current.execute(first, [], undefined, range); });
  await waitFor(() => expect(service.preview).toHaveBeenCalledTimes(2));
  expect(result.current.batch!.execution).toMatchObject({ phase: 'previewing', scanComplete: false });
  expect(result.current.canStop).toBe(true);
  act(() => result.current.stop());
  await act(async () => { pending.resolve(page(2)); await execution; });
  expect(service.execute).toHaveBeenCalledTimes(2);
  expect(result.current.batch!.status).toBe('stopped');
  expect(callbackCompensationProgress(result.current.batch)).toMatchObject({ counts: { unknown: 0 }, allReceived: false });
});

it('lets an in-flight POST finish, skips queued items and never starts the next batch after stop', async () => {
  const pending = deferred<Awaited<ReturnType<typeof service.execute>>>();
  const first = page(1, 'cursor-2');
  service.preview.mockResolvedValue(first); service.execute.mockReturnValueOnce(pending.promise);
  const { result } = setup(); let execution!: Promise<void>;
  act(() => { execution = result.current.execute(first, [], undefined, range); });
  await waitFor(() => expect(service.execute).toHaveBeenCalledOnce());
  const signal = service.execute.mock.calls[0][2]!;
  act(() => result.current.stop()); expect(signal.aborted).toBe(false);
  await act(async () => { pending.resolve({ itemId: first.items[0].itemId, flowId: first.items[0].flowId,
    state: 'received', auditPending: false, httpStatus: 204 }); await execution; });
  expect(service.execute).toHaveBeenCalledOnce(); expect(service.preview).toHaveBeenCalledOnce();
  expect(result.current.batch!.items.map(item => item.state)).toEqual(['received', 'skipped']);
});

it.each(['initial', 'next'] as const)('stops on %s preview failure without retrying or creating an unknown delivery', async stage => {
  const first = page(1, 'cursor-2');
  if (stage === 'next') service.preview.mockResolvedValueOnce(first);
  service.preview.mockRejectedValueOnce(new Error('private-transport-details'));
  const { result } = setup();
  await act(async () => { await result.current.execute(first, [], undefined, range); });
  expect(service.preview).toHaveBeenCalledTimes(stage === 'initial' ? 1 : 2);
  expect(service.execute).toHaveBeenCalledTimes(stage === 'initial' ? 0 : 2);
  expect(result.current.batch!.status).toBe('stopped');
  expect(callbackCompensationProgress(result.current.batch).counts.unknown).toBe(0);
  expect(result.current.error).not.toContain('private-transport-details');
  expect(result.current.error).toContain('不会自动重试');
});

it('rejects a repeated cursor and prevents a repeated run from being sent under a changed fingerprint', async () => {
  const first = page(1, 'same-cursor');
  const repeated = { ...first, items: first.items.map(item => ({ ...item, itemId: `${item.itemId}-changed` })) };
  service.preview.mockResolvedValueOnce(first).mockResolvedValueOnce(repeated);
  const { result } = setup();
  await act(async () => { await result.current.execute(first, [], undefined, range); });
  expect(service.preview).toHaveBeenCalledTimes(2);
  expect(service.execute).toHaveBeenCalledTimes(2);
  expect(result.current.batch!.status).toBe('stopped');
});

it('aborts scope disposal during a next-page read and ignores its late result', async () => {
  const first = page(1, 'cursor-2'), pending = deferred<CallbackCompensationPreview>();
  service.preview.mockResolvedValueOnce(first).mockReturnValueOnce(pending.promise);
  const { result, unmount } = setup(); let execution!: Promise<void>;
  act(() => { execution = result.current.execute(first, [], undefined, range); });
  await waitFor(() => expect(service.preview).toHaveBeenCalledTimes(2));
  const signal = service.preview.mock.calls[1][2]!; unmount(); expect(signal.aborted).toBe(true);
  await act(async () => { pending.resolve(page(2)); await execution; });
  expect(service.execute).toHaveBeenCalledTimes(2);
});

it('does not start a new item after execution capability is disabled during a page read', async () => {
  const first = page(1), pending = deferred<CallbackCompensationPreview>();
  service.preview.mockReturnValue(pending.promise);
  const { result, rerender } = setup(); let execution!: Promise<void>;
  act(() => { execution = result.current.execute(first, [], undefined, range); });
  rerender({ ready: false });
  await act(async () => { pending.resolve(first); await execution; });
  expect(service.execute).not.toHaveBeenCalled(); expect(result.current.batch!.status).toBe('stopped');
});

it('stops without sending if a freshly read receiver differs from the confirmed origin', async () => {
  const first = page(1);
  service.preview.mockResolvedValue({ ...first, receiver: { ...first.receiver, targetOrigin: 'https://other.example' } });
  const { result } = setup();
  await act(async () => { await result.current.execute(first, [], undefined, range); });
  expect(service.execute).not.toHaveBeenCalled(); expect(result.current.batch!.status).toBe('stopped');
});

it('keeps manually selected current-page execution bounded even when a next cursor exists', async () => {
  const first = page(1, 'cursor-2'), { result } = setup();
  await act(async () => { await result.current.execute(first, [first.items[1].itemId]); });
  expect(service.preview).not.toHaveBeenCalled(); expect(service.execute).toHaveBeenCalledOnce();
  expect(service.execute.mock.calls[0][1].flowId).toBe('run-1-1');
  expect(result.current.batch!.execution).toMatchObject({ mode: 'page', discovered: 1, scanComplete: true });
});

it('requires explicit range authorization to continue an empty eligible page', () => {
  const preview = page(1, 'cursor-2', 0);
  const input = { capabilities, preview, itemIds: [], acknowledged: true, now: Date.now() };
  expect(callbackCompensationCanExecute(input)).toBe(false);
  expect(callbackCompensationCanExecute({ ...input, executionMode: 'range' })).toBe(true);
  expect(callbackCompensationCanExecute({ ...input, executionMode: 'range', acknowledged: false })).toBe(false);
  expect(callbackCompensationCanExecute({ ...input, preview: page(9, undefined, 0), executionMode: 'range' })).toBe(true);
});
