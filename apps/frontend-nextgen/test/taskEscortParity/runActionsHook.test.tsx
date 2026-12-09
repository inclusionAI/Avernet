/** @jest-environment jsdom */
import { notifySuccess } from '@/components/ui/notify';
import { useRunActions } from '@/hooks/taskEscortParity/useRunActions';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { act, renderHook } from '@testing-library/react';
import { actionContext as baseContext, actionRun as run, actionScope as scope, analysisReceipt, diagnosisReceipt, rerunReceipt, deferred } from './runActionFixtures';

jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/services/taskEscortParity/runActionsService', () => ({ runActionsService: {
  analyze: jest.fn(), diagnose: jest.fn(), rerun: jest.fn(), deleteRun: jest.fn(),
} }));
const api = jest.mocked(runActionsService);
let context = baseContext;
beforeEach(() => {
  jest.resetAllMocks();
  context = { ...baseContext, scopeKey: `${baseContext.scopeKey}:${expect.getState().currentTestName}` };
  api.analyze.mockResolvedValue(analysisReceipt as never);
  api.diagnose.mockResolvedValue(diagnosisReceipt as never);
  api.rerun.mockResolvedValue(rerunReceipt as never);
  api.deleteRun.mockResolvedValue({ deleted: true } as never);
});

it('opens read-only, rejects foreign workflow and unready targets, dispatches only the selected exact scope', async () => {
  const changed = jest.fn();
  const deleted = jest.fn();
  const { result, rerender } = renderHook(({ ctx }) => useRunActions(ctx, changed, deleted), { initialProps: { ctx: context } });
  act(() => result.current.open('rerun', { ...run, workflowId: 'other' }));
  expect(result.current.selection).toBeNull();
  act(() => result.current.open('rerun', run));
  expect(api.rerun).not.toHaveBeenCalled();
  await act(async () => { await result.current.dispatch(); });
  expect(api.rerun).toHaveBeenCalledWith(scope, undefined, expect.any(Function));
  expect(result.current.attempt).toMatchObject({ locked: true, busy: false });
  expect(result.current.attempt?.message).toContain('尚未确认新 Run');
  expect(deleted).not.toHaveBeenCalled();
  rerender({ ctx: { ...context, ready: false } });
  expect(result.current.selection).toBeNull();
  act(() => result.current.open('delete', run));
  await act(async () => { await result.current.dispatch(); });
  expect(api.deleteRun).not.toHaveBeenCalled();
});

it('latches same-tick double clicks and cannot close or start another action while the write is in flight', async () => {
  const pending = deferred<typeof rerunReceipt>();
  api.rerun.mockReturnValue(pending.promise as never);
  const { result } = renderHook(() => useRunActions(context, jest.fn(), jest.fn()));
  act(() => result.current.open('rerun', run));
  let first!: Promise<void>;
  act(() => { first = result.current.dispatch(); void result.current.dispatch(); result.current.close(); });
  expect(api.rerun).toHaveBeenCalledTimes(1);
  expect(result.current.selection?.kind).toBe('rerun');
  act(() => result.current.open('delete', run));
  await act(async () => { await result.current.dispatch(); });
  expect(api.deleteRun).not.toHaveBeenCalled();
  await act(async () => { pending.resolve(rerunReceipt); await first; });
});

it.each([undefined, 408, 409, 500])('locks an unknown/ambiguous receipt (%s) across close/reopen and read refresh, without retransmitting', async (status) => {
  const failure = Object.assign(new Error('lost response'), { status, toastKey: 'run-action' });
  api.rerun.mockRejectedValue(failure);
  const cancel = jest.spyOn(useErrorNotifyStore.getState(), 'cancel');
  const changed = jest.fn();
  const { result } = renderHook(() => useRunActions(context, changed, jest.fn()));
  act(() => result.current.open('rerun', run));
  await act(async () => { await result.current.dispatch(); });
  expect(result.current.attempt).toMatchObject({ locked: true, busy: false, error: 'lost response' });
  expect(result.current.attempt?.message).toContain('不会自动重发');
  expect(cancel).toHaveBeenCalledWith('run-action');
  act(() => result.current.close());
  act(() => result.current.open('rerun', run));
  await act(async () => { await result.current.refresh(); await result.current.dispatch(); });
  expect(api.rerun).toHaveBeenCalledTimes(1);
  expect(changed).toHaveBeenCalledTimes(1);
  expect(notifySuccess).not.toHaveBeenCalled();
  cancel.mockRestore();
});

it('keeps verified receipts locked after both parent and detail refresh failures', async () => {
  const changed = jest.fn().mockRejectedValueOnce(new Error('list unavailable')).mockResolvedValue(undefined);
  const detail = jest.fn().mockRejectedValue(new Error('detail unavailable'));
  const { result } = renderHook(() => useRunActions(context, changed, jest.fn()));
  act(() => result.current.open('analyze', run, detail));
  await act(async () => { await result.current.dispatch({ botId: 'bot' }); });
  expect(result.current.attempt?.analysis).toEqual(analysisReceipt);
  expect(result.current.attempt?.message).toContain('刷新失败');
  await act(async () => { await expect(result.current.refresh()).rejects.toThrow('detail unavailable'); await result.current.dispatch(); });
  expect(api.analyze).toHaveBeenCalledTimes(1);
  expect(result.current.attempt?.locked).toBe(true);
});

