/** @jest-environment jsdom */
import '../../../mocks/resizeObserverMock';
/** ComposerCapabilitiesMenu 双区拆分回归（add-composer-capability-set-viewer）：
 * ＋ 区维持原混排菜单行为、「通用协作能力」文案区按 capabilitySets 装配渲染/隐藏、
 * 多胶囊 chips 并列叠加与逐 chip x 清除。 */
import { ComposerCapabilitiesMenu } from '@/components/Workspace/TaskComposerMenu';
import type { ComposerCapabilitySetsState } from '@/components/Workspace/CapabilitySetViewer/types';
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

/** 能力集装配桩（单聊 我的/团队空间 Bot 场景传入）。 */
function capabilitySets(overrides: Partial<ComposerCapabilitySetsState> = {}): ComposerCapabilitySetsState {
  return {
    sets: [{ id: 'set-1', name: '默认能力集', isDefault: true, mcps: [] }],
    isLoading: false,
    load: jest.fn(),
    fetchSetSkills: jest.fn().mockResolvedValue({ skills: [], failed: false }),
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

  it('可供调试会话仅复用附件和能力集入口，不显示任务创建项', async () => {
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        selections={[]}
        onUpload={jest.fn()}
        capabilitySets={capabilitySets()}
        showTaskEntries={false}
      />,
    );

    await user.click(screen.getByRole('button', { name: '添加附件' }));
    expect(screen.getByRole('button', { name: '上传文件' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '任务' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '工作流任务' })).not.toBeInTheDocument();
  });

  it('未装配 capabilitySets（好友Bot/协作群形态）：仅渲染 ＋ 区，「通用协作能力」不渲染', () => {
    render(<ComposerCapabilitiesMenu execution={execution()} selections={[]} enableWorkflow />);
    expect(screen.getByRole('button', { name: '添加附件' })).toHaveAttribute('aria-haspopup', 'menu');
    expect(screen.queryByRole('button', { name: '通用协作能力' })).not.toBeInTheDocument();
  });

  it('装配 capabilitySets（我的/团队Bot）：＋ 区与「通用协作能力」区并列渲染', () => {
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={[]}
        enableWorkflow
        capabilitySets={capabilitySets()}
      />,
    );
    const attachTrigger = screen.getByRole('button', { name: '添加附件' });
    expect(attachTrigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(attachTrigger).toHaveAttribute('aria-expanded', 'false');
    // 入口显示真实激活集名（2026-11-04 需求）：mock 单集 name 直出，非写死「通用协作能力」。
    const capabilityTrigger = screen.getByRole('button', { name: '默认能力集' });
    expect(capabilityTrigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(capabilityTrigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('多集时入口显示首个真实集名 + 个数徽标（2026-11-04 需求）', () => {
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={[]}
        enableWorkflow
        capabilitySets={capabilitySets({
          sets: [
            { id: 'set-1', name: '默认能力集', isDefault: true, mcps: [] },
            { id: 'set-2', name: '数据分析集', isDefault: false, mcps: [] },
          ],
        })}
      />,
    );
    // aria 语义含总数；可见文案为首集真实名，徽标标注个数。
    expect(screen.getByRole('button', { name: '默认能力集 等 2 个能力集' })).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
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
        capabilitySets={capabilitySets()}
      />,
    );
    await user.click(screen.getByRole('button', { name: '添加附件' }));
    expect(screen.getByRole('button', { name: '上传文件' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '任务' })).toBeInTheDocument();
    expect(screen.queryByText('能力集')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '任务' }));
    expect(onDynamicSelected).toHaveBeenCalledTimes(1);
    // 「通用协作能力」触发器仍常驻（未连带触发生效）；入口文案随真实集名（mock 单集）。
    expect(screen.getByRole('button', { name: '默认能力集' })).toBeInTheDocument();
  });

  it('「通用协作能力」区打开能力集列表并触发 load（不牵连 ＋ 区气泡）', async () => {
    const set = capabilitySets();
    const user = userEvent.setup();
    render(
      <ComposerCapabilitiesMenu
        execution={execution()}
        selections={[]}
        enableWorkflow
        capabilitySets={set}
      />,
    );
    await user.click(screen.getByRole('button', { name: '默认能力集' }));
    // 挂载预载 1 次 + 打开重拉 1 次（2026-11-04 入口真实名需求引入挂载预载）。
    expect(set.load).toHaveBeenCalledTimes(2);
    // 入口真实名与气泡列表集名同名共存（入口改造后两处可见同名文本）。
    expect(screen.getAllByText('默认能力集')).toHaveLength(2);
    expect(screen.getByText('查看明细')).toBeInTheDocument();
    // ＋ 区气泡未被连带打开。
    expect(screen.queryByRole('button', { name: '上传文件' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '任务' })).not.toBeInTheDocument();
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
        capabilitySets={capabilitySets()}
      />,
    );
    // 双触发器常驻：不因存在选中态而消失（入口文案为真实集名，mock 单集）。
    expect(screen.getByRole('button', { name: '添加附件' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '默认能力集' })).toBeInTheDocument();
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
