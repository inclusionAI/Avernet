/** @jest-environment jsdom */
import type {
  ApprovalDetail, ApprovalItem, ApprovalPage, ApprovalPrincipal, ApprovalResolvePayload,
  ApprovalResolveResult,
} from '@/domain/approvalWorkbench';
import { ApprovalValidationError } from '@/domain/approvalWorkbench';
import { StrictMode } from 'react';
import { useApprovalDetail, useApprovalWorkbench } from '@/hooks/approvalWorkbench';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import { act, renderHook, waitFor } from '@testing-library/react';

// This is the only mocked boundary: hooks must consume validated domain values,
// never a real request, a business-runtime fallback, or a mocked permission hook.
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({
  approvalWorkbenchController: {
    principal: jest.fn(), search: jest.fn(), detail: jest.fn(), resolve: jest.fn(),
  },
}));

const controller = jest.mocked(approvalWorkbenchController);
type Scope = Parameters<typeof useApprovalWorkbench>[0];
const principal: ApprovalPrincipal = { userId: '000123', isAdmin: false };
const scopeA: Scope = { key: 'session-A', workflowId: 'workflow-1', ready: true, userId: '000123' };
const scopeB: Scope = { key: 'session-B', workflowId: 'workflow-1', ready: true, userId: '000456' };
const payload: ApprovalResolvePayload = {
  action: 'approve', comment: '  Keep this draft exactly  ',
  detail: { checks: { decision: 'customize', value: ' untouched ', expected: null } },
};
const resolved: ApprovalResolveResult = {
  ok: true, action: 'approve', status: 'approved', approvedBy: ['000123'], rejectedBy: [],
};

function item(cardId = 1): ApprovalItem {
  return {
    cardId, flowId: `flow-${cardId}`, nodeId: 'approval', workflowId: 'workflow-1',
    workflowTitle: 'Expense review', message: 'Please review', status: 'pending',
    taskStatus: 'pending', personalStatus: 'pending', canAct: true, actionability: 'available',
    approverIds: ['000123'], approverNames: ['Reviewer'], notificationIds: null,
    notificationNames: null, paramsJson: null, inputJson: null, inputSnapshotAt: null,
    createdAt: 1796515200, approvalUrl: `/approval/${cardId}`,
  };
}

function page(items: ApprovalItem[] = [item()], nextCursor: string | null = null): ApprovalPage {
  return {
    role: 'approver', items, nextCursor,
    page: { returned: items.length, hasMore: nextCursor !== null, nextCursor },
  };
}

