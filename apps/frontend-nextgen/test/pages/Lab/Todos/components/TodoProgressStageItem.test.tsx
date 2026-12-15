/** @jest-environment jsdom */
import type { TodoStageProgress } from '@/domain/todos/models';
import { TodoProgressStageItem } from '@/pages/Lab/Todos/components/TodoProgressStageItem';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

function stage(overrides: Partial<TodoStageProgress> = {}): TodoStageProgress {
  return {
    stageInstanceId: 'stage-instance-1',
    code: 'stage_1',
    name: '需求分析',
    order: 1,
    kind: 'bot',
    status: 'in_progress',
    ownerUserId: '',
    ownerUserName: '',
    executorSubjectId: 'bot-1',
    executorSubjectName: '待办助手',
    summary: '已完成需求范围确认',
    currentStep: '正在编写核心代码',
    steps: [
      {
        stepId: 'step-1',
        name: '已完成需求范围确认',
        detail: '',
        occurredAt: '2026-11-30T02:00:00Z',
      },
    ],
    outputs: [],
    attemptCount: 1,
    detailsLoaded: true,
    messagesComplete: undefined,
    ignoredMessageCount: 0,
    updatedAt: '2026-11-30T02:50:00Z',
    reviewRequired: false,
    ...overrides,
  };
}

function renderStage(
  currentStage: TodoStageProgress,
  {
    isCurrent = true,
    canViewSession = false,
    ownerBotUserIdMap = {},
    botNameMap = {},
    onExpandStage = jest.fn(),
  } = {},
) {
  const item = (nextStage: TodoStageProgress) => (
    <TodoProgressStageItem
      stage={nextStage}
      canViewSession={canViewSession}
      ownerBotUserIdMap={ownerBotUserIdMap}
      botNameMap={botNameMap}
      isCurrent={isCurrent}
      isLast
      onExpandStage={onExpandStage}
    />
  );
  const result = render(item(currentStage));
  return {
    onExpandStage,
    container: result.container,
    rerenderStage: (nextStage: TodoStageProgress) => result.rerender(item(nextStage)),
  };
}

test('轮询返回进度后展示当前版本的全部成果、当前动作和最近探测时间', () => {
  const { rerenderStage } = renderStage(
    stage({
      summary: '',
      steps: [],
    }),
  );

  rerenderStage(
    stage({
      summary: '已完成核心代码编写',
      steps: [
        {
          stepId: 'step-1',
          name: '已完成需求范围确认',
          detail: '',
          occurredAt: '2026-11-30T02:00:00Z',
        },
        {
          stepId: 'step-2',
          name: '已完成核心代码编写',
          detail: '',
          occurredAt: '2026-11-30T02:40:00Z',
        },
      ],
    }),
  );

  expect(screen.getByText('已完成需求范围确认')).toBeInTheDocument();
  expect(screen.getAllByText('已完成核心代码编写')).toHaveLength(1);
  expect(screen.getByText('当前步骤：正在编写核心代码')).toBeInTheDocument();
  expect(screen.getByText(/最近探测/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '加载子步骤' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '查看子步骤' })).not.toBeInTheDocument();
});

test('查看会话在新页面打开且不离开待办详情', () => {
  renderStage(stage({ executorSubjectId: 'bot-1:owner-1', sessionId: 'session-1' }), {
    canViewSession: true,
  });

  const link = screen.getByRole('link', { name: '查看会话' });
  expect(link).toHaveAttribute('href', '/workspace/chat?bot=bot-1%3Aowner-1&session=session-1');
  expect(link).toHaveAttribute('target', '_blank');
  expect(link).toHaveAttribute('rel', 'noopener noreferrer');
});

test('查看会话优先进度接口返回的运行时 assignee，避免旧占位 executor 混配 session', () => {
  renderStage(
    stage({
      executorSubjectId: 'bot-1',
      executorSubjectName: 'Bot One',
      sessionId: 'session-3',
      sessionAssigneeId: 'bot-3:owner-3',
    }),
    { canViewSession: true, botNameMap: { 'bot-3': 'Bot Three' } },
  );

  expect(screen.getByText('Bot Three')).toBeInTheDocument();
  const link = screen.getByRole('link', { name: '查看会话' });
  expect(link).toHaveAttribute(
    'href',
    '/workspace/chat?bot=bot-3%3Aowner-3&session=session-3',
  );
});

test('空 blocker 不渲染黄色提示框', () => {
  const { container } = renderStage(stage({ blocker: {} }));

  expect(container.querySelector('.bg-warning\\/10')).not.toBeInTheDocument();
  expect(screen.queryByText(/下一步：/)).not.toBeInTheDocument();
});

