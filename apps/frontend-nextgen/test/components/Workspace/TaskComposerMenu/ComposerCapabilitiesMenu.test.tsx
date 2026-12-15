/** @jest-environment jsdom */
import '../../../mocks/resizeObserverMock';
/** ComposerCapabilitiesMenu 回归：＋ 区混排菜单行为不变；2.0 重构后输入区不再渲染
 * 「通用协作能力」能力集下拉（能力消费由 /skill、/mcp 命令面板承接）；
 * 多胶囊 chips 并列叠加与逐 chip x 清除。 */
import { ComposerCapabilitiesMenu } from '@/components/Workspace/TaskComposerMenu';
import type { UseTaskExecutionResult } from '@/hooks/useTaskExecution';
import type { ComposerSelection } from '@/services/tasks/taskMapper';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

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

describe('ComposerCapabilitiesMenu（胶囊双区拆分）', () => {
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

  it('输入区只渲染 ＋ 区，不再渲染能力集下拉入口', () => {
    render(<ComposerCapabilitiesMenu execution={execution()} selections={[]} enableWorkflow />);
    expect(screen.getByRole('button', { name: '添加附件' })).toHaveAttribute('aria-haspopup', 'menu');
    expect(screen.queryByRole('button', { name: '通用协作能力' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '默认能力集' })).not.toBeInTheDocument();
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
    // 能力集下拉已随 2.0 重构移除：打开附件菜单也不渲染能力集入口。
    expect(screen.queryByRole('button', { name: '默认能力集' })).not.toBeInTheDocument();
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
    // 触发器常驻：不因存在选中态而消失；能力集下拉不再渲染。
    expect(screen.getByRole('button', { name: '添加附件' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '默认能力集' })).not.toBeInTheDocument();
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
});