function detail(id = 1, patch: Partial<ApprovalDetail> = {}): ApprovalDetail {
  return {
    id, flowId: `flow-${id}`, nodeId: 'approval', workflowId: 'workflow-1',
    workflowTitle: 'Expense review', approvalType: 'HUMAN_CONFIRM', message: 'Please review',
    cardFields: [], approvalPolicy: 'all', approvedBy: [], rejectedBy: [], status: 'pending',
    taskStatus: 'pending', deliveryMode: 'inbox', createdAt: 1796515200, resolvedAt: null,
    comment: null, runStatus: null, approverIds: ['000123'], approverNames: ['Reviewer'],
    notificationIds: [], notificationNames: [], paramsJson: null, inputJson: null,
    inputSnapshotAt: null, isApprover: true, canAct: true, ...patch,
  };
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

async function flush(work: () => void) {
  await act(async () => { work(); await Promise.resolve(); });
}

function expectAborted(signal: AbortSignal | undefined) {
  expect(signal).toBeDefined();
  expect(signal?.aborted).toBe(true);
}

function renderList(scope: Scope = scopeA) {
  return renderHook(({ currentScope }) => useApprovalWorkbench(currentScope), {
    initialProps: { currentScope: scope },
  });
}

function renderDetail(scope: Scope = scopeA, id: number | null | undefined = 1, onResolved?: Parameters<typeof useApprovalDetail>[2]) {
  return renderHook(({ currentScope, currentId }) => useApprovalDetail(currentScope, currentId, onResolved), {
    initialProps: { currentScope: scope, currentId: id },
  });
}

beforeEach(() => {
  jest.resetAllMocks();
  controller.principal.mockResolvedValue(principal);
  controller.search.mockResolvedValue(page());
  controller.detail.mockImplementation(async (id) => detail(id));
  controller.resolve.mockResolvedValue(resolved);
});

describe('approval identity and read isolation', () => {
  it('does not request or submit while scope.ready is false, including retained callbacks', async () => {
    const scope: Scope = { ...scopeA, ready: false, loading: true };
    const { result, rerender } = renderHook(({ currentScope }) => ({
      list: useApprovalWorkbench(currentScope), approval: useApprovalDetail(currentScope, 1),
    }), { initialProps: { currentScope: scope } });
    await act(async () => {
      expect(await result.current.list.refresh()).toBe(false);
      expect(await result.current.approval.reload()).toBe(false);
      expect(['blocked', 'stale']).toContain((await result.current.approval.submit(payload)).status);
    });
    expect(controller.principal).not.toHaveBeenCalled();
    expect(controller.search).not.toHaveBeenCalled();
    expect(controller.detail).not.toHaveBeenCalled();
    expect(controller.resolve).not.toHaveBeenCalled();

    rerender({ currentScope: scopeA });
    await waitFor(() => expect(result.current.approval.canAct).toBe(true));
    const old = result.current;
    rerender({ currentScope: scope });
    const counts = [controller.principal.mock.calls.length, controller.search.mock.calls.length, controller.detail.mock.calls.length];
    await act(async () => {
      expect(await old.list.refresh()).toBe(false);
      expect(await old.approval.reload()).toBe(false);
      expect(['blocked', 'stale']).toContain((await old.approval.submit(payload)).status);
    });
    expect(result.current.list.page).toBeNull();
    expect(result.current.approval.detail).toBeNull();
    expect(result.current.approval.canAct).toBe(false);
    expect([controller.principal.mock.calls.length, controller.search.mock.calls.length, controller.detail.mock.calls.length]).toEqual(counts);
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('requires a matching host identity observation before search, detail, or action', async () => {
    const identity = deferred<ApprovalPrincipal>();
    controller.principal.mockReturnValue(identity.promise);
    const { result } = renderHook(() => ({
      list: useApprovalWorkbench(scopeA), approval: useApprovalDetail(scopeA, 1),
    }));
    expect(result.current.list.isPrincipalLoading).toBe(true);
    expect(result.current.list.principal).toBeNull();
    expect(result.current.approval.canAct).toBe(false);
    await act(async () => {
      expect(['blocked', 'stale']).toContain((await result.current.approval.submit(payload)).status);
    });
    expect(controller.search).not.toHaveBeenCalled();
    expect(controller.detail).not.toHaveBeenCalled();
    expect(controller.resolve).not.toHaveBeenCalled();
    await flush(() => identity.resolve(principal));
    await waitFor(() => expect(result.current.approval.detail?.id).toBe(1));
    await waitFor(() => expect(result.current.list.items).toHaveLength(1));
    expect(controller.principal).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(controller.search).toHaveBeenCalledWith(expect.objectContaining({
      role: 'approver', personalStatus: 'pending', limit: 20,
    }), expect.any(AbortSignal));
    expect(controller.detail).toHaveBeenCalledWith(1, expect.any(AbortSignal));
  });

  it('exposes principal failure without a fallback and retries only through the controller', async () => {
    const error = new Error('Session is unavailable');
    controller.principal.mockRejectedValueOnce(error);
    const { result } = renderList();
    await waitFor(() => expect(result.current.principalError).toBe(error));
    expect(result.current.principal).toBeNull();
    expect(result.current.page).toBeNull();
    expect(controller.search).not.toHaveBeenCalled();
    act(() => { result.current.retryPrincipal(); });
    await waitFor(() => expect(result.current.principal).toEqual(principal));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expect(result.current.principalError).toBeFalsy();
  });

  it('normalizes human prefixes before employee padding and uses session principal when userId is absent', async () => {
    const { result, rerender } = renderList({ ...scopeA, userId: ' user_id:human_123 ' });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.principal).toEqual(principal);
    const sessionPrincipal: ApprovalPrincipal = { userId: 'session-user', isAdmin: false };
    controller.principal.mockResolvedValue(sessionPrincipal);
    controller.search.mockResolvedValue(page([item(2)]));
    rerender({ currentScope: { key: 'session-only', workflowId: 'workflow-1', ready: true } });
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(2));
    expect(result.current.principal).toEqual(sessionPrincipal);
    for (const [params] of controller.search.mock.calls) {
      expect(params).not.toHaveProperty('empId');
      expect(params).not.toHaveProperty('userId');
      expect(params).not.toHaveProperty('user_id');
    }
  });

  it('rejects a mismatching admin principal with the exact identity error and no business I/O', async () => {
    controller.principal.mockResolvedValue({ userId: '000999', isAdmin: true });
    const { result } = renderHook(() => ({
      list: useApprovalWorkbench(scopeA), approval: useApprovalDetail(scopeA, 1),
    }));
    await waitFor(() => expect(result.current.list.principalError).toEqual(new Error('登录身份不一致，请重新登录')));
    await waitFor(() => expect(result.current.approval.error).toEqual(new Error('登录身份不一致，请重新登录')));
    await act(async () => {
      expect(await result.current.list.refresh()).toBe(false);
      expect(await result.current.approval.reload()).toBe(false);
      expect(['blocked', 'stale']).toContain((await result.current.approval.submit(payload)).status);
    });
    expect(controller.search).not.toHaveBeenCalled();
    expect(controller.detail).not.toHaveBeenCalled();
    expect(controller.resolve).not.toHaveBeenCalled();
    expect(result.current.approval.canAct).toBe(false);
  });

  it('allows actions only for literal server canAct=true, never admin or approver membership', async () => {
    controller.principal.mockResolvedValue({ ...principal, isAdmin: true });
    // Missing/truthy flags are deliberately injected at this trust boundary.
    const flags: unknown[] = [false, undefined, 'true', 1];
    controller.detail.mockImplementation(async (id) => detail(id, { canAct: flags[id - 1] as boolean }));
    const { result, rerender } = renderDetail();
    for (let id = 1; id <= flags.length; id += 1) {
      if (id > 1) rerender({ currentScope: scopeA, currentId: id });
      await waitFor(() => expect(result.current.detail?.id).toBe(id));
      expect(result.current.canAct).toBe(false);
      await act(async () => { expect((await result.current.submit(payload)).status).toBe('blocked'); });
    }
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it.each([401, 403, 503])('keeps approval failures closed after successful auth/me (HTTP %s)', async (status) => {
    // Display auth can succeed while the approval session/origin policy rejects the same browser.
    controller.principal.mockResolvedValue({ ...principal, isAdmin: true });
    const failure = Object.assign(new Error('Approval session/origin unavailable'), { status });
    controller.search.mockRejectedValue(failure);
    controller.detail.mockRejectedValue(failure);
    const { result } = renderHook(() => ({
      list: useApprovalWorkbench(scopeA), approval: useApprovalDetail(scopeA, 1),
    }));
    await waitFor(() => expect(result.current.list.error).toBe(failure));
    await waitFor(() => expect(result.current.approval.error).toBe(failure));
    expect(result.current.list.principal).toEqual({ ...principal, isAdmin: true });
    expect(result.current.list.page).toBeNull();
    expect(result.current.approval.detail).toBeNull();
    expect(result.current.approval.canAct).toBe(false);
    await act(async () => { expect((await result.current.approval.submit(payload)).status).toBe('blocked'); });
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('hides identity-owned data in the first changed render and aborts outstanding reads', async () => {
    const listRead = deferred<ApprovalPage>();
    const detailRead = deferred<ApprovalDetail>();
    const nextPrincipal = deferred<ApprovalPrincipal>();
    const frames: Array<{ key: string; page: ApprovalPage | null; detail: ApprovalDetail | null; principal: ApprovalPrincipal | null; canAct: boolean }> = [];
    const { result, rerender, unmount } = renderHook(({ scope }) => {
      const list = useApprovalWorkbench(scope);
      const approval = useApprovalDetail(scope, 1);
      frames.push({ key: scope.key, page: list.page, detail: approval.detail, principal: list.principal, canAct: approval.canAct });
      return { list, approval };
    }, { initialProps: { scope: scopeA } });
    await waitFor(() => expect(result.current.approval.canAct).toBe(true));
    await waitFor(() => expect(result.current.list.items).toHaveLength(1));
    controller.search.mockReturnValueOnce(listRead.promise);
    controller.detail.mockReturnValueOnce(detailRead.promise);
    let listRefresh!: Promise<boolean>;
    let detailReload!: Promise<boolean>;
    act(() => { listRefresh = result.current.list.refresh(); detailReload = result.current.approval.reload(); });
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(2));
    const listSignal = controller.search.mock.calls[1][1];
    const detailSignal = controller.detail.mock.calls[1][1];
    controller.principal.mockReturnValue(nextPrincipal.promise);
    rerender({ scope: scopeB });
    expect(frames.find((frame) => frame.key === scopeB.key)).toEqual({
      key: scopeB.key, page: null, detail: null, principal: null, canAct: false,
    });
    expectAborted(listSignal);
    expectAborted(detailSignal);
    await flush(() => { listRead.resolve(page([item(99)])); detailRead.resolve(detail(99)); });
    await act(async () => { expect(await listRefresh).toBe(false); expect(await detailReload).toBe(false); });
    expect(result.current.list.items).toEqual([]);
    expect(result.current.approval.detail).toBeNull();
    const principalSignals = controller.principal.mock.calls.map(([signal]) => signal);
    unmount();
    principalSignals.forEach(expectAborted);
    await flush(() => nextPrincipal.resolve({ userId: '000456', isAdmin: false }));
  });

  it('ignores late list responses across scope A-B-A even when the old key matches again', async () => {
    const a1 = deferred<ApprovalPage>();
    const b = deferred<ApprovalPage>();
    const a2 = deferred<ApprovalPage>();
    controller.principal.mockImplementation(async () => ({ ...principal, userId: controller.principal.mock.calls.length === 2 ? '000456' : '000123' }));
    controller.search.mockReturnValueOnce(a1.promise).mockReturnValueOnce(b.promise).mockReturnValueOnce(a2.promise);
    const { result, rerender, unmount } = renderList();
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(1));
    rerender({ currentScope: scopeB });
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(2));
    rerender({ currentScope: scopeA });
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(3));
    expectAborted(controller.search.mock.calls[0][1]);
    expectAborted(controller.search.mock.calls[1][1]);
    await flush(() => a2.resolve(page([item(3)])));
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(3));
    await flush(() => { a1.resolve(page([item(1)])); b.reject(new Error('Old B request')); });
    expect(result.current.items[0]?.cardId).toBe(3);
    expect(result.current.error).toBeFalsy();
    unmount();
    expectAborted(controller.search.mock.calls[2][1]);
  });

  it('isolates detail ID A-B-A reads and does not read null or undefined IDs', async () => {
    const a1 = deferred<ApprovalDetail>();
    const b = deferred<ApprovalDetail>();
    const a2 = deferred<ApprovalDetail>();
    const frames: Array<{ id: number | null | undefined; detail: ApprovalDetail | null; canAct: boolean }> = [];
    controller.detail.mockReturnValueOnce(a1.promise).mockReturnValueOnce(b.promise).mockReturnValueOnce(a2.promise);
    const initialProps: { id: number | null | undefined } = { id: 1 };
    const { result, rerender, unmount } = renderHook(({ id }: typeof initialProps) => {
      const approval = useApprovalDetail(scopeA, id);
      frames.push({ id, detail: approval.detail, canAct: approval.canAct });
      return approval;
    }, { initialProps });
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(1));
    rerender({ id: 2 });
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(2));
    rerender({ id: 1 });
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(3));
    await flush(() => a2.resolve(detail(1, { message: 'Newest A' })));
    await waitFor(() => expect(result.current.detail?.message).toBe('Newest A'));
    await flush(() => { a1.resolve(detail(1, { message: 'Obsolete A' })); b.reject(new Error('Obsolete B')); });
    expect(result.current.detail?.message).toBe('Newest A');
    expect(result.current.error).toBeFalsy();
    expectAborted(controller.detail.mock.calls[0][1]);
    expectAborted(controller.detail.mock.calls[1][1]);
    rerender({ id: null });
    expect(frames.find((frame) => frame.id === null)).toEqual({ id: null, detail: null, canAct: false });
    rerender({ id: undefined });
    await act(async () => { expect(await result.current.reload()).toBe(false); });
    expect(result.current.detail).toBeNull();
    expect(controller.detail).toHaveBeenCalledTimes(3);
    unmount();
    expectAborted(controller.detail.mock.calls[2][1]);
  });

  it('does not let an obsolete principal response unlock A again after A-B-A', async () => {
    const old = deferred<ApprovalPrincipal>();
    const middle = deferred<ApprovalPrincipal>();
    const current = deferred<ApprovalPrincipal>();
    controller.principal.mockReturnValueOnce(old.promise).mockReturnValueOnce(middle.promise).mockReturnValueOnce(current.promise);
    const { result, rerender } = renderList();
    rerender({ currentScope: scopeB });
    rerender({ currentScope: scopeA });
    expect(controller.principal).toHaveBeenCalledTimes(3);
    expectAborted(controller.principal.mock.calls[0][0]);
    expectAborted(controller.principal.mock.calls[1][0]);
    await flush(() => { old.resolve(principal); middle.resolve({ userId: '000456', isAdmin: true }); });
    expect(controller.search).not.toHaveBeenCalled();
    expect(result.current.principal).toBeNull();
    await flush(() => current.resolve(principal));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(controller.search).toHaveBeenCalledTimes(1);
    expect(result.current.principal).toEqual(principal);
  });

  it('keeps retained read and write callbacks stale after an identity round trip', async () => {
    const { result, rerender } = renderHook(({ scope }) => ({
      list: useApprovalWorkbench(scope), approval: useApprovalDetail(scope, 1),
    }), { initialProps: { scope: scopeA } });
    await waitFor(() => expect(result.current.approval.canAct).toBe(true));
    await waitFor(() => expect(result.current.list.items).toHaveLength(1));
    const old = result.current;
    controller.principal.mockResolvedValue({ userId: '000456', isAdmin: false });
    rerender({ scope: scopeB });
    await waitFor(() => expect(result.current.list.principal?.userId).toBe('000456'));
    controller.principal.mockResolvedValue(principal);
    rerender({ scope: scopeA });
    await waitFor(() => expect(result.current.list.principal?.userId).toBe('000123'));
    await waitFor(() => expect(result.current.approval.canAct).toBe(true));
    const counts = [controller.principal.mock.calls.length, controller.search.mock.calls.length, controller.detail.mock.calls.length];
    await act(async () => {
      expect(await old.list.refresh()).toBe(false);
      expect(await old.approval.reload()).toBe(false);
      expect((await old.approval.submit(payload)).status).toBe('stale');
    });
    expect([controller.principal.mock.calls.length, controller.search.mock.calls.length, controller.detail.mock.calls.length]).toEqual(counts);
    expect(controller.resolve).not.toHaveBeenCalled();
  });
});

