/** @jest-environment jsdom */
import { useWorkflowList } from '@/hooks/useWorkflowList';
import type { TaskComposerContext, WorkflowMenuScope } from '@/services/tasks/taskMapper';
import { fetchExecutableWorkflows } from '@/services/tasks/taskService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/tasks/taskService', () => ({
  fetchExecutableWorkflows: jest.fn(),
}));

const mockedFetch = fetchExecutableWorkflows as jest.Mock;
const row = (workflowId: string, command = workflowId) => ({
  workflowId,
  title: `工作流 ${workflowId}`,
  packId: null,
  command,
  updatedAt: 1,
});
const page = (data: Array<ReturnType<typeof row>>, page = 1, total = data.length) => ({
  data,
  pagination: { page, pageSize: 50, total, totalPages: Math.max(1, Math.ceil(total / 50)) },
});

function sessionKeyFor(botRef: string) {
  return `session-${botRef}`;
}
function menuScope(botRef: string, authEpoch = 1): WorkflowMenuScope {
  return { userId: '60001', botRef, sessionKey: sessionKeyFor(botRef), authEpoch };
}
function composerContext(scope: WorkflowMenuScope | null): TaskComposerContext {
  return {
    sourceType: 'bot',
    ownerUserId: '60001',
    ownerBotId: 'default:60001',
    mainSessionId: scope?.sessionKey,
    workflowScope: scope ?? undefined,
  };
}

describe('useWorkflowList executable-workflows behavior', () => {
  beforeEach(() => {
    mockedFetch.mockReset();
  });

  it('loads the executable API with scope and server query', async () => {
    mockedFetch.mockResolvedValue(page([row('wf-support', 'support')]));
    const { result } = renderHook(() => useWorkflowList(composerContext(menuScope('default:60001'))));

    await act(async () => {
      await result.current.loadWorkflows();
    });

    expect(mockedFetch).toHaveBeenCalledWith(
      expect.objectContaining({
        botRef: 'default:60001',
        page: 1,
        pageSize: 50,
        q: '',
        signal: expect.any(AbortSignal),
      }),
    );
    expect(result.current.workflows).toEqual([row('wf-support', 'support')]);
    expect(result.current.workflowCoversAll).toBe(true);
    expect(result.current.workflowHasMore).toBe(false);

    act(() => result.current.searchWorkflows('知识'));
    // Full-coverage evidence is invalidated immediately; it must not reconcile a transient empty list.
    expect(result.current.workflowCoversAll).toBe(false);
    await waitFor(() => expect(result.current.workflowQuery).toBe('知识'));
    expect(mockedFetch).toHaveBeenLastCalledWith(
      expect.objectContaining({ botRef: 'default:60001', page: 1, pageSize: 50, q: '知识' }),
    );
  });

  it('loads a later page without replacing earlier rows or claiming full coverage', async () => {
    mockedFetch
      .mockResolvedValueOnce({ data: [row('wf-1'), row('wf-2')], pagination: { page: 1, pageSize: 2, total: 3, totalPages: 2 } })
      .mockResolvedValueOnce({ data: [row('wf-3')], pagination: { page: 2, pageSize: 2, total: 3, totalPages: 2 } });
    const { result } = renderHook(() => useWorkflowList(composerContext(menuScope('default:60001'))));

    await act(async () => {
      await result.current.loadWorkflows();
    });
    expect(result.current.workflowHasMore).toBe(true);
    expect(result.current.workflowCoversAll).toBe(false);

    await act(async () => {
      await result.current.loadMoreWorkflows();
    });
    expect(result.current.workflows.map((workflow) => workflow.workflowId)).toEqual(['wf-1', 'wf-2', 'wf-3']);
    expect(result.current.workflowCoversAll).toBe(false);
  });

  it('invalidates the loaded list and aborts the former scope request', async () => {
    const { result, rerender } = renderHook(({ ctx }) => useWorkflowList(ctx), {
      initialProps: { ctx: composerContext(menuScope('bot-a:60001')) },
    });
    let resolveFirst!: (value: Awaited<ReturnType<typeof fetchExecutableWorkflows>>) => void;
    mockedFetch.mockImplementationOnce(
      () => new Promise((resolve) => { resolveFirst = resolve; }),
    );
    act(() => {
      void result.current.loadWorkflows();
    });

    rerender({ ctx: composerContext(menuScope('bot-b:60001')) });
    expect(result.current.workflows).toEqual([]);
    expect(result.current.workflowQuery).toBe('');
    expect(result.current.workflowCoversAll).toBe(false);
    expect(mockedFetch.mock.calls[0][0].signal.aborted).toBe(true);

    await act(async () => {
      resolveFirst(page([row('old-a')]));
      await Promise.resolve();
    });
  });

  it('ignores a late response after later requests in an A→B→A scope sequence', async () => {
    const { result, rerender } = renderHook(({ ctx }) => useWorkflowList(ctx), {
      initialProps: { ctx: composerContext(menuScope('bot-a:60001')) },
    });
    let resolveA!: (value: Awaited<ReturnType<typeof fetchExecutableWorkflows>>) => void;
    let resolveB!: (value: Awaited<ReturnType<typeof fetchExecutableWorkflows>>) => void;
    let resolveA2!: (value: Awaited<ReturnType<typeof fetchExecutableWorkflows>>) => void;
    mockedFetch.mockImplementationOnce(
      () => new Promise((resolve) => { resolveA = resolve; }),
    );

    act(() => {
      void result.current.loadWorkflows();
    });

    rerender({ ctx: composerContext(menuScope('bot-b:60001')) });
    mockedFetch.mockImplementationOnce(
      () => new Promise((resolve) => { resolveB = resolve; }),
    );
    act(() => {
      void result.current.loadWorkflows();
    });

    rerender({ ctx: composerContext(menuScope('bot-a:60001')) });
    mockedFetch.mockImplementationOnce(
      () => new Promise((resolve) => { resolveA2 = resolve; }),
    );
    act(() => {
      void result.current.loadWorkflows();
    });

    await act(async () => {
      resolveA(page([row('old-a')]));
      resolveB(page([row('old-b')]));
      resolveA2(page([row('latest-a')]));
      await Promise.resolve();
    });
    expect(result.current.workflows.map((workflow) => workflow.workflowId)).toEqual(['latest-a']);
  });

  it('shows the parse/API error and renders no stale rows after a page-1 failure', async () => {
    const { result } = renderHook(() => useWorkflowList(composerContext(menuScope('default:60001'))));
    mockedFetch.mockRejectedValue(new Error('工作流接口响应格式无效'));

    await act(async () => {
      await result.current.loadWorkflows();
    });

    expect(result.current.workflowsError).toBe('工作流接口响应格式无效');
    expect(result.current.workflows).toEqual([]);
  });
});