test('当前阶段详情暂不可用时不展示手动加载按钮', () => {
  renderStage(
    stage({
      detailsLoaded: false,
      currentStep: undefined,
      steps: [],
    }),
  );

  expect(screen.getByText('当前进度详情暂不可用')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '加载子步骤' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '查看子步骤' })).not.toBeInTheDocument();
});

test('历史阶段详情未加载时可按需查看子步骤', async () => {
  const onExpandStage = jest.fn();
  renderStage(
    stage({
      status: 'completed',
      detailsLoaded: false,
      stageRolloutId: 100,
      sessionId: 'session-history',
      currentStep: undefined,
      steps: [],
    }),
    { isCurrent: false, onExpandStage },
  );

  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '查看子步骤' }));
  });
  expect(onExpandStage).toHaveBeenCalledWith('stage_1');
});

test('没有会话的阶段不展示手动加载子步骤按钮', () => {
  renderStage(
    stage({
      status: 'not_started',
      detailsLoaded: false,
      currentStep: undefined,
      steps: [],
    }),
    { isCurrent: false },
  );

  expect(screen.queryByRole('button', { name: '查看子步骤' })).not.toBeInTheDocument();
});

test('点击历史阶段时暂时禁用加载按钮', async () => {
  let resolveLoad!: () => void;
  const onExpandStage = jest.fn(() => new Promise<void>((resolve) => {
    resolveLoad = resolve;
  }));
  renderStage(
    stage({
      status: 'completed',
      detailsLoaded: false,
      stageRolloutId: 100,
      sessionId: 'session-history',
      currentStep: undefined,
      steps: [],
    }),
    { isCurrent: false, onExpandStage },
  );

  const button = screen.getByRole('button', { name: '查看子步骤' });
  fireEvent.click(button);
  const loadingButton = screen.getByRole('button', { name: '子步骤加载中…' });
  expect(loadingButton).toBeDisabled();
  expect(loadingButton).toHaveAttribute('aria-busy', 'true');

  await act(async () => {
    resolveLoad();
  });
  await waitFor(() => expect(screen.getByRole('button', { name: '查看子步骤' })).not.toBeDisabled());
});

test('点击历史阶段后详情返回时立即展开子步骤', async () => {
  const onExpandStage = jest.fn();
  const { rerenderStage } = renderStage(
    stage({
      status: 'completed',
      detailsLoaded: false,
      stageRolloutId: 100,
      sessionId: 'session-history',
      currentStep: undefined,
      steps: [],
    }),
    { isCurrent: false, onExpandStage },
  );

  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '查看子步骤' }));
  });
  rerenderStage(
    stage({
      status: 'completed',
      detailsLoaded: true,
      currentStep: undefined,
      steps: [
        {
          stepId: 'step-history',
          name: '历史阶段已完成',
          detail: '',
        },
      ],
    }),
  );

  expect(screen.getByText('历史阶段已完成')).toBeInTheDocument();
});

test('历史阶段详情已加载但没有投影记录时展示空态', () => {
  renderStage(
    stage({
      status: 'completed',
      detailsLoaded: true,
      currentStep: undefined,
      steps: [],
    }),
    { isCurrent: false },
  );

  expect(screen.getByText('暂无子步骤记录')).toBeInTheDocument();
});

test('不展示后端忽略的不可识别消息计数', () => {
  renderStage(stage({
    ignoredMessageCount: 2,
    messagesComplete: true,
  }));

  expect(screen.queryByText(/已忽略 .* 条不可识别消息/)).not.toBeInTheDocument();
});

test('进度产物只展示名称和摘要，不提供预览下载入口', () => {
  renderStage(
    stage({
      outputs: [
        {
          kind: 'file',
          name: '定价与功能矩阵.md',
          artifactId: 'artifact-file',
          summary: 'Markdown 产物',
        },
      ],
    }),
  );

  expect(screen.getByText('定价与功能矩阵.md')).toBeInTheDocument();
  expect(screen.getByText('Markdown 产物')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '预览' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '下载' })).not.toBeInTheDocument();
});

test('阶段徽标使用待自动处理与待人工介入的新文案', () => {
  const { rerenderStage } = renderStage(stage({ status: 'not_started' }));

  expect(screen.getByText('待自动处理')).toBeInTheDocument();
  expect(screen.queryByText('未开始')).not.toBeInTheDocument();

  rerenderStage(stage({ status: 'pending_action' }));

  expect(screen.getByText('待人工介入')).toBeInTheDocument();
  expect(screen.queryByText('等待处理')).not.toBeInTheDocument();
});