describe('approval query and cursor isolation', () => {
  it('masks the old page during the query render and ignores late filter responses', async () => {
    const old = deferred<ApprovalPage>();
    const latest = deferred<ApprovalPage>();
    const frames: Array<{ keyword: string | undefined; page: ApprovalPage | null; items: ApprovalItem[] }> = [];
    const { result } = renderHook(() => {
      const list = useApprovalWorkbench(scopeA);
      frames.push({ keyword: list.filters.inputKeyword, page: list.page, items: list.items });
      return list;
    });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    controller.search.mockReturnValueOnce(old.promise).mockReturnValueOnce(latest.promise);
    act(() => result.current.setFilters({ inputKeyword: ' first .* ' }));
    expect(frames.find((frame) => frame.keyword === ' first .* ')).toEqual({ keyword: ' first .* ', page: null, items: [] });
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(2));
    act(() => result.current.setFilters({ inputKeyword: ' second [] ' }));
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(3));
    expectAborted(controller.search.mock.calls[1][1]);
    await flush(() => latest.resolve(page([item(3)])));
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(3));
    await flush(() => old.resolve(page([item(2)])));
    expect(result.current.items[0]?.cardId).toBe(3);
    expect(controller.search.mock.calls[2][0].inputKeyword).toBe(' second [] ');
  });

  it('resets and masks role, tab, and page-size changes while retaining applied filters', async () => {
    const frames: Array<{ role: string; tab: string; size: number; page: ApprovalPage | null; index: number }> = [];
    const { result } = renderHook(() => {
      const list = useApprovalWorkbench(scopeA);
      frames.push({ role: list.role, tab: list.tab, size: list.pageSize, page: list.page, index: list.pageIndex });
      return list;
    });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    act(() => result.current.setFilters({ inputKeyword: ' literal ' }));
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    const reads = [deferred<ApprovalPage>(), deferred<ApprovalPage>(), deferred<ApprovalPage>()];
    reads.forEach((read) => controller.search.mockReturnValueOnce(read.promise));
    const changes = [
      () => result.current.setRole('notifier'),
      () => result.current.setTab('handled'),
      () => result.current.setPageSize(50),
    ];
    for (let index = 0; index < changes.length; index += 1) {
      const start = frames.length;
      act(changes[index]);
      expect(frames[start].page).toBeNull();
      expect(frames[start].index).toBe(1);
      await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(index + 3));
      expect(controller.search.mock.calls[index + 2][0]).toEqual(expect.objectContaining({ workflowId: scopeA.workflowId, inputKeyword: ' literal ' }));
    }
    expect(controller.search.mock.calls[4][0]).toEqual(expect.objectContaining({ role: 'notifier', personalStatus: 'handled', limit: 50 }));
    await flush(() => reads[2].resolve({ ...page([item(50)]), role: 'notifier' }));
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(50));
    await flush(() => { reads[0].resolve(page([item(10)])); reads[1].reject(new Error('Old query')); });
    expect(result.current.items[0]?.cardId).toBe(50);
    expect(result.current.error).toBeFalsy();
    expectAborted(controller.search.mock.calls[2][1]);
    expectAborted(controller.search.mock.calls[3][1]);
  });

  it('uses server hasMore/nextCursor rather than item count and tracks 1-based previous pages', async () => {
    controller.search.mockResolvedValueOnce(page([], 'opaque-next'))
      .mockResolvedValueOnce(page(Array.from({ length: 20 }, (_, index) => item(index + 20))))
      .mockResolvedValueOnce(page([], 'opaque-next'));
    const { result } = renderList();
    await waitFor(() => expect(result.current.page).not.toBeNull());
    expect(result.current.items).toEqual([]);
    expect(result.current.pageIndex).toBe(1);
    expect(result.current.hasNextPage).toBe(true);
    expect(result.current.hasPreviousPage).toBe(false);
    act(() => result.current.nextPage());
    await waitFor(() => expect(result.current.items).toHaveLength(20));
    expect(controller.search.mock.calls[1][0].cursor).toBe('opaque-next');
    expect(result.current.pageIndex).toBe(2);
    expect(result.current.hasNextPage).toBe(false);
    expect(result.current.hasPreviousPage).toBe(true);
    act(() => result.current.nextPage());
    expect(controller.search).toHaveBeenCalledTimes(2);
    act(() => result.current.previousPage());
    await waitFor(() => expect(result.current.items).toEqual([]));
    expect(result.current.pageIndex).toBe(1);
    expect(controller.search.mock.calls[2][0].cursor).toBeUndefined();
    expect(result.current.hasPreviousPage).toBe(false);
  });

  it('refresh clears the entire cursor chain, resets to first, and invalidates in-flight pages', async () => {
    const oldThird = deferred<ApprovalPage>();
    const freshFirst = deferred<ApprovalPage>();
    controller.search.mockResolvedValueOnce(page([item(1)], 'old-second'))
      .mockResolvedValueOnce(page([item(2)], 'old-third')).mockReturnValueOnce(oldThird.promise)
      .mockReturnValueOnce(freshFirst.promise).mockResolvedValueOnce(page([item(5)]));
    const { result } = renderList();
    await waitFor(() => expect(result.current.hasNextPage).toBe(true));
    act(() => result.current.nextPage());
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(2));
    act(() => result.current.nextPage());
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(3));
    let refresh!: Promise<boolean>;
    act(() => { refresh = result.current.refresh(); });
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(4));
    expect(result.current.pageIndex).toBe(1);
    expect(result.current.hasPreviousPage).toBe(false);
    expect(controller.search.mock.calls[3][0].cursor).toBeUndefined();
    expectAborted(controller.search.mock.calls[2][1]);
    await flush(() => freshFirst.resolve(page([item(4)], 'new-second')));
    await act(async () => { expect(await refresh).toBe(true); });
    await flush(() => oldThird.resolve(page([item(99)], 'obsolete-fourth')));
    expect(result.current.items[0]?.cardId).toBe(4);
    act(() => result.current.nextPage());
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(5));
    expect(controller.search.mock.calls[4][0].cursor).toBe('new-second');
    expect(result.current.pageIndex).toBe(2);
  });
});

