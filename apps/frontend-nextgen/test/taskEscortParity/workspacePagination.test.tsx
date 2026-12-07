/** @jest-environment jsdom */
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import { useTaskEscortRead } from '@/hooks/taskEscortParity/useTaskEscortRead';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { backendRequest } from '@/services/backendApi/httpClient';
import { act, renderHook, waitFor } from '@testing-library/react';
import { createMemoryHistory } from 'history';
import type { ReactNode } from 'react';

jest.mock('@umijs/max', () => ({ history: jest.requireActual('history').createMemoryHistory() }));
jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
const scope = { key: 'user:97', userId: 'user', spaceId: '97', ready: true };
const item = (workflowId: string) => ({ workflowId, title: workflowId, packId: null, updatedAt: 0, ownerId: null });
const REVISION = 'a'.repeat(64);
const firstPage = {
  items: Array.from({ length: 100 }, (_, i) => item(`wf-${i}`)),
  total: 101,
  page: 1,
  pageSize: 100,
  revision: REVISION,
};
function wrapper({ children }: { children: ReactNode }) {
  return <TaskEscortNavigationProvider history={router}>{children}</TaskEscortNavigationProvider>;
}
const router = createMemoryHistory();
beforeEach(() => {
  request.mockReset();
  router.replace('/evolution-factory/task-escort?view=runs&workflowId=last-page');
});

it('waits for every page before validating a later-page deep link or enabling leaf reads', async () => {
  let resolveLast!: (value: unknown) => void;
  request.mockResolvedValueOnce(firstPage);
  request.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveLast = resolve;
      }),
  );
  const leafRead = jest.fn(async () => 'leaf');
  const { result } = renderHook(
    () => {
      const workspace = useTaskEscortWorkspaceContext(scope);
      return { ...workspace, leaf: useTaskEscortRead(workspace.context, 'leaf', leafRead) };
    },
    { wrapper },
  );
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  expect(result.current.workflows).toEqual([]);
  expect(result.current.context.ready).toBe(false);
  expect(result.current.context.error).toBeUndefined();
  expect(leafRead).not.toHaveBeenCalled();
  await act(async () =>
    resolveLast({ items: [item('last-page')], total: 101, page: 2, pageSize: 100, revision: REVISION }),
  );
  await waitFor(() => expect(result.current.context.ready).toBe(true));
  expect(result.current.context.workflowId).toBe('last-page');
  expect(result.current.workflows).toHaveLength(101);
  expect(result.current.context.workflow).toMatchObject({ runCount: null, lastStatus: null });
  await waitFor(() => expect(leafRead).toHaveBeenCalledTimes(1));
});

it('does not expose first-page rows or enable leaves if a subsequent page is forbidden', async () => {
  request.mockResolvedValueOnce(firstPage).mockRejectedValueOnce(new Error('403 forbidden'));
  const { result } = renderHook(() => useTaskEscortWorkspaceContext(scope), { wrapper });
  await waitFor(() => expect(result.current.context.error).toBe('403 forbidden'));
  expect(result.current.workflows).toEqual([]);
  expect(result.current.context.ready).toBe(false);
  expect(result.current.showIntroduction).toBe(false);
  expect(request).toHaveBeenCalledTimes(2);
});

it('aborts all pages of an old scope and ignores an uncancellable late page after switching space', async () => {
  let resolveOldLast!: (value: unknown) => void;
  request.mockResolvedValueOnce(firstPage);
  request.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOldLast = resolve;
      }),
  );
  const { result, rerender } = renderHook(({ current }) => useTaskEscortWorkspaceContext(current), {
    initialProps: { current: scope },
    wrapper,
  });
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  const oldSignal = request.mock.calls[0][1]!.signal!;
  expect(request.mock.calls[1][1]!.signal).toBe(oldSignal);
  request.mockResolvedValueOnce({
    items: [item('last-page')],
    total: 1,
    page: 1,
    pageSize: 100,
    revision: 'c'.repeat(64),
  });
  rerender({ current: { ...scope, key: 'user:98', spaceId: '98' } });
  expect(result.current.workflows).toEqual([]);
  expect(oldSignal.aborted).toBe(true);
  await waitFor(() => expect(result.current.context.ready).toBe(true));
  expect(result.current.workflows).toHaveLength(1);
  expect(request.mock.calls[2][1]!.params).toEqual({ spaceId: '98', page: 1, pageSize: 100 });
  expect(request.mock.calls[2][1]!.signal).not.toBe(oldSignal);
  await act(async () =>
    resolveOldLast({ items: [item('last-page')], total: 101, page: 2, pageSize: 100, revision: REVISION }),
  );
  expect(result.current.workflows).toHaveLength(1);
  expect(result.current.context.error).toBeUndefined();
});