it('exits the deleted detail even when refreshing the list fails and never repeats deletion', async () => {
  const changed = jest.fn().mockRejectedValue(new Error('refresh failed'));
  const deleted = jest.fn();
  const { result } = renderHook(() => useRunActions({ ...context, query: { runId: run.id } }, changed, deleted));
  act(() => result.current.open('delete', run));
  expect(api.deleteRun).not.toHaveBeenCalled();
  await act(async () => { await result.current.dispatch(); });
  expect(deleted).toHaveBeenCalledWith(run.id);
  expect(result.current.selection).toBeNull();
  act(() => result.current.open('delete', run));
  await act(async () => { await result.current.dispatch(); });
  expect(api.deleteRun).toHaveBeenCalledTimes(1);
});

it.each([{ scopeKey: 'other' }, { userId: 'bob' }, { workflowId: 'other' }, { query: { runId: 'other-run' } }, { ready: false }])(
  'ignores late write effects after a scope transition %j, including captured callbacks', async (patch) => {
    const pending = deferred<typeof diagnosisReceipt>();
    api.diagnose.mockReturnValue(pending.promise as never);
    const changed = jest.fn(), deleted = jest.fn();
    const { result, rerender } = renderHook(({ ctx }) => useRunActions(ctx, changed, deleted), { initialProps: { ctx: context } });
    act(() => result.current.open('repair', run));
    const old = result.current;
    let request!: Promise<void>;
    act(() => { request = old.dispatch({ customPrompt: 'look at failed node' }); });
    rerender({ ctx: { ...context, ...patch } });
    expect(result.current.selection).toBeNull();
    await act(async () => { pending.resolve(diagnosisReceipt); await request; await old.dispatch(); old.open('rerun', run); });
    expect(api.diagnose).toHaveBeenCalledTimes(1);
    expect(changed).not.toHaveBeenCalled();
    expect(deleted).not.toHaveBeenCalled();
    expect(notifySuccess).not.toHaveBeenCalled();
    expect(result.current.selection).toBeNull();
  },
);

it('ignores a late write completion after unmount and allows explicit retry only for a definite rejection', async () => {
  api.rerun.mockRejectedValueOnce(Object.assign(new Error('permission denied'), { status: 403 })).mockResolvedValue(rerunReceipt as never);
  const changed = jest.fn();
  const { result, unmount } = renderHook(() => useRunActions(context, changed, jest.fn()));
  act(() => result.current.open('rerun', run));
  await act(async () => { await result.current.dispatch(); });
  expect(result.current.attempt?.locked).toBe(false);
  const pending = deferred<typeof rerunReceipt>();
  api.rerun.mockReturnValue(pending.promise as never);
  let request!: Promise<void>;
  act(() => { request = result.current.dispatch(); });
  unmount();
  await act(async () => { pending.resolve(rerunReceipt); await request; });
  expect(changed).not.toHaveBeenCalled();
  expect(notifySuccess).not.toHaveBeenCalled();
});

it('recognizes a proven pre-dispatch rejection and permits an explicit retry, but never claims analysis completion from its receipt', async () => {
  api.analyze.mockRejectedValueOnce(Object.assign(new Error('capability lookup invalid'), { status: 409, dispatched: false, unknownOutcome: false }))
    .mockResolvedValue({ ...analysisReceipt, status: 'completed' } as never);
  const { result } = renderHook(() => useRunActions(context, jest.fn(), jest.fn()));
  act(() => result.current.open('analyze', run));
  await act(async () => { await result.current.dispatch({ botId: 'bot' }); });
  expect(result.current.attempt?.locked).toBe(false);
  await act(async () => { await result.current.dispatch({ botId: 'bot' }); });
  expect(result.current.attempt?.message).toContain('等待实际分析结果');
  expect(result.current.attempt?.message).not.toContain('分析已完成');
  expect(result.current.attempt?.locked).toBe(true);
  expect(api.analyze).toHaveBeenCalledTimes(2);
});

it('does not replay stale dialog callbacks or refresh/close a different selected Run', async () => {
  const changed = jest.fn(), firstDetail = jest.fn();
  const { result } = renderHook(() => useRunActions(context, changed, jest.fn()));
  act(() => result.current.open('analyze', run, firstDetail));
  const previous = result.current;
  act(() => result.current.open('delete', { ...run, id: 'other-run' }));
  await act(async () => { await previous.dispatch({ botId: 'bot' }); await previous.refresh(); previous.close(); });
  expect(api.analyze).not.toHaveBeenCalled();
  expect(changed).not.toHaveBeenCalled();
  expect(firstDetail).not.toHaveBeenCalled();
  expect(result.current.selection?.run.id).toBe('other-run');
});