describe('approval writes', () => {
  it('singleflights duplicate submissions, preserves the payload/draft, and refreshes detail and list once', async () => {
    const write = deferred<ApprovalResolveResult>();
    const refreshed = deferred<ApprovalDetail>();
    const listRefresh = deferred<boolean>();
    const onResolved = jest.fn(() => listRefresh.promise);
    controller.resolve.mockReturnValue(write.promise);
    controller.detail.mockResolvedValueOnce(detail()).mockReturnValueOnce(refreshed.promise);
    const draft = JSON.parse(JSON.stringify(payload)) as ApprovalResolvePayload;
    const original = JSON.stringify(draft);
    const { result } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    let first!: ReturnType<typeof result.current.submit>;
    let duplicate!: ReturnType<typeof result.current.submit>;
    act(() => { first = result.current.submit(draft); duplicate = result.current.submit(draft); });
    await waitFor(() => expect(controller.resolve).toHaveBeenCalledTimes(1));
    expect(controller.resolve).toHaveBeenCalledWith(1, draft, expect.any(AbortSignal));
    expect(result.current.isSubmitting).toBe(true);
    await flush(() => write.resolve(resolved));
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(2));
    await flush(() => refreshed.resolve(detail(1, { status: 'approved', taskStatus: 'approved', canAct: false })));
    await waitFor(() => expect(onResolved).toHaveBeenCalledTimes(1));
    await flush(() => listRefresh.resolve(true));
    await act(async () => {
      expect((await first).status).toBe('submitted');
      expect(['submitted', 'blocked']).toContain((await duplicate).status);
    });
    expect(result.current.isSubmitting).toBe(false);
    expect(result.current.canAct).toBe(false);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(controller.detail).toHaveBeenCalledTimes(2);
    expect(onResolved).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(draft)).toBe(original);
  });

  it('successful resolve refreshes the first list page and invalidates every old cursor/read', async () => {
    const third = deferred<ApprovalPage>();
    controller.search.mockResolvedValueOnce(page([item(1)], 'old-second'))
      .mockResolvedValueOnce(page([item(2)], 'old-third')).mockReturnValueOnce(third.promise)
      .mockResolvedValueOnce(page([item(4)], 'fresh-second')).mockResolvedValueOnce(page([item(5)]));
    const { result } = renderHook(() => {
      const list = useApprovalWorkbench(scopeA);
      return { list, approval: useApprovalDetail(scopeA, 1, list.refresh) };
    });
    await waitFor(() => expect(result.current.list.hasNextPage).toBe(true));
    await waitFor(() => expect(result.current.approval.canAct).toBe(true));
    act(() => result.current.list.nextPage());
    await waitFor(() => expect(result.current.list.items[0]?.cardId).toBe(2));
    act(() => result.current.list.nextPage());
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(3));
    await act(async () => { expect((await result.current.approval.submit(payload)).status).toBe('submitted'); });
    expect(controller.search).toHaveBeenCalledTimes(4);
    expect(controller.search.mock.calls[3][0].cursor).toBeUndefined();
    expect(result.current.list.items[0]?.cardId).toBe(4);
    expect(result.current.list.pageIndex).toBe(1);
    expect(result.current.list.hasPreviousPage).toBe(false);
    expectAborted(controller.search.mock.calls[2][1]);
    await flush(() => third.resolve(page([item(99)], 'obsolete-fourth')));
    expect(result.current.list.items[0]?.cardId).toBe(4);
    act(() => result.current.list.nextPage());
    await waitFor(() => expect(result.current.list.items[0]?.cardId).toBe(5));
    expect(controller.search.mock.calls[4][0].cursor).toBe('fresh-second');
  });

  it('treats partial all-policy approval as submitted rather than rejected', async () => {
    controller.resolve.mockResolvedValue({ ...resolved, status: 'pending' });
    controller.detail.mockResolvedValueOnce(detail()).mockResolvedValueOnce(detail(1, {
      status: 'pending', taskStatus: 'pending', approvedBy: ['000123'], canAct: false,
    }));
    const onResolved = jest.fn();
    const { result } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    await act(async () => { expect((await result.current.submit(payload)).status).toBe('submitted'); });
    expect(result.current.detail?.status).toBe('pending');
    expect(result.current.submitMessage).toContain('已提交');
    expect(result.current.submitMessage).not.toMatch(/拒绝|失败/);
    expect(result.current.canAct).toBe(false);
    expect(result.current.submitError).toBeFalsy();
    expect(onResolved).toHaveBeenCalledTimes(1);
  });

  it('does not recast a successful write as failed when its detail reload fails', async () => {
    const reloadError = new Error('Detail refresh failed');
    controller.detail.mockResolvedValueOnce(detail()).mockRejectedValueOnce(reloadError);
    const onResolved = jest.fn(async () => true);
    const { result } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    await act(async () => {
      const outcome = await result.current.submit(payload);
      expect(outcome.status).toBe('submitted-refresh-failed');
      expect(outcome).toHaveProperty('error', expect.any(Error));
    });
    expect(result.current.submitMessage).toBe('已提交，刷新失败');
    expect(result.current.error).toBe(reloadError);
    expect(result.current.canAct).toBe(false);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(onResolved).toHaveBeenCalledTimes(1);
    await act(async () => { expect((await result.current.submit(payload)).status).toBe('blocked'); });
    expect(controller.resolve).toHaveBeenCalledTimes(1);
  });

  it('reports failed/throwing onResolved refresh as submitted-refresh-failed without retrying the write', async () => {
    for (const mode of ['false', 'throw'] as const) {
      const error = new Error('List refresh failed');
      const onResolved = jest.fn(async () => { if (mode === 'throw') throw error; return false; });
      controller.detail.mockResolvedValueOnce(detail()).mockResolvedValueOnce(detail(1, { canAct: false }));
      const { result, unmount } = renderDetail(scopeA, 1, onResolved);
      await waitFor(() => expect(result.current.canAct).toBe(true));
      const before = controller.resolve.mock.calls.length;
      await act(async () => {
        const outcome = await result.current.submit(payload);
        const fallback = expect.any(Error);
        expect(outcome).toEqual({
          status: 'submitted-refresh-failed', error: mode === 'throw' ? error : fallback,
        });
      });
      expect(result.current.submitMessage).toBe('已提交，刷新失败');
      expect(controller.resolve).toHaveBeenCalledTimes(before + 1);
      expect(onResolved).toHaveBeenCalledTimes(1);
      unmount();
    }
  });

  it.each([
    ['unknown/no status', new Error('Connection lost after sending')],
    ['5xx', Object.assign(new Error('Server failure'), { status: 503 })],
    ['409', Object.assign(new Error('Approval changed'), { status: 409 })],
  ])('reloads after %s write failure, never retries automatically, and blocks until a successful fresh read', async (_label, writeError) => {
    const failedReload = deferred<ApprovalDetail>();
    controller.resolve.mockRejectedValueOnce(writeError);
    controller.detail.mockResolvedValueOnce(detail()).mockReturnValueOnce(failedReload.promise);
    const onResolved = jest.fn();
    const draft = JSON.parse(JSON.stringify(payload)) as ApprovalResolvePayload;
    const original = JSON.stringify(draft);
    const { result } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    let submitted!: ReturnType<typeof result.current.submit>;
    act(() => { submitted = result.current.submit(draft); });
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(2));
    expect(result.current.canAct).toBe(false);
    expect(result.current.requiresReload).toBe(true);
    await flush(() => failedReload.reject(new Error('Fresh detail is unavailable')));
    await act(async () => { expect((await submitted).status).toBe('failed'); });
    expect(result.current.requiresReload).toBe(true);
    expect(result.current.canAct).toBe(false);
    await act(async () => { expect((await result.current.submit(draft)).status).toBe('blocked'); });
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(onResolved).not.toHaveBeenCalled();
    expect(JSON.stringify(draft)).toBe(original);
    await act(async () => { expect(await result.current.reload()).toBe(true); });
    expect(result.current.requiresReload).toBe(false);
    expect(result.current.canAct).toBe(true);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    await act(async () => { expect((await result.current.submit(draft)).status).toBe('submitted'); });
    expect(controller.resolve).toHaveBeenCalledTimes(2);
    expect(controller.resolve.mock.calls[1][1]).toEqual(draft);
  });

  it('keeps 422 validation failure and external drafts unchanged without reloading or automatic retry', async () => {
    const validationError = Object.assign(new Error('Invalid section selection'), { status: 422 });
    controller.resolve.mockRejectedValueOnce(validationError);
    const onResolved = jest.fn();
    const draft = JSON.parse(JSON.stringify(payload)) as ApprovalResolvePayload;
    const original = JSON.stringify(draft);
    const { result } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    await act(async () => {
      expect(await result.current.submit(draft)).toEqual({ status: 'failed', error: validationError });
    });
    expect(result.current.submitError).toBe(validationError);
    expect(result.current.requiresReload).toBe(false);
    expect(result.current.canAct).toBe(true);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(onResolved).not.toHaveBeenCalled();
    expect(JSON.stringify(draft)).toBe(original);
    await act(async () => { expect((await result.current.submit(draft)).status).toBe('submitted'); });
    expect(controller.resolve).toHaveBeenCalledTimes(2);
  });

  it('ignores an in-flight write completion after changing detail ID and keeps old callbacks stale', async () => {
    const write = deferred<ApprovalResolveResult>();
    controller.resolve.mockReturnValueOnce(write.promise);
    const onResolved = jest.fn();
    const { result, rerender } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    const old = result.current;
    let submitted!: ReturnType<typeof result.current.submit>;
    act(() => { submitted = old.submit(payload); });
    rerender({ currentScope: scopeA, currentId: 2 });
    await waitFor(() => expect(result.current.detail?.id).toBe(2));
    await flush(() => write.resolve(resolved));
    await act(async () => { expect((await submitted).status).toBe('stale'); });
    expect(result.current.detail?.id).toBe(2);
    expect(result.current.submitMessage).toBeNull();
    expect(result.current.submitError).toBeFalsy();
    expect(result.current.isSubmitting).toBe(false);
    expect(onResolved).not.toHaveBeenCalled();
    expect(controller.detail).toHaveBeenCalledTimes(2);
    await act(async () => {
      expect(await old.reload()).toBe(false);
      expect((await old.submit(payload)).status).toBe('stale');
    });
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(controller.detail).toHaveBeenCalledTimes(2);
  });
});


