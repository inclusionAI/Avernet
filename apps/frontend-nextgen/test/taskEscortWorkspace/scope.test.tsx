/** @jest-environment jsdom */
import type { Space } from '@/domain/admin/models';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { initSpaceContext, refreshSpaceContext } from '@/hooks/useSpaceContext';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';
import { identityService } from '@/services/workspace/identityService';
import { applyIdentityLoadResult } from '@/services/workspace/identityStore';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@umijs/max', () => ({ history: jest.requireActual('history').createMemoryHistory() }));
jest.mock('@/services/taskEscortParity/workspaceService', () => ({ readTaskEscortWorkflows: jest.fn() }));
jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({ useBotWorkshopRequestIdentity: jest.fn() }));
jest.mock('@/hooks/useSpaceContext', () => ({
  useSpaceContext: (selector: any) => require('@/stores/spaceContextStore').useSpaceContextStore(selector),
  initSpaceContext: jest.fn(),
  refreshSpaceContext: jest.fn(),
}));
jest.mock('@/services/workspace/identityService', () => ({ identityService: { loadIdentities: jest.fn() } }));
jest.mock('@/services/workspace/identityStore', () => ({ applyIdentityLoadResult: jest.fn() }));
const identity = jest.mocked(useBotWorkshopRequestIdentity);
const read = jest.mocked(readTaskEscortWorkflows);
const workflow = { id: 'a', title: 'A', runCount: null, lastStatus: null, ownerId: null };
function useScopedWorkspace() {
  const scope = useTaskEscortWorkspaceScope();
  return { scope, workspace: useTaskEscortWorkspaceContext(scope) };
}
const space = (spaceId: number): Space => ({
  spaceId,
  spaceCode: `s-${spaceId}`,
  spaceName: 'Space',
  spaceType: 'TEAM',
  memberCount: 1,
  gmtModified: '',
});
function selectSpace(spaceId = 97) {
  const store = useSpaceContextStore.getState();
  store.setSpaces([space(spaceId)]);
  store.setCurrentSpaceId(spaceId);
  store.setInitialized(true);
}
beforeEach(() => {
  jest.resetAllMocks();
  useSpaceContextStore.getState().reset();
  selectSpace();
  identity.mockReturnValue({ ready: true, loading: false, userId: 'user-a' });
  jest.mocked(initSpaceContext).mockResolvedValue();
  jest.mocked(refreshSpaceContext).mockResolvedValue();
});

it('waits for space initialization and exposes the real current space as a string', async () => {
  useSpaceContextStore.getState().reset();
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  expect(result.current).toMatchObject({ ready: false, loading: true, spaceId: undefined });
  expect(initSpaceContext).toHaveBeenCalledTimes(1);
  act(() => selectSpace());
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current).toMatchObject({ spaceId: '97', key: 'user-a:97', error: undefined });
});

it('does not initialize spaces before human identity is ready', () => {
  useSpaceContextStore.getState().reset();
  identity.mockReturnValue({ ready: false, loading: true });
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  expect(result.current.ready).toBe(false);
  expect(initSpaceContext).not.toHaveBeenCalled();
});

it('does not treat an initialized empty, unknown or unsafe numeric space as a global scope', () => {
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  act(() => useSpaceContextStore.getState().setSpaces([]));
  expect(result.current).toMatchObject({ ready: false, loading: false, spaceId: undefined });
  expect(result.current.error).toBeTruthy();
  act(() => useSpaceContextStore.getState().setCurrentSpaceId(100));
  expect(result.current.ready).toBe(false);
  act(() => selectSpace(Number.MAX_SAFE_INTEGER + 1));
  expect(result.current).toMatchObject({ ready: false, spaceId: undefined });
});

it('blocks on space errors and retries the appropriate space action', async () => {
  useSpaceContextStore.getState().reset();
  useSpaceContextStore.getState().setError('space unavailable');
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  expect(result.current).toMatchObject({ ready: false, error: 'space unavailable' });
  expect(initSpaceContext).not.toHaveBeenCalled();
  await act(async () => result.current.retry());
  expect(initSpaceContext).toHaveBeenCalledTimes(1);
  expect(identityService.loadIdentities).not.toHaveBeenCalled();
  act(() => selectSpace());
  await act(async () => result.current.retry());
  expect(refreshSpaceContext).toHaveBeenCalledTimes(1);
});

it('reports rejected space initialization instead of becoming request-ready', async () => {
  useSpaceContextStore.getState().reset();
  jest.mocked(initSpaceContext).mockRejectedValue(new Error('directory unavailable'));
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  await waitFor(() => expect(result.current.error).toBe('directory unavailable'));
  expect(result.current.ready).toBe(false);
  expect(result.current.loading).toBe(false);
});

it('updates isolation immediately for account and space changes and hides on identity loss', () => {
  const { result, rerender } = renderHook(() => useTaskEscortWorkspaceScope());
  expect(result.current.key).toBe('user-a:97');
  act(() => selectSpace(98));
  expect(result.current).toMatchObject({ key: 'user-a:98', spaceId: '98' });
  identity.mockReturnValue({ ready: true, loading: false, userId: 'user-b' });
  rerender();
  expect(result.current.key).toBe('user-b:98');
  identity.mockReturnValue({ ready: false, loading: true });
  rerender();
  expect(result.current.ready).toBe(false);
});

it('身份读取失败可以重试，并通过现有统一写回器恢复身份', async () => {
  identity.mockReturnValue({ ready: false, loading: false, error: '身份加载失败' });
  const loaded = { identities: [], defaultActiveId: 'user-a' };
  jest.mocked(identityService.loadIdentities).mockResolvedValue({ ok: true, data: loaded });
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  await act(async () => result.current.retry());
  expect(identityService.loadIdentities).toHaveBeenCalledTimes(1);
  expect(applyIdentityLoadResult).toHaveBeenCalledWith(loaded);
});

