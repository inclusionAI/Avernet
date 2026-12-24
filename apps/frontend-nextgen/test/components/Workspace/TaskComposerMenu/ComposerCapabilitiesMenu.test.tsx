/** @jest-environment jsdom */
import '../../../mocks/resizeObserverMock';
import { ComposerCapabilitiesMenu } from '@/components/Workspace/TaskComposerMenu';
import type { UseTaskExecutionResult } from '@/hooks/useTaskExecution';
import type { ComposerSelection } from '@/services/tasks/taskMapper';
import { afterEach, describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// 个别用例使用 fake timers 驱动 hover 宽限期/tooltip 延迟，结束时必须还原，避免污染后续用例。
afterEach(() => {
  jest.useRealTimers();
});

function execution(overrides: Partial<UseTaskExecutionResult> = {}): UseTaskExecutionResult {
  return {
    submitting: false,
    error: null,
    lastTaskId: null,
    workflows: [],
    workflowsLoading: false,
    workflowsError: null,
    workflowQuery: '',
    workflowTotal: 0,
    workflowHasMore: false,
    workflowCoversAll: false,
    loadWorkflows: jest.fn().mockResolvedValue(undefined),
    searchWorkflows: jest.fn(),
    loadMoreWorkflows: jest.fn().mockResolvedValue(undefined),
    workflowScope: null,
    selections: [],
    selectWorkflow: jest.fn(),
    selectDynamic: jest.fn(),
    dynamicTaskEnabled: true,
    dynamicTaskChecking: false,
    removeSelection: jest.fn(),
    clearSelection: jest.fn(),
    submit: jest.fn(),
    validate: jest.fn(() => null),
    ...overrides,
  };
}

describe('ComposerCapabilitiesMenu', () => {
  it('保留 RSI 入口和附件/任务/工作流入口，不恢复已迁走的计算任务入口', async () => {
    const onEvolution = jest.fn();
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        enableWorkflow
        onUpload={jest.fn()}
        onEvolution={onEvolution}
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    for (const name of ['上传文件', '任务', '工作流任务', 'RSI任务']) {
      expect(screen.getByRole('button', { name })).toBeEnabled();
    }
    expect(screen.queryByRole('button', { name: '计算任务' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'RSI任务' }));
    expect(onEvolution).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '添加附件' })).toHaveAttribute('aria-expanded', 'false');
  });

  it('未装配 RSI 回调时不显示 RSI 入口', async () => {
    const user = userEvent.setup();
    render(<ComposerCapabilitiesMenu execution={execution()} />);
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    expect(screen.queryByRole('button', { name: 'RSI任务' })).not.toBeInTheDocument();
  });

  it.each([{ disabled: true }, { showTaskEntries: false }])(
    '整体禁用或调试会话不允许启动 RSI：%o',
    async (gate) => {
      const onEvolution = jest.fn();
      const user = userEvent.setup();
      render(<ComposerCapabilitiesMenu execution={execution()} onEvolution={onEvolution} {...gate} />);
      await user.click(screen.getByRole('button', { name: '添加附件' }));
      const entry = screen.getByRole('button', { name: 'RSI任务' });
      expect(entry).toBeDisabled();
      await user.click(entry);
      expect(onEvolution).not.toHaveBeenCalled();
    },
  );

  it('可供调试会话仅复用附件入口，不显示任务创建项', async () => {
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        selections={[]}
        onUpload={jest.fn()}
        showTaskEntries={false}
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    expect(screen.getByRole('button', { name: '上传文件' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '任务' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '工作流任务' })).not.toBeInTheDocument();
  });

  it('仅渲染 ＋ 区，「通用协作能力」不渲染', () => {
    render(<ComposerCapabilitiesMenu execution={execution()} selections={[]} enableWorkflow />);
    expect(screen.getByRole('button', { name: '添加附件' })).toHaveAttribute('aria-haspopup', 'menu');
    expect(screen.queryByRole('button', { name: '通用协作能力' })).not.toBeInTheDocument();
  });

  it('未安装 task-intent-recognition 时任务行仍可见但禁用', async () => {
    const onDynamicSelected = jest.fn();
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        execution={execution({ dynamicTaskEnabled: false, dynamicTaskChecking: false })}
        selections={[]}
        onDynamicSelected={onDynamicSelected}
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    const taskRow = screen.getByRole('button', { name: '任务' });
    expect(taskRow).toBeInTheDocument();
    expect(taskRow).toBeDisabled();
    await user.click(taskRow);
    expect(onDynamicSelected).not.toHaveBeenCalled();
  });

  it('＋ 区维持原混排菜单：附件行与任务行同在，选动态任务回调生效', async () => {
    const onDynamicSelected = jest.fn();
    const onUpload = jest.fn();
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={[]}
        onUpload={onUpload}
        onDynamicSelected={onDynamicSelected}
      />,
    );
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    expect(screen.getByRole('button', { name: '上传文件' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '任务' })).toBeInTheDocument();
    expect(screen.queryByText('能力集')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '任务' }));
    expect(onDynamicSelected).toHaveBeenCalledTimes(1);
  });

  it('「上传文件」行不再挂 hover tooltip（气泡展开时自动弹出遮挡相邻行，2026-12-24 移除）', async () => {
    jest.useFakeTimers();
    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={[]}
        onUpload={jest.fn()}
        enableWorkflow
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    await user.hover(screen.getByRole('button', { name: '上传文件' }));
    // Radix Tooltip 默认 700ms 延迟，推进 1200ms 覆盖完整开窗周期。
    await act(async () => {
      jest.advanceTimersByTime(1200);
    });
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  });

  it('选中后胶囊常驻、chip 并列展示，可继续添加（原单选取代形态回归）', () => {
    const selections: ComposerSelection[] = [
      { kind: 'workflow', workflow: { workflowId: 'wf-1', title: '工作流A' } },
      { kind: 'dynamic' },
    ];
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={selections}
        onRemoveSelection={() => {}}
      />,
    );
    expect(screen.getByRole('button', { name: '添加附件' })).toBeInTheDocument();
    // 两枚 chip 并列展示，各带 x 清除钮。
    const clears = screen.getAllByRole('button', { name: '取消选择' });
    expect(clears).toHaveLength(2);
    expect(screen.getByText('工作流A')).toBeInTheDocument();
    expect(screen.getByText('任务')).toBeInTheDocument();
  });

  it('点 chip 的 x 按 key 调用 onRemoveSelection', async () => {
    const onRemoveSelection = jest.fn();
    const selections: ComposerSelection[] = [{ kind: 'workflow', workflow: { workflowId: 'wf-1', title: '工作流A' } }];
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={selections}
        onRemoveSelection={onRemoveSelection}
      />,
    );
    await user.click(screen.getAllByRole('button', { name: '取消选择' })[0]);
    expect(onRemoveSelection).toHaveBeenCalledWith('wf-1');
  });
});