describe('approval session transitions and committed-write evidence', () => {
  it.each(['success', 'unknown'] as const)('isolates a stale %s write after switching the authenticated scope', async (outcome) => {
    const write = deferred<ApprovalResolveResult>();
    controller.resolve.mockReturnValueOnce(write.promise);
    const onResolved = jest.fn();
    const { result, rerender } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    const old = result.current;
    let submission!: ReturnType<typeof old.submit>;
    act(() => { submission = old.submit(payload); });
    const writeSignal = controller.resolve.mock.calls[0][2];
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    controller.principal.mockResolvedValue({ userId: scopeB.userId!, isAdmin: true });
    controller.detail.mockResolvedValue(detail(1, { canAct: false, comment: 'B card-level comment' }));
    rerender({ currentScope: scopeB, currentId: 1 });
    expect(result.current.detail).toBeNull();
    expect(result.current.submitMessage).toBeNull();
    await waitFor(() => expect(result.current.detail?.comment).toBe('B card-level comment'));
    const reads = controller.detail.mock.calls.length;
    await flush(() => {
      if (outcome === 'success') write.resolve(resolved);
      else write.reject(new Error('Response lost after scope changed'));
    });
    await act(async () => { expect((await submission).status).toBe('stale'); });
    expect(writeSignal?.aborted).toBe(false);
    expect(controller.detail).toHaveBeenCalledTimes(reads);
    expect(onResolved).not.toHaveBeenCalled();
    expect(result.current.detail?.comment).toBe('B card-level comment');
    expect(result.current.submitMessage).toBeNull();
    expect(result.current.submitError).toBeNull();
    expect(result.current.isSubmitting).toBe(false);
    expect(result.current.requiresReload).toBe(false);
    await act(async () => { expect((await old.submit(payload)).status).toBe('stale'); });
    expect(controller.resolve).toHaveBeenCalledTimes(1);
  });

  it('treats malformed resolve responses as unknown outcomes and reconciles before resubmission', async () => {
    const invalidResponse = new ApprovalValidationError('resolve.status', 'unexpected response');
    const fresh = deferred<ApprovalDetail>();
    controller.resolve.mockRejectedValueOnce(invalidResponse);
    controller.detail.mockResolvedValueOnce(detail()).mockReturnValueOnce(fresh.promise);
    const { result } = renderDetail();
    await waitFor(() => expect(result.current.canAct).toBe(true));
    let submission!: ReturnType<typeof result.current.submit>;
    act(() => { submission = result.current.submit(payload); });
    await waitFor(() => expect(result.current.requiresReload).toBe(true));
    expect(result.current.canAct).toBe(false);
    expect(controller.detail).toHaveBeenCalledTimes(2);
    await flush(() => fresh.resolve(detail(1, { canAct: false })));
    await act(async () => { expect(await submission).toEqual({ status: 'failed', error: invalidResponse }); });
    expect(result.current.requiresReload).toBe(false);
    expect(result.current.canAct).toBe(false);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
  });

  it('rejects locally invalid input before dispatch without mutating the draft or reconciling', async () => {
    const { result } = renderDetail();
    await waitFor(() => expect(result.current.canAct).toBe(true));
    const invalid = { action: 'approve', comment: 123 } as unknown as ApprovalResolvePayload;
    await act(async () => { expect((await result.current.submit(invalid)).status).toBe('failed'); });
    expect(invalid.comment).toBe(123);
    expect(controller.resolve).not.toHaveBeenCalled();
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(result.current.requiresReload).toBe(false);
    expect(result.current.canAct).toBe(true);
  });

  it('invalidates cached pages and callbacks when principal is re-read without a scope userId', async () => {
    const sessionScope: Scope = { key: 'session-only', workflowId: 'workflow-1', ready: true };
    controller.search.mockResolvedValueOnce(page([item(1)], 'old-page-2')).mockResolvedValueOnce(page([item(2)]));
    const { result } = renderList(sessionScope);
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(1));
    act(() => result.current.nextPage());
    await waitFor(() => expect(result.current.pageIndex).toBe(2));
    const old = result.current;
    const recheck = deferred<ApprovalPrincipal>();
    controller.principal.mockReturnValueOnce(recheck.promise);
    let retry!: Promise<boolean>;
    act(() => { retry = result.current.retryPrincipal(); });
    expect(result.current.items).toEqual([]);
    expect(result.current.principal).toBeNull();
    controller.search.mockResolvedValueOnce(page([item(3)]));
    await flush(() => recheck.resolve({ userId: '000456', isAdmin: false }));
    await act(async () => { expect(await retry).toBe(true); });
    await waitFor(() => expect(result.current.items[0]?.cardId).toBe(3));
    expect(result.current.principal?.userId).toBe('000456');
    expect(result.current.pageIndex).toBe(1);
    expect(result.current.hasPreviousPage).toBe(false);
    expect(controller.search.mock.calls.at(-1)?.[0].cursor).toBeUndefined();
    await act(async () => { expect(await old.refresh()).toBe(false); });
    expect(controller.search).toHaveBeenCalledTimes(3);
  });

  it('survives StrictMode effect replay while keeping aborted principal reads obsolete', async () => {
    const { result, unmount } = renderHook(() => useApprovalWorkbench(scopeA), { wrapper: StrictMode });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expectAborted(controller.principal.mock.calls[0][0]);
    expect(controller.search).toHaveBeenCalledTimes(1);
    const signal = controller.search.mock.calls[0][1];
    unmount();
    expectAborted(signal);
  });

  it('never refreshes a list or applies a write outcome after unmount', async () => {
    const write = deferred<ApprovalResolveResult>();
    controller.resolve.mockReturnValueOnce(write.promise);
    const onResolved = jest.fn();
    const { result, unmount } = renderDetail(scopeA, 1, onResolved);
    await waitFor(() => expect(result.current.canAct).toBe(true));
    let submission!: ReturnType<typeof result.current.submit>;
    act(() => { submission = result.current.submit(payload); });
    const readSignal = controller.detail.mock.calls[0][1];
    unmount();
    expectAborted(readSignal);
    await flush(() => write.resolve(resolved));
    await act(async () => { expect((await submission).status).toBe('stale'); });
    expect(onResolved).not.toHaveBeenCalled();
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).toHaveBeenCalledTimes(1);
  });
});