it('重试再次失败保留明确错误且结束 loading', async () => {
  identity.mockReturnValue({ ready: false, loading: false, error: '身份加载失败' });
  jest.mocked(identityService.loadIdentities).mockResolvedValue({
    ok: false,
    error: { code: 'unavailable', canRetry: true, friendlyMessage: '身份服务暂不可用' },
  });
  const { result } = renderHook(() => useTaskEscortWorkspaceScope());
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.error).toBe('身份服务暂不可用'));
  expect(result.current.loading).toBe(false);
});

it('keeps an initialized same-space background refresh request-stable without reloading the picker', async () => {
  read.mockResolvedValue([workflow]);
  const { result } = renderHook(useScopedWorkspace);
  await waitFor(() => expect(result.current.workspace.context.ready).toBe(true));
  const signal = read.mock.calls[0][1]!;
  act(() => useSpaceContextStore.getState().setLoading(true));
  expect(result.current.scope).toMatchObject({ ready: true, loading: true, key: 'user-a:97' });
  expect(result.current.workspace.workflows).toEqual([workflow]);
  expect(result.current.workspace.context.loading).toBe(false);
  expect(read).toHaveBeenCalledTimes(1);
  expect(signal.aborted).toBe(false);
  act(() => {
    useSpaceContextStore.getState().setSpaces([space(97)]);
    useSpaceContextStore.getState().setLoading(false);
  });
  expect(result.current.workspace.context.ready).toBe(true);
  expect(read).toHaveBeenCalledTimes(1);
  expect(initSpaceContext).not.toHaveBeenCalled();
});

it.each(['success', 'failure'])(
  'withdraws data on space refresh error and ignores late workflow %s',
  async (outcome) => {
    read.mockResolvedValueOnce([workflow]);
    const { result } = renderHook(useScopedWorkspace);
    await waitFor(() => expect(result.current.workspace.context.ready).toBe(true));
    let resolveOld!: (value: (typeof workflow)[]) => void;
    let rejectOld!: (error: Error) => void;
    read.mockImplementationOnce(
      () =>
        new Promise((resolve, reject) => {
          resolveOld = resolve;
          rejectOld = reject;
        }),
    );
    act(() => result.current.workspace.context.refreshWorkflows());
    expect(result.current.workspace.workflows).toEqual([]);
    const signal = read.mock.calls[1][1]!;
    act(() => useSpaceContextStore.getState().setLoading(true));
    expect(read).toHaveBeenCalledTimes(2);
    expect(signal.aborted).toBe(false);
    act(() => {
      useSpaceContextStore.getState().setLoading(false);
      useSpaceContextStore.getState().setError('space refresh unavailable');
    });
    expect(result.current.scope.ready).toBe(false);
    expect(result.current.workspace.workflows).toEqual([]);
    expect(result.current.workspace.context.error).toBe('space refresh unavailable');
    expect(signal.aborted).toBe(true);
    await act(async () => {
      if (outcome === 'success') resolveOld([{ ...workflow, id: 'old' }]);
      else rejectOld(new Error('old workflow failure'));
    });
    expect(result.current.workspace.workflows).toEqual([]);
    expect(result.current.workspace.context.error).toBe('space refresh unavailable');
    read.mockResolvedValueOnce([{ ...workflow, id: 'fresh' }]);
    act(() => useSpaceContextStore.getState().setError(undefined));
    expect(result.current.workspace.workflows).toEqual([]);
    await waitFor(() => expect(result.current.workspace.context.workflowId).toBe('fresh'));
    expect(read).toHaveBeenCalledTimes(3);
  },
);

it('withdraws an already loaded picker as soon as a background space refresh fails', async () => {
  read.mockResolvedValue([workflow]);
  const { result } = renderHook(useScopedWorkspace);
  await waitFor(() => expect(result.current.workspace.context.ready).toBe(true));
  act(() => useSpaceContextStore.getState().setLoading(true));
  expect(result.current.workspace.workflows).toEqual([workflow]);
  act(() => {
    useSpaceContextStore.getState().setLoading(false);
    useSpaceContextStore.getState().setError('space refresh failed');
  });
  expect(result.current.workspace.workflows).toEqual([]);
  expect(result.current.workspace.context).toMatchObject({
    ready: false,
    workflow: null,
    error: 'space refresh failed',
  });
  expect(read).toHaveBeenCalledTimes(1);
});

it('does not reuse old-account picker data when the shared space store retains its initialized space', async () => {
  read.mockResolvedValueOnce([workflow]);
  const { result, rerender } = renderHook(useScopedWorkspace);
  await waitFor(() => expect(result.current.workspace.context.ready).toBe(true));
  read.mockRejectedValueOnce(new Error('403 forbidden'));
  identity.mockReturnValue({ ready: true, loading: false, userId: 'user-b' });
  rerender();
  expect(result.current.scope).toMatchObject({ key: 'user-b:97', spaceId: '97' });
  expect(result.current.workspace.workflows).toEqual([]);
  await waitFor(() => expect(result.current.workspace.context.error).toBe('403 forbidden'));
  expect(read.mock.calls.map(([spaceId]) => spaceId)).toEqual(['97', '97']);
  expect(result.current.workspace.context.ready).toBe(false);
  expect(result.current.workspace.showIntroduction).toBe(false);
  expect(initSpaceContext).not.toHaveBeenCalled();
});
