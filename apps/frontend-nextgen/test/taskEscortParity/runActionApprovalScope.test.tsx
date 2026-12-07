/** @jest-environment jsdom */
import type { ApprovalDetail, ApprovalResolveResult } from '@/domain/approvalWorkbench';
import { useApprovalDetail, type ApprovalScope } from '@/hooks/approvalWorkbench';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import { act, renderHook, waitFor } from '@testing-library/react';
import { deferred } from './runActionFixtures';

// Preserve real principal verification, detail parsing/permissions and submission hooks.
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({ approvalWorkbenchController: {
  principal: jest.fn(), search: jest.fn(), detail: jest.fn(), resolve: jest.fn(),
} }));
const api = jest.mocked(approvalWorkbenchController);
const scope: ApprovalScope = { key: 'workspace', userId: 'alice', workflowId: 'wf', flowId: 'run-A', ready: true };
const detail: ApprovalDetail = {
  id: 41, workflowId: 'wf', flowId: 'run-A', nodeId: 'approval', workflowTitle: 'Workflow',
  approvalType: 'HUMAN_CONFIRM', message: 'Check this exact Run', cardFields: [], sections: [],
  approvalPolicy: 'all', approvedBy: [], rejectedBy: [], status: 'pending', taskStatus: 'pending',
  deliveryMode: 'inbox', createdAt: 1, resolvedAt: null, comment: null, runStatus: 'waiting',
  approverIds: ['alice'], approverNames: ['Alice'], notificationIds: [], notificationNames: [],
  paramsJson: '{}', inputJson: '{}', inputSnapshotAt: 1, isApprover: true, canAct: true,
};
const resolved: ApprovalResolveResult = { ok: true, action: 'approve', status: 'approved', approvedBy: ['alice'], rejectedBy: [] };
beforeEach(() => {
  jest.resetAllMocks();
  api.principal.mockResolvedValue({ userId: 'alice', isAdmin: false });
  api.detail.mockResolvedValue(detail);
  api.resolve.mockResolvedValue(resolved);
});

it('rejects a same-workflow foreign-run detail including its canAct, so neither vote can dispatch', async () => {
  api.detail.mockResolvedValue({ ...detail, flowId: 'foreign-run', canAct: true });
  const { result } = renderHook(() => useApprovalDetail(scope, 41));
  await waitFor(() => expect((result.current.error as Error)?.message).toBe('该审批不属于当前运行。'));
  expect(result.current.detail).toBeNull();
  expect(result.current.canAct).toBe(false);
  await act(async () => {
    expect(await result.current.submit({ action: 'approve' })).toEqual({ status: 'blocked' });
    expect(await result.current.submit({ action: 'reject' })).toEqual({ status: 'blocked' });
  });
  expect(api.resolve).not.toHaveBeenCalled();
});

it('keeps the ordinary workbench workflow-only behavior when no flowId is supplied', async () => {
  const ordinaryScope: ApprovalScope = { key: scope.key, userId: scope.userId, workflowId: scope.workflowId, ready: true };
  api.detail.mockResolvedValue({ ...detail, flowId: 'another-run' });
  const changed = jest.fn();
  const { result } = renderHook(() => useApprovalDetail(ordinaryScope, 41, changed));
  await waitFor(() => expect(result.current.canAct).toBe(true));
  expect(result.current.detail?.flowId).toBe('another-run');
  await act(async () => expect(await result.current.submit({ action: 'approve' })).toEqual({ status: 'submitted' }));
  expect(api.resolve).toHaveBeenCalledWith(41, { action: 'approve' }, expect.any(AbortSignal));
  expect(changed).toHaveBeenCalledTimes(1);
});

it('rotates flow-only A-B-A detail reads during render and permanently retires old submit/reload callbacks', async () => {
  const b = deferred<ApprovalDetail>(), a2 = deferred<ApprovalDetail>();
  api.detail.mockResolvedValueOnce(detail).mockReturnValueOnce(b.promise).mockReturnValueOnce(a2.promise);
  const frames: Array<{ flowId?: string; data: ApprovalDetail | null; canAct: boolean }> = [];
  const { result, rerender } = renderHook(({ currentScope }) => {
    const state = useApprovalDetail(currentScope, 41);
    frames.push({ flowId: currentScope.flowId, data: state.detail, canAct: state.canAct });
    return state;
  }, { initialProps: { currentScope: scope } });
  await waitFor(() => expect(result.current.canAct).toBe(true));
  const originalSubmit = result.current.submit, originalReload = result.current.reload;
  const beforeB = frames.length;
  rerender({ currentScope: { ...scope, flowId: 'run-B' } });
  expect(frames[beforeB]).toEqual({ flowId: 'run-B', data: null, canAct: false });
  const bSubmit = result.current.submit, bReload = result.current.reload;
  const beforeA2 = frames.length;
  rerender({ currentScope: scope });
  expect(frames[beforeA2]).toEqual({ flowId: 'run-A', data: null, canAct: false });
  await act(async () => {
    a2.resolve({ ...detail, message: 'Newest A' });
    b.resolve({ ...detail, flowId: 'run-B', message: 'Obsolete B' });
  });
  await waitFor(() => expect(result.current.detail?.message).toBe('Newest A'));
  expect(result.current.canAct).toBe(true);
  await act(async () => {
    expect(await originalSubmit({ action: 'approve' })).toEqual({ status: 'stale' });
    expect(await bSubmit({ action: 'reject' })).toEqual({ status: 'stale' });
    expect(await originalReload()).toBe(false);
    expect(await bReload()).toBe(false);
  });
  expect(api.detail).toHaveBeenCalledTimes(3);
  expect(api.detail.mock.calls[1][1]?.aborted).toBe(true);
  expect(api.resolve).not.toHaveBeenCalled();
  expect(api.principal).toHaveBeenCalledTimes(1);
});

it('ignores an already-dispatched vote completion after a flow-only transition without refreshing or voting in the new Run', async () => {
  const receipt = deferred<ApprovalResolveResult>();
  api.resolve.mockReturnValueOnce(receipt.promise);
  const changed = jest.fn();
  const { result, rerender } = renderHook(({ currentScope }) => useApprovalDetail(currentScope, 41, changed), {
    initialProps: { currentScope: scope },
  });
  await waitFor(() => expect(result.current.canAct).toBe(true));
  let submission!: ReturnType<typeof result.current.submit>;
  act(() => { submission = result.current.submit({ action: 'approve' }); });
  expect(api.resolve).toHaveBeenCalledTimes(1);
  api.detail.mockResolvedValue({ ...detail, flowId: 'run-B', message: 'Run B', canAct: false });
  rerender({ currentScope: { ...scope, flowId: 'run-B' } });
  await waitFor(() => expect(result.current.detail?.message).toBe('Run B'));
  await act(async () => {
    receipt.resolve(resolved);
    expect(await submission).toEqual({ status: 'stale' });
  });
  expect(changed).not.toHaveBeenCalled();
  expect(api.detail).toHaveBeenCalledTimes(2);
  expect(api.resolve).toHaveBeenCalledTimes(1);
  expect(result.current.submitMessage).toBeNull();
  expect(result.current.canAct).toBe(false);
});