it('returns stale when identity changes during unknown-write reconciliation and does not unlock the new viewer', async () => {
  const recheck = deferred<ApprovalDetail>();
  const writeError = new Error('Write outcome is unknown');
  controller.resolve.mockRejectedValueOnce(writeError);
  controller.detail.mockResolvedValueOnce(detail()).mockReturnValueOnce(recheck.promise);
  const onResolved = jest.fn();
  const { result, rerender } = renderDetail(scopeA, 1, onResolved);
  await waitFor(() => expect(result.current.canAct).toBe(true));
  let submission!: ReturnType<typeof result.current.submit>;
  act(() => { submission = result.current.submit(payload); });
  await waitFor(() => expect(result.current.requiresReload).toBe(true));
  const recheckSignal = controller.detail.mock.calls[1][1];
  controller.principal.mockResolvedValue({ userId: scopeB.userId!, isAdmin: true });
  controller.detail.mockResolvedValue(detail(1, { canAct: false, message: 'B-only snapshot' }));
  rerender({ currentScope: scopeB, currentId: 1 });
  expectAborted(recheckSignal);
  await waitFor(() => expect(result.current.detail?.message).toBe('B-only snapshot'));
  await flush(() => recheck.resolve(detail(1, { canAct: true, message: 'A obsolete reconciliation' })));
  await act(async () => { expect((await submission).status).toBe('stale'); });
  expect(result.current.detail?.message).toBe('B-only snapshot');
  expect(result.current.canAct).toBe(false);
  expect(result.current.submitError).toBeNull();
  expect(result.current.submitMessage).toBeNull();
  expect(result.current.requiresReload).toBe(false);
  expect(onResolved).not.toHaveBeenCalled();
  expect(controller.resolve).toHaveBeenCalledTimes(1);
});

