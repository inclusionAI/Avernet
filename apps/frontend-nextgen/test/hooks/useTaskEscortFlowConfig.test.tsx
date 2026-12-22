/** @jest-environment jsdom */

import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { taskEscortService } from '@/services/taskEscort';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { useIdentityStore } from '@/stores/identityStore';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/taskEscort', () => ({
  ...jest.requireActual('@/services/taskEscort'),
  taskEscortService: {
    createWorkflowFromYaml: jest.fn(),
    getWorkflow: jest.fn(),
    listExecutableWorkflowsForBot: jest.fn(),
    listWorkflows: jest.fn(),
    saveWorkflowSpec: jest.fn(),
  },
}));

const mockedService = taskEscortService as jest.Mocked<typeof taskEscortService>;
const options = { editable: true, botOwnerId: 'space-1', botId: 'bot-1', bindingOwnerId: 'owner-1', enabled: true };
const user = { userId: 'viewer-1', displayName: 'Viewer', provider: 'test' };
const workflow = { workflowId: 'risk-processor', title: '风险处理器', packId: null, updatedAt: 1 };
const spec = { id: workflow.workflowId, version: '1', title: workflow.title, nodes: [] };
const otherWorkflow = { ...workflow, workflowId: 'other-workflow' };
const yamlInput = { yaml: 'id: risk-processor' };

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => {
    resolve = finish;
  });
  return { promise, resolve };
}