describe('ComposerCapabilitiesMenu executable workflow panel', () => {
  it('opens the actual submenu by hover and refreshes server data on each new open', async () => {
    const user = userEvent.setup();
    const executionState = execution({
      workflows: [{ workflowId: 'wf-a', title: '工作流A', command: 'command-a', packId: null, updatedAt: 1 }],
      workflowsLoading: false,
      searchWorkflows: jest.fn(),
      workflowHasMore: false,
    });
    render(
      <ComposerCapabilitiesMenu
        execution={executionState}
        selections={[]}
        enableWorkflow
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    await user.hover(screen.getByRole('button', { name: '工作流任务' }));
    expect(screen.getByPlaceholderText('搜索工作流')).toBeInTheDocument();
    expect(screen.getByText('工作流A')).toBeInTheDocument();
    expect(executionState.loadWorkflows).toHaveBeenCalledTimes(1);

    await user.unhover(screen.getByRole('button', { name: '工作流任务' }));
    await user.hover(screen.getByRole('button', { name: '工作流任务' }));
    expect(executionState.loadWorkflows).toHaveBeenCalledTimes(1); // same open does not duplicate
  });

  it('sends search text to the server callback and can load later pages', async () => {
    const user = userEvent.setup();
    const executionState = execution({
      workflows: [{ workflowId: 'wf-a', title: '工作流A', command: 'command-a', packId: null, updatedAt: 1 }],
      workflowQuery: '',
      workflowTotal: 60,
      workflowHasMore: true,
    });
    render(
      <ComposerCapabilitiesMenu
        execution={executionState}
        selections={[]}
        enableWorkflow
      />,
    );
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    await user.hover(screen.getByRole('button', { name: '工作流任务' }));
    await user.type(screen.getByPlaceholderText('搜索工作流'), '知识');
    expect(executionState.searchWorkflows).toHaveBeenLastCalledWith('识');

    await user.click(screen.getByRole('button', { name: '加载更多（共 60 个）' }));
    expect(executionState.loadMoreWorkflows).toHaveBeenCalledTimes(1);
  });

  it('renders an inline error without exposing stale workflow rows', async () => {
    const user = userEvent.setup();
    const executionState = execution({
      workflows: [{ workflowId: 'wf-a', title: '不应出现的旧行', command: 'command-a', packId: null, updatedAt: 1 }],
      workflowsError: '工作流加载失败',
      workflowsLoading: false,
    });
    render(
      <ComposerCapabilitiesMenu
        execution={executionState}
        selections={[]}
        enableWorkflow
      />,
    );
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    await user.hover(screen.getByRole('button', { name: '工作流任务' }));

    expect(screen.getByText('工作流加载失败')).toBeInTheDocument();
    expect(screen.queryByText('不应出现的旧行')).not.toBeInTheDocument();
  });

  it('passes the server command and canonical workflowId when selecting a row', async () => {
    const user = userEvent.setup();
    const onWorkflowSelected = jest.fn();
    const executionState = execution({
      workflows: [{ workflowId: 'wf-a', title: '工作流A', command: 'command-a', packId: null, updatedAt: 1 }],
    });
    render(
      <ComposerCapabilitiesMenu
        execution={executionState}
        selections={[]}
        enableWorkflow
        onWorkflowSelected={onWorkflowSelected}
      />,
    );
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    await user.hover(screen.getByRole('button', { name: '工作流任务' }));
    await user.click(screen.getByRole('button', { name: '工作流A' }));

    expect(onWorkflowSelected).toHaveBeenCalledWith(
      expect.objectContaining({
        workflowId: 'wf-a',
        title: '工作流A',
        command: 'command-a',
      }),
    );
  });

  it('鼠标移出工作流行且未进入子面板：宽限期后子面板关闭，不因焦点回流行而重新展开', async () => {
    jest.useFakeTimers();
    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
    const executionState = execution({
      workflows: [{ workflowId: 'wf-a', title: '工作流A', command: 'command-a', packId: null, updatedAt: 1 }],
    });
    render(
      <ComposerCapabilitiesMenu
        execution={executionState}
        selections={[]}
        enableWorkflow
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    const row = screen.getByRole('button', { name: '工作流任务' });
    await user.hover(row);
    expect(screen.getByPlaceholderText('搜索工作流')).toBeInTheDocument();

    await user.unhover(row);
    await act(async () => {
      jest.advanceTimersByTime(400);
    });
    // 真实浏览器中 Radix 关闭子面板时会把焦点还给触发行（onCloseAutoFocus → triggerRef.focus()）。
    // jsdom 不会自动派发这次 focus，这里手动模拟，锁定「焦点回流不应重新展开」的回归。
    await act(async () => {
      row.focus();
    });
    expect(screen.queryByPlaceholderText('搜索工作流')).not.toBeInTheDocument();
  });
});
