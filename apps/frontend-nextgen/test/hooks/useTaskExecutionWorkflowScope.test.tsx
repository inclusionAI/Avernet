/** @jest-environment jsdom */
import { useTaskExecution } from '@/hooks/useTaskExecution';
import { useWorkflowList } from '@/hooks/useWorkflowList';
import type { TaskComposerContext, TaskComposerForm, WorkflowMenuScope } from '@/services/tasks/taskMapper';
import { executeTaskService, resolveWorkflowCommand } from '@/services/tasks/taskService';
import type { ExecutableWorkflowListItem } from '@/services/backendApi/workflows/workflowController';
import { useTaskStore } from '@/stores/taskStore';
import { useTaskSidePanelStore } from '@/stores/taskSidePanelStore';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/hooks/useWorkflowList', () => ({
  useWorkflowList: jest.fn(),
}));
jest.mock('@/services/tasks/taskService', () => ({
  executeTaskService: jest.fn(),
  resolveWorkflowCommand: jest.fn(),
}));
jest.mock('@/services/workspace/botSkillService', () => ({
  botSkillService: { hasTaskIntentSkillForBot: jest.fn().mockResolvedValue({ ok: true, data: false }) },
}));

const mockedWorkflowList = useWorkflowList as jest.Mock;
const mockedExecute = executeTaskService as jest.Mock;
const mockedResolve = resolveWorkflowCommand as jest.Mock;

const scope = (botRef: string, authEpoch = 1): WorkflowMenuScope => ({
  userId: '60001',
  botRef,
  sessionKey: `session-${botRef}`,
  authEpoch,
});
const baseContext = (workflowScope: WorkflowMenuScope | null): TaskComposerContext => ({
  sourceType: 'bot',
  ownerUserId: '60001',
  ownerBotId: 'default:60001',
  mainSessionId: workflowScope?.sessionKey,
  workflowScope: workflowScope ?? undefined,
});
const workflow = (workflowId: string, command = workflowId): ExecutableWorkflowListItem => ({
  workflowId,
  title: `工作流 ${workflowId}`,
  packId: null,
  command,
  updatedAt: 1,
});

function setListState(next: {
  workflows?: ExecutableWorkflowListItem[];
  loading?: boolean;
  error?: string | null;
  coversAll?: boolean;
}) {
  const currentScope = mockedWorkflowList.mock.calls.at(-1)?.[0]?.workflowScope ?? null;
  const state = {
    workflows: next.workflows ?? [],
    workflowsLoading: next.loading ?? false,
    workflowsError: next.error ?? null,
    workflowQuery: '',
    workflowTotal: (next.workflows ?? []).length,
    workflowHasMore: false,
    workflowCoversAll: next.coversAll ?? false,
    loadWorkflows: jest.fn(),
    searchWorkflows: jest.fn(),
    loadMoreWorkflows: jest.fn(),
    workflowScope: currentScope,
  };
  mockedWorkflowList.mockImplementation((context: TaskComposerContext | null) => ({
    ...state,
    workflowScope: context?.workflowScope ?? null,
  }));
}

function renderExecution(initialProps: { ctx: TaskComposerContext | null }) {
  setListState({ coversAll: false });
  return renderHook(
    ({ ctx }) =>
      useTaskExecution({ panelRef: { current: null } as never, context: ctx, submitPanelMessage: jest.fn() }),
    { initialProps },
  );
}

describe('useTaskExecution executable workflow scope and chips', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useTaskStore.getState().reset();
    useTaskSidePanelStore.getState().resetAll();
    mockedExecute.mockResolvedValue({ task_id: 'task-1', create_time: '2026-12-07T00:00:00Z', finish_time: null });
    mockedResolve.mockResolvedValue({ command: 'detail-command' });
    setListState({ coversAll: false });
  });

  it('keeps the canonical ID and directly uses the server response command', async () => {
    const { result } = renderExecution({ ctx: baseContext(scope('default:60001')) });
    await waitFor(() => expect(result.current.dynamicTaskChecking).toBe(false));

    act(() => {
      result.current.selectWorkflow({ workflowId: 'wf-support', title: '知识问答', command: 'support-command' });
    });
    const selection = result.current.selections[0];
    expect(selection).toMatchObject({ kind: 'workflow', workflow: { workflowId: 'wf-support', command: 'support-command' } });
    expect(mockedResolve).not.toHaveBeenCalled();
  });

  it('scope changes remove only workflow chips and preserve dynamic selection', async () => {
    const { result, rerender } = renderHook(
      ({ ctx }) =>
        useTaskExecution({ panelRef: { current: null } as never, context: ctx, submitPanelMessage: jest.fn() }),
      { initialProps: { ctx: baseContext(scope('bot-a:60001')) } },
    );
    await waitFor(() => expect(result.current.dynamicTaskChecking).toBe(false));
    act(() => {
      result.current.selectDynamic();
      result.current.selectWorkflow({ workflowId: 'wf-a', title: '工作流A', command: 'command-a' });
    });
    expect(result.current.selections).toHaveLength(1);

    rerender({ ctx: baseContext(scope('bot-b:60001')) });
    expect(result.current.selections).toEqual([]);
  });

  it('reconciles missing chips only when an empty page covers the whole result', async () => {
    const { result, rerender } = renderHook(
      ({ ctx }) =>
        useTaskExecution({ panelRef: { current: null } as never, context: ctx, submitPanelMessage: jest.fn() }),
      { initialProps: { ctx: baseContext(scope('bot-a:60001')) } },
    );
    await waitFor(() => expect(result.current.dynamicTaskChecking).toBe(false));
    act(() => {
      result.current.selectWorkflow({ workflowId: 'wf-1', title: '保留', command: 'command-1' });
      result.current.selectWorkflow({ workflowId: 'wf-2', title: '缺失', command: 'command-2' });
    });

    setListState({ workflows: [workflow('wf-1')], coversAll: false });
    rerender({ ctx: baseContext(scope('bot-a:60001')) });
    expect(result.current.selections).toHaveLength(2);

    setListState({ workflows: [workflow('wf-1')], coversAll: true });
    rerender({ ctx: baseContext(scope('bot-a:60001')) });
    expect(result.current.selections.map((selection) => selection.kind === 'workflow' ? selection.workflow.workflowId : selection.kind)).toEqual(['wf-1']);
  });

  it('uses the selected command in execute requests without GETting workflow detail', async () => {
    const form: TaskComposerForm = {
      title: '任务',
      instruction: '执行',
      objective: '执行',
      acceptances: [],
      taskType: 'workflow',
      workflowId: 'wf-support',
    };
    const { result } = renderExecution({ ctx: baseContext(scope('default:60001')) });
    await waitFor(() => expect(result.current.dynamicTaskChecking).toBe(false));
    act(() => {
      result.current.selectWorkflow({ workflowId: 'wf-support', title: '知识问答', command: 'support-command' });
    });

    await act(async () => {
      await result.current.submit(form);
    });
    expect(mockedExecute).toHaveBeenCalledWith(expect.objectContaining({ form: expect.objectContaining({ workflowId: 'support-command' }) }));
    expect(mockedResolve).not.toHaveBeenCalled();
  });
});