it.each(['changed-revision', '409 COLLECTION_CHANGED'])(
  'discards all pages when wf001 is revoked and wf102 is added with unchanged total: %s',
  async (failure) => {
    router.replace('/evolution-factory/task-escort?view=runs&workflowId=wf001');
    const original = Array.from({ length: 101 }, (_, i) => item(`wf${String(i + 1).padStart(3, '0')}`));
    const live = [...original.slice(1), item('wf102')];
    expect(live).toHaveLength(original.length);
    expect(live.some(({ workflowId }) => workflowId === 'wf001')).toBe(false);
    let completeSecond!: () => void;
    request.mockResolvedValueOnce({ ...firstPage, items: original.slice(0, 100) });
    request.mockImplementationOnce(
      () =>
        new Promise((resolve, reject) => {
          completeSecond = () => {
            if (failure === 'changed-revision')
              resolve({ items: live.slice(100), total: 101, page: 2, pageSize: 100, revision: 'b'.repeat(64) });
            else reject(Object.assign(new Error('COLLECTION_CHANGED'), { status: 409, code: 'COLLECTION_CHANGED' }));
          };
        }),
    );
    const leafRead = jest.fn(async () => 'must not read revoked workflow');
    const { result } = renderHook(
      () => {
        const workspace = useTaskEscortWorkspaceContext(scope);
        return { ...workspace, leaf: useTaskEscortRead(workspace.context, 'leaf', leafRead) };
      },
      { wrapper },
    );
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    expect(result.current.workflows).toEqual([]);
    expect(leafRead).not.toHaveBeenCalled();
    await act(async () => completeSecond());
    await waitFor(() => expect(result.current.context.error).toBeTruthy());
    expect(result.current.workflows).toEqual([]);
    expect(result.current.context).toMatchObject({ ready: false, workflow: null, workflowId: '' });
    expect(result.current.showIntroduction).toBe(false);
    expect(result.current.leaf.data).toBeNull();
    expect(leafRead).not.toHaveBeenCalled();
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls[1][1]?.params).toEqual({ spaceId: '97', page: 2, pageSize: 100, revision: REVISION });
    expect(request.mock.calls.every(([url]) => url === '/api/workflows/space-accessible')).toBe(true);
    // An explicit refresh starts from page one with a new revision, never resuming the failed collection.
    request.mockResolvedValueOnce({ ...firstPage, items: live.slice(0, 100), revision: 'b'.repeat(64) });
    request.mockResolvedValueOnce({
      items: live.slice(100),
      total: 101,
      page: 2,
      pageSize: 100,
      revision: 'b'.repeat(64),
    });
    act(() => result.current.context.refreshWorkflows());
    expect(result.current.workflows).toEqual([]);
    await waitFor(() => expect(result.current.workflows).toHaveLength(101));
    expect(result.current.workflows.some(({ id }) => id === 'wf001')).toBe(false);
    expect(result.current.workflows.some(({ id }) => id === 'wf102')).toBe(true);
    expect(result.current.context.ready).toBe(false);
    expect(leafRead).not.toHaveBeenCalled();
    expect(request.mock.calls[2][1]?.params).toEqual({ spaceId: '97', page: 1, pageSize: 100 });
    expect(request.mock.calls[3][1]?.params).toEqual({
      spaceId: '97',
      page: 2,
      pageSize: 100,
      revision: 'b'.repeat(64),
    });
  },
);