describe('approval detail principal recovery', () => {
  it('retries a failed principal before restoring detail, fails closed during verification, and retires old callbacks', async () => {
    const failure = new Error('Principal temporarily unavailable');
    const verified = deferred<ApprovalPrincipal>();
    controller.principal.mockRejectedValueOnce(failure).mockReturnValueOnce(verified.promise);
    const { result } = renderDetail();
    await waitFor(() => expect(result.current.error).toBe(failure));
    const old = result.current;
    let retry!: Promise<boolean>;
    act(() => { retry = old.reload(); });
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expect(result.current.isLoading).toBe(true);
    expect(result.current.detail).toBeNull();
    expect(result.current.canAct).toBe(false);
    await act(async () => { expect(['blocked', 'stale']).toContain((await old.submit(payload)).status); });
    expect(controller.detail).not.toHaveBeenCalled();
    expect(controller.resolve).not.toHaveBeenCalled();
    await flush(() => verified.resolve(principal));
    await act(async () => { expect(await retry).toBe(true); });
    await waitFor(() => expect(result.current.detail?.id).toBe(1));
    expect(result.current.error).toBeNull();
    expect(result.current.canAct).toBe(true);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    await act(async () => {
      expect(await old.reload()).toBe(false);
      expect((await old.submit(payload)).status).toBe('stale');
    });
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('recovers a mismatching principal only after the session returns a matching identity', async () => {
    controller.principal.mockResolvedValueOnce({ userId: '000999', isAdmin: true });
    const { result } = renderDetail();
    await waitFor(() => expect(result.current.error).toEqual(new Error('登录身份不一致，请重新登录')));
    expect(controller.detail).not.toHaveBeenCalled();
    await act(async () => { expect(await result.current.reload()).toBe(true); });
    await waitFor(() => expect(result.current.detail?.id).toBe(1));
    expect(result.current.error).toBeNull();
    expect(result.current.canAct).toBe(true);
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it.each(['failed', 'mismatched'] as const)('keeps %s principal recovery denied when the retried identity still mismatches', async (initial) => {
    if (initial === 'failed') controller.principal.mockRejectedValueOnce(new Error('Principal unavailable'));
    else controller.principal.mockResolvedValueOnce({ userId: '000999', isAdmin: true });
    controller.principal.mockResolvedValueOnce({ userId: '000456', isAdmin: true });
    const { result } = renderDetail();
    await waitFor(() => expect(result.current.error).toBeInstanceOf(Error));
    const old = result.current;
    await act(async () => { expect(await old.reload()).toBe(false); });
    await waitFor(() => expect(result.current.error).toEqual(new Error('登录身份不一致，请重新登录')));
    expect(result.current.detail).toBeNull();
    expect(result.current.canAct).toBe(false);
    await act(async () => {
      expect(['blocked', 'stale']).toContain((await result.current.submit(payload)).status);
      expect((await old.submit(payload)).status).toBe('stale');
      expect(await old.reload()).toBe(false);
    });
    expect(controller.principal).toHaveBeenCalledTimes(2);
    expect(controller.detail).not.toHaveBeenCalled();
    expect(controller.resolve).not.toHaveBeenCalled();
    expect(controller.search).not.toHaveBeenCalled();
  });

  it('ignores a recovered principal and callbacks belonging to a retired identity', async () => {
    const recoveredA = deferred<ApprovalPrincipal>();
    controller.principal.mockRejectedValueOnce(new Error('Principal A unavailable')).mockReturnValueOnce(recoveredA.promise);
    const { result, rerender } = renderDetail();
    await waitFor(() => expect(result.current.error).toBeInstanceOf(Error));
    const old = result.current;
    let retry!: Promise<boolean>;
    act(() => { retry = old.reload(); });
    expect(controller.principal).toHaveBeenCalledTimes(2);
    const oldSignal = controller.principal.mock.calls[1][0];
    controller.principal.mockResolvedValue({ userId: scopeB.userId!, isAdmin: false });
    controller.detail.mockResolvedValue(detail(1, { message: 'Verified B', canAct: false }));
    rerender({ currentScope: scopeB, currentId: 1 });
    expectAborted(oldSignal);
    await waitFor(() => expect(result.current.detail?.message).toBe('Verified B'));
    await flush(() => recoveredA.resolve(principal));
    await act(async () => {
      expect(await retry).toBe(false);
      expect(await old.reload()).toBe(false);
      expect((await old.submit(payload)).status).toBe('stale');
    });
    expect(result.current.detail?.message).toBe('Verified B');
    expect(result.current.canAct).toBe(false);
    expect(controller.principal).toHaveBeenCalledTimes(3);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
  });
});