describe('useTaskEscortFlowConfig', () => {
  beforeEach(() => {
    jest.resetAllMocks();
    useExternalAuthStore.getState().reset();
    useExternalAuthStore.getState().setAuthenticated(user);
    useIdentityStore.getState().reset();
    mockedService.listExecutableWorkflowsForBot.mockResolvedValue([]);
    mockedService.getWorkflow.mockResolvedValue(spec);
    mockedService.saveWorkflowSpec.mockResolvedValue(spec);
  });

  test('uses the persisted owner, not the space, and preserves the existing save payload', async () => {
    mockedService.listExecutableWorkflowsForBot.mockResolvedValue([workflow]);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledWith('bot-1:owner-1', expect.any(AbortSignal));

    act(() => result.current.selectWorkflow(otherWorkflow.workflowId));
    expect(mockedService.getWorkflow).not.toHaveBeenCalled();
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));
    expect(mockedService.getWorkflow).toHaveBeenCalledWith(workflow.workflowId);
    const save = deferred<typeof spec>();
    mockedService.saveWorkflowSpec.mockReturnValueOnce(save.promise);
    let saved!: ReturnType<typeof result.current.saveSpec>;
    act(() => {
      saved = result.current.saveSpec();
    });
    await act(() => result.current.refreshList());
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledTimes(1);
    await act(async () => {
      save.resolve(spec);
      expect(await saved).toEqual({ ok: true });
    });
    expect(mockedService.saveWorkflowSpec).toHaveBeenCalledWith(workflow.workflowId, spec, 'space-1', 'bot-1');
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('normalizes a compound Bot identity without appending the owner twice', async () => {
    const { result } = renderHook(() => useTaskEscortFlowConfig({ ...options, botId: 'bot-1:owner-1' }));
    await waitFor(() => expect(result.current.isLoadingList).toBe(false));
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledTimes(1);
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledWith('bot-1:owner-1', expect.any(AbortSignal));
    expect(result.current.error).toBeNull();
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test.each([
    { botId: 'bot-1', bindingOwnerId: undefined },
    { botId: 'bot-1:owner-1', bindingOwnerId: undefined },
    { botId: 'bot-1:other-owner', bindingOwnerId: 'owner-1' },
    { botId: undefined, bindingOwnerId: 'owner-1' },
  ])('makes no request for a missing or mismatched identity (%o)', async (identity) => {
    const { result } = renderHook(() => useTaskEscortFlowConfig({ ...options, ...identity }));
    await act(() => result.current.refreshList());
    expect(result.current.workflows).toEqual([]);
    expect(result.current.isLoadingList).toBe(false);
    expect(result.current.error).toMatch(/Bot/);
    expect(mockedService.listExecutableWorkflowsForBot).not.toHaveBeenCalled();
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('invalidates the first Bot scope across A → B → A, even if aborted lists resolve', async () => {
    const firstA = deferred<(typeof workflow)[]>();
    const listB = deferred<(typeof workflow)[]>();
    mockedService.listExecutableWorkflowsForBot
      .mockReturnValueOnce(firstA.promise)
      .mockReturnValueOnce(listB.promise)
      .mockResolvedValueOnce([workflow]);
    const { result, rerender } = renderHook(useTaskEscortFlowConfig, { initialProps: options });
    const firstSignal = mockedService.listExecutableWorkflowsForBot.mock.calls[0][1];
    expect(result.current.isLoadingList).toBe(true);

    rerender({ ...options, bindingOwnerId: 'owner-2' });
    const otherSignal = mockedService.listExecutableWorkflowsForBot.mock.calls[1][1];
    expect(firstSignal.aborted).toBe(true);
    expect(result.current.workflows).toEqual([]);
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenLastCalledWith('bot-1:owner-2', otherSignal);
    rerender(options);
    expect(otherSignal.aborted).toBe(true);
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));

    await act(async () => {
      firstA.resolve([otherWorkflow]);
      listB.resolve([otherWorkflow]);
    });
    expect(result.current.workflows).toEqual([workflow]);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('does not put a late spec back after authentication is lost and regained', async () => {
    const oldSpec = deferred<typeof spec>();
    mockedService.listExecutableWorkflowsForBot.mockResolvedValue([workflow]);
    mockedService.getWorkflow.mockReturnValueOnce(oldSpec.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    const originalSignal = mockedService.listExecutableWorkflowsForBot.mock.calls[0][1];
    act(() => result.current.selectWorkflow(workflow.workflowId));
    expect(result.current.isLoadingSpec).toBe(true);

    act(() => useExternalAuthStore.getState().setUnauthenticated());
    expect(originalSignal.aborted).toBe(true);
    expect(result.current.workflows).toEqual([]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.isLoadingSpec).toBe(false);
    expect(result.current.error).toMatch(/登录/);
    await act(() => result.current.refreshList());
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledTimes(1);

    act(() => useExternalAuthStore.getState().setAuthenticated(user));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));
    await act(async () => oldSpec.resolve({ ...spec, title: 'old auth spec' }));
    expect(result.current.spec).toEqual(spec);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('clears cached selection on an auth epoch change even when status is unchanged', async () => {
    const nextList = deferred<(typeof workflow)[]>();
    mockedService.listExecutableWorkflowsForBot.mockResolvedValueOnce([workflow]).mockReturnValueOnce(nextList.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));

    act(() => useExternalAuthStore.getState().bumpAuthEpoch());
    expect(result.current.workflows).toEqual([]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(result.current.isLoadingList).toBe(true);
    await act(async () => nextList.resolve([]));
    expect(result.current.isLoadingList).toBe(false);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('invalidates a cached spec even when auth status and epoch round-trip in one batch', async () => {
    useExternalAuthStore.getState().reset(); // ACE sessions leave external OAuth status unknown.
    const nextList = deferred<(typeof workflow)[]>();
    mockedService.listExecutableWorkflowsForBot.mockResolvedValueOnce([workflow]).mockReturnValueOnce(nextList.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));
    const originalSignal = mockedService.listExecutableWorkflowsForBot.mock.calls[0][1];

    act(() => {
      useExternalAuthStore.getState().setAuthError('auth unavailable');
      useExternalAuthStore.getState().reset();
    });
    expect(originalSignal.aborted).toBe(true);
    expect(result.current.spec).toBeNull();
    expect(result.current.workflows).toEqual([]);
    await act(async () => nextList.resolve([]));
    expect(result.current.isLoadingList).toBe(false);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('clears ACE workshop data across a batched human identity round-trip without sending the identity', async () => {
    useExternalAuthStore.getState().reset();
    useIdentityStore.getState().setCurrentIdentityId('human-a');
    const listB = deferred<(typeof workflow)[]>();
    const nextListA = deferred<(typeof workflow)[]>();
    mockedService.listExecutableWorkflowsForBot
      .mockResolvedValueOnce([workflow])
      .mockReturnValueOnce(listB.promise)
      .mockReturnValueOnce(nextListA.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));

    act(() => {
      useIdentityStore.getState().setCurrentIdentityId('human-b');
      useIdentityStore.getState().setCurrentIdentityId('human-a');
    });
    const calls = mockedService.listExecutableWorkflowsForBot.mock.calls;
    expect(calls).toEqual(Array.from({ length: 3 }, () => ['bot-1:owner-1', expect.any(AbortSignal)]));
    expect(calls[0][1].aborted).toBe(true);
    expect(calls[1][1].aborted).toBe(true);
    expect(result.current.spec).toBeNull();
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.workflows).toEqual([]);

    await act(async () => nextListA.resolve([]));
    await act(async () => listB.resolve([otherWorkflow]));
    expect(result.current.workflows).toEqual([]);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('restores an unsaved draft only after both refreshed discovery and detail succeed', async () => {
    const list = deferred<(typeof workflow)[]>();
    const detail = deferred<typeof spec>();
    mockedService.listExecutableWorkflowsForBot.mockResolvedValueOnce([workflow]).mockReturnValueOnce(list.promise);
    mockedService.getWorkflow.mockResolvedValueOnce(spec).mockReturnValueOnce(detail.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));
    const draft = { ...spec, title: 'unsaved' };
    act(() => result.current.updateSpec(draft));
    expect(result.current.spec).toEqual(draft);

    act(() => {
      void result.current.refreshList();
    });
    expect(result.current.spec).toBeNull();
    expect(result.current.selectedWorkflowId).toBeNull();
    await act(async () => list.resolve([workflow]));
    expect(result.current.isLoadingSpec).toBe(true);
    expect(result.current.spec).toBeNull();

    await act(async () => detail.resolve(spec));
    expect(result.current.spec).toEqual(draft);
    expect(result.current.selectedWorkflowId).toBe(workflow.workflowId);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('clears a cached draft if its detail read fails during refresh', async () => {
    mockedService.listExecutableWorkflowsForBot.mockResolvedValue([workflow]);
    mockedService.getWorkflow
      .mockResolvedValueOnce(spec)
      .mockRejectedValueOnce(new Error('Detail no longer accessible'));
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));
    act(() => result.current.updateSpec({ ...spec, title: 'unsaved' }));

    await act(() => result.current.refreshList());
    expect(result.current.workflows).toEqual([workflow]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(result.current.error).toBe('Detail no longer accessible');
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('reports a failed executable refresh without exposing the previous list or spec', async () => {
    mockedService.listExecutableWorkflowsForBot
      .mockResolvedValueOnce([workflow])
      .mockRejectedValueOnce(new Error('Workflow list denied'));
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    await waitFor(() => expect(result.current.spec).toEqual(spec));

    await act(() => result.current.refreshList());
    expect(result.current.workflows).toEqual([]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(result.current.isLoadingList).toBe(false);
    expect(result.current.error).toBe('Workflow list denied');
    act(() => result.current.selectWorkflow(workflow.workflowId));
    expect(mockedService.getWorkflow).toHaveBeenCalledTimes(1);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('aborts a superseded refresh and clears selection when the latest list omits the workflow', async () => {
    const firstRefresh = deferred<(typeof workflow)[]>();
    const latestRefresh = deferred<(typeof workflow)[]>();
    const oldSpec = deferred<typeof spec>();
    mockedService.listExecutableWorkflowsForBot
      .mockResolvedValueOnce([workflow])
      .mockReturnValueOnce(firstRefresh.promise)
      .mockReturnValueOnce(latestRefresh.promise);
    mockedService.getWorkflow.mockReturnValueOnce(oldSpec.promise);
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => result.current.selectWorkflow(workflow.workflowId));
    expect(result.current.selectedWorkflowId).toBe(workflow.workflowId);

    act(() => {
      void result.current.refreshList();
    });
    const firstSignal = mockedService.listExecutableWorkflowsForBot.mock.calls[1][1];
    expect(result.current.isLoadingList).toBe(true);
    expect(result.current.workflows).toEqual([]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    act(() => {
      void result.current.refreshList();
    });
    expect(firstSignal.aborted).toBe(true);

    await act(async () => latestRefresh.resolve([otherWorkflow]));
    await act(async () => {
      oldSpec.resolve(spec);
      firstRefresh.resolve([workflow]);
    });
    expect(result.current.workflows).toEqual([otherWorkflow]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test.each([true, false])(
    'selects a newly created workflow only if the requery includes it (%s)',
    async (authorized) => {
      const list = deferred<(typeof workflow)[]>();
      mockedService.createWorkflowFromYaml.mockResolvedValue(spec);
      mockedService.listExecutableWorkflowsForBot.mockResolvedValueOnce([]).mockReturnValueOnce(list.promise);
      const { result } = renderHook(() => useTaskEscortFlowConfig(options));
      await waitFor(() => expect(result.current.isLoadingList).toBe(false));

      let creation!: ReturnType<typeof result.current.createWorkflowFromYaml>;
      await act(async () => {
        creation = result.current.createWorkflowFromYaml(yamlInput);
      });
      expect(mockedService.createWorkflowFromYaml).toHaveBeenCalledWith(
        { ...yamlInput, botOwnerId: 'space-1', botId: 'bot-1' },
        [],
        mockedService.listExecutableWorkflowsForBot.mock.calls[0][1],
      );
      expect(result.current.isLoadingList).toBe(true);
      expect(result.current.selectedWorkflowId).toBeNull();
      expect(result.current.spec).toBeNull();

      const returnedWorkflows = authorized ? [workflow] : [otherWorkflow];
      await act(async () => {
        list.resolve(returnedWorkflows);
        expect(await creation).toEqual({ ok: true });
      });
      expect(result.current.selectedWorkflowId).toBe(authorized ? workflow.workflowId : null);
      expect(result.current.spec).toEqual(authorized ? spec : null);
      expect(result.current.workflows).toEqual(returnedWorkflows);
      expect(mockedService.listExecutableWorkflowsForBot.mock.calls).toEqual([
        ['bot-1:owner-1', expect.any(AbortSignal)],
        ['bot-1:owner-1', expect.any(AbortSignal)],
      ]);
      expect(mockedService.getWorkflow).not.toHaveBeenCalled();
      expect(mockedService.listWorkflows).not.toHaveBeenCalled();
    },
  );

  test('reports a failed post-create requery without exposing the created spec', async () => {
    mockedService.createWorkflowFromYaml.mockResolvedValue(spec);
    mockedService.listExecutableWorkflowsForBot
      .mockResolvedValueOnce([])
      .mockRejectedValueOnce(new Error('Requery failed'));
    const { result } = renderHook(() => useTaskEscortFlowConfig(options));
    await waitFor(() => expect(result.current.isLoadingList).toBe(false));

    // The write succeeded; the discovery failure must not invite a retry of the write.
    await act(async () => expect(await result.current.createWorkflowFromYaml(yamlInput)).toEqual({ ok: true }));
    expect(result.current.error).toBe('Requery failed');
    expect(result.current.workflows).toEqual([]);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(result.current.isLoadingList).toBe(false);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });

  test('does not requery or select when an old-scope creation completes after a Bot switch', async () => {
    const created = deferred<typeof spec>();
    mockedService.createWorkflowFromYaml.mockReturnValue(created.promise);
    mockedService.listExecutableWorkflowsForBot.mockResolvedValue([workflow]);
    const { result, rerender } = renderHook(useTaskEscortFlowConfig, { initialProps: options });
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));
    act(() => {
      void result.current.createWorkflowFromYaml(yamlInput);
    });
    const createSignal = mockedService.createWorkflowFromYaml.mock.calls[0][2];
    expect(createSignal?.aborted).toBe(false);
    rerender({ ...options, botId: 'bot-2' });
    expect(createSignal?.aborted).toBe(true);
    await waitFor(() => expect(result.current.workflows).toEqual([workflow]));

    await act(async () => created.resolve(spec));
    expect(mockedService.listExecutableWorkflowsForBot).toHaveBeenCalledTimes(2);
    expect(result.current.selectedWorkflowId).toBeNull();
    expect(result.current.spec).toBeNull();
    expect(result.current.isCreatingWorkflow).toBe(false);
    expect(mockedService.listWorkflows).not.toHaveBeenCalled();
  });
});
