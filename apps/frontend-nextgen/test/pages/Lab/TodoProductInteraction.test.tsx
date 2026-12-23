/** @jest-environment jsdom */
import type { BotDomain } from '@/domain/botWorkshop';
import type {
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionPage,
  TodoProgress,
  TodoRecord,
} from '@/domain/todos/models';
import TodoDetailPage from '@/pages/Lab/Todos/TodoDetailPage';
import * as todoService from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { history } from '@umijs/max';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({
    pathname: '/lab/todos/todo-1',
    search: (globalThis as { __todoFocusQuery?: string }).__todoFocusQuery ?? '',
  }),
  useParams: () => ({ todoId: 'todo-1' }),
}));

jest.mock('@/hooks/useSpaceContext', () => ({
  useSpaceContext: (selector: (value: unknown) => unknown) =>
    selector({
      currentSpace: { spaceId: 10, spaceName: '测试空间', spaceType: 'TEAM' },
      currentSpaceId: 10,
      initialized: true,
    }),
}));

jest.mock('@/hooks/useHumanIdentity', () => ({
  useHumanIdentity: () => ({
    identity: { userId: 'user-1', displayName: '风太', avatarUrl: undefined, online: true },
    status: 'ready',
  }),
}));

jest.mock('@/services/todos/todoService', () => ({
  loadTodo: jest.fn(),
  loadTodoOwners: jest.fn(),
  loadTodoBots: jest.fn(),
  acceptTodo: jest.fn(),
  loadTodoInteractions: jest.fn(),
  addTodoInteraction: jest.fn(),
  addTodoProductInteraction: jest.fn(),
  cancelTodo: jest.fn(),
  loadTodoProductInteractionPage: jest.fn(),
  stopTodoProductInteraction: jest.fn(),
  loadTodoEvents: jest.fn(),
  loadTodoArtifacts: jest.fn(),
  loadTodoMentionBots: jest.fn(),
  downloadTodoArtifactContent: jest.fn(),
  startTodoRun: jest.fn(),
  loadTodoProgress: jest.fn(),
  completeTodoStageReview: jest.fn(),
  reportTodoUserActionInBackground: jest.fn(),
}));

jest.mock('@/domain/botAvatar', () => ({
  generateBotAvatar: jest.fn(() => ''),
  generateBotAvatarBatch: jest.fn(() => []),
  resolveBotAvatarUrl: jest.fn(() => ''),
}));

jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

function productComposer(): HTMLElement {
  return screen.getByRole('region', { name: '发起 Product 待办互动' });
}

function productCommentInput(): HTMLTextAreaElement {
  return within(productComposer()).getByLabelText('评论，与待办助手对话');
}

const mockedService = jest.mocked(todoService);
const mockedHistory = jest.mocked(history);

const todo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: 'Q3 竞品分析',
  description: '整理三款产品的定价与功能矩阵',
  botId: 'bot-1',
  botName: '数据分析助手',
  ownerId: 'user-1',
  status: 'pending_action',
  canCancel: true,
  collabContextId: 'ctx-1',
  createdAt: '2026-11-08T01:12:00Z',
  updatedAt: '2026-11-08T06:48:00Z',
};

const productProgress: TodoProgress = {
  todoId: 'todo-1',
  status: 'pending_action',
  runtimeKind: 'product_collet',
  runtimeUnavailable: false,
  currentStageCode: 'analyze',
  stages: [
    {
      stageInstanceId: 'stage-1',
      code: 'analyze',
      name: '需求分析',
      order: 1,
      kind: 'bot',
      status: 'pending_action',
      ownerUserId: 'human-1',
      ownerUserName: '风太',
      executorSubjectId: 'bot-1',
      executorSubjectName: '数据分析助手',
      summary: '等待补充信息',
      steps: [
        {
          stepId: 'product-step-1',
          name: '已完成需求澄清',
          detail: '产出需求理解和验收项',
          occurredAt: '2026-11-27T09:55:00Z',
        },
      ],
      outputs: [],
      attemptCount: 1,
      detailsLoaded: true,
      ignoredMessageCount: 0,
      reviewRequired: true,
      reviewStageInstanceId: 'approval-stage',
      sessionId: 'session-1',
    },
    {
      stageInstanceId: 'stage-2',
      code: 'develop',
      name: '代码开发',
      order: 2,
      kind: 'bot',
      status: 'not_started',
      ownerUserId: 'human-1',
      ownerUserName: '风太',
      executorSubjectId: 'bot-2',
      executorSubjectName: '开发助手',
      summary: '等待前序节点完成',
      steps: [],
      outputs: [],
      attemptCount: 0,
      detailsLoaded: false,
      ignoredMessageCount: 0,
      reviewRequired: false,
    },
  ],
};

function productInteraction(overrides: Partial<TodoProductInteraction> = {}): TodoProductInteraction {
  return {
    interactionId: 'pi-1',
    todoId: 'todo-1',
    kind: 'human_message',
    actorId: '149844',
    actorName: '风太',
    requestMessage: '请补充价格来源',
    deliveryState: 'succeeded',
    productColletId: 1,
    colletRolloutId: 10,
    expectedRevision: 3,
    response: { type: 'RE_DO', message: '已接受补充要求，正在重做。' },
    createdAt: '2026-11-27T10:00:00Z',
    updatedAt: '2026-11-27T10:00:01Z',
    ...overrides,
  };
}

const productTimeline: TodoProductInteractionPage['timeline'] = {
  events: [
    {
      eventId: 'timeline-todo-1',
      todoId: 'todo-1',
      eventType: 'todo_started',
      occurredAt: '2026-11-27T09:50:00Z',
      title: '待办开始',
      description: 'Q3 竞品分析',
    },
    {
      eventId: 'timeline-stage-1',
      todoId: 'todo-1',
      eventType: 'stage_started',
      occurredAt: '2026-11-27T09:55:00Z',
      title: '阶段开始',
      stageCode: 'analyze',
      stageName: '需求分析',
      description: '已完成需求澄清',
    },
    {
      eventId: 'timeline-progress-1',
      todoId: 'todo-1',
      eventType: 'progress',
      occurredAt: '2026-11-27T09:56:00Z',
      title: '已完成需求澄清',
      stageCode: 'analyze',
      stageName: '需求分析',
    },
    {
      eventId: 'timeline-artifact-old',
      todoId: 'todo-1',
      eventType: 'artifact',
      occurredAt: '2026-11-27T09:57:00Z',
      title: '旧版本分析报告',
      stageCode: 'analyze',
      stageName: '需求分析',
    },
    {
      eventId: 'timeline-artifact-new',
      todoId: 'todo-1',
      eventType: 'artifact',
      occurredAt: '2026-11-27T10:05:00Z',
      title: '新版本分析报告',
      stageCode: 'analyze',
      stageName: '需求分析',
      artifactId: 'artifact-file',
    },
  ],
  sessions: [
    {
      sessionId: 'timeline-todo-assistant',
      speaker: 'todo_assistant',
      startedAt: '2026-11-27T09:50:00Z',
      interactionIds: [],
      eventIds: ['timeline-todo-1', 'timeline-stage-1', 'timeline-progress-1', 'timeline-artifact-old'],
    },
    {
      sessionId: 'timeline-pi-1',
      speaker: 'human',
      startedAt: '2026-11-27T10:00:00Z',
      actorId: '149844',
      actorName: '风太',
      interactionIds: ['pi-1'],
      eventIds: ['timeline-artifact-new'],
    },
  ],
};

const interactionFileArtifact: Extract<TodoArtifact, { kind: 'file' }> = {
  artifactId: 'artifact-file',
  todoId: 'todo-1',
  executionId: 'product_stage_1001',
  artifactName: '新版本分析报告',
  kind: 'file',
  content: {
    fileName: 'analysis-report.md',
    fileType: 'text/markdown',
    size: 1024,
    isFinalArtifact: true,
  },
  createdAt: '2026-11-27T10:05:00Z',
  stageCode: 'analyze',
};

const assistantOnlyTimeline: TodoProductInteractionPage['timeline'] = {
  events: productTimeline.events.filter((event) => event.eventId !== 'timeline-artifact-new'),
  sessions: [productTimeline.sessions[0]],
};

function resetStore() {
  useTodoStore.setState({
    todos: [],
    total: 0,
    selectedTodo: null,
    interactions: [],
    events: [],
    artifacts: [],
    progress: null,
    productInteractionPage: null,
    productInteractionLoading: false,
    productInteractionError: null,
    mutationLoading: false,
    listLoading: false,
    detailLoading: false,
    eventsLoading: false,
    artifactsLoading: false,
    progressLoading: false,
    listError: null,
    detailError: null,
    eventsError: null,
    artifactsError: null,
    progressError: null,
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  resetStore();
  mockedService.loadTodo.mockResolvedValue(todo);
  mockedService.loadTodoOwners.mockResolvedValue([]);
  mockedService.loadTodoBots.mockResolvedValue([{ id: 'bot-1', name: 'Bot One', ownerId: 'actual-owner-id' } as unknown as BotDomain]);
  mockedService.loadTodoInteractions.mockResolvedValue([]);
  mockedService.loadTodoEvents.mockResolvedValue([]);
  mockedService.loadTodoArtifacts.mockResolvedValue([]);
  mockedService.loadTodoMentionBots.mockResolvedValue([]);
  mockedService.downloadTodoArtifactContent.mockResolvedValue(new Blob(['file']));
  mockedService.addTodoProductInteraction.mockResolvedValue(
    productInteraction({ interactionId: 'pi-2', requestMessage: '补充价格来源' }),
  );
  mockedService.loadTodoProgress.mockResolvedValue(productProgress);
  mockedService.cancelTodo.mockResolvedValue({ ...todo, status: 'cancelled' });
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
});

describe('Todo Product interaction', () => {
  beforeEach(() => {
    mockedService.loadTodoProgress.mockResolvedValue(productProgress);
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [productInteraction()],
      canSend: true,
      timeline: productTimeline,
    });
    mockedService.addTodoProductInteraction.mockResolvedValue(
      productInteraction({ interactionId: 'pi-2', requestMessage: '补充价格来源' }),
    );
  });

  it('人工介入态隐藏自由回复框，仅展示取消、通过、退回修改三操作', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          reviewStageInstanceId: 'approval-stage',
        },
      ],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '发起 Product 待办互动' })).not.toBeInTheDocument();
    expect(within(interactionView).queryByRole('button', { name: '确认通过' })).not.toBeInTheDocument();
    expect(within(interactionView).queryByRole('button', { name: '审核不通过' })).not.toBeInTheDocument();

    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    expect(within(actions).getByRole('button', { name: '取消' })).toBeInTheDocument();
    expect(within(actions).getByRole('button', { name: '通过' })).toBeInTheDocument();
    expect(within(actions).getByRole('button', { name: '退回修改' })).toBeInTheDocument();
  });


  it('pending_action 没有审核阶段 ID 时不展示通过入口，也不会提交 Bot 阶段', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [
        {
          ...productProgress.stages[0],
          reviewStageInstanceId: undefined,
        },
      ],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).queryByRole('region', { name: '人工介入操作' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(productCommentInput()).toBeEnabled();
    expect(mockedService.completeTodoStageReview).not.toHaveBeenCalled();
  });

  it('门禁未通过时保留自由互动并展示当前阶段提示', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewStageInstanceId: undefined,
          blocker: {
            reason: '门禁未通过：\n- 单元测试全部通过：2 个用例失败：test_demo.py::test_case',
            requestedAction: '请根据门禁反馈调整执行方案',
          },
        },
      ],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const composer = productComposer();
    expect(within(composer).getByText('请根据门禁反馈调整执行方案')).toBeInTheDocument();
    expect(within(composer).getByLabelText('当前阶段互动提示')).toHaveClass('text-destructive');
    expect(within(interactionView).queryByRole('region', { name: '人工介入操作' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(productCommentInput()).toBeEnabled();
  });

  it('人工介入操作挂在当前 stage 内，且不使用产物文件名作为说明', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          reviewStageInstanceId: 'approval-stage',
          outputs: [
            {
              artifactId: 'artifact-file',
              kind: 'file',
              name: '新版本分析报告',
              summary: 'bbs_clarification_result_node2_deliverable_764.md',
            },
          ],
        },
      ],
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [productInteraction()],
      canSend: true,
      timeline: productTimeline,
      artifacts: [interactionFileArtifact],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const stageSections = await screen.findAllByRole('region', { name: '需求分析 阶段执行情况' });
    const activeStageSection = stageSections.find((section) =>
      within(section).queryByRole('region', { name: '人工介入操作' }),
    );
    expect(activeStageSection).toBeDefined();
    const actions = within(activeStageSection as HTMLElement).getByRole('region', { name: '人工介入操作' });
    expect(within(actions).getByText('请查看本阶段的执行轨迹与产物后，选择取消、通过或退回修改。')).toBeInTheDocument();
    expect(within(actions).queryByText('bbs_clarification_result_node2_deliverable_764.md')).not.toBeInTheDocument();
  });

  it('Todo 状态尚未同步但最新 current stage 已运行时隐藏旧介入操作并恢复互动', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      rolloutRevision: 2,
      currentStageCode: 'develop',
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          reviewStageInstanceId: 'stale-approval-stage',
        },
        {
          ...productProgress.stages[1],
          status: 'in_progress',
          stageRolloutId: 22,
        },
      ],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).queryByRole('region', { name: '人工介入操作' })).not.toBeInTheDocument();
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();
    expect(productCommentInput()).toBeEnabled();
    expect(screen.getByRole('region', { name: '发起 Product 待办互动' })).toBeInTheDocument();
  });

  it('需求确认使用 reviewing 事实展示确认内容并保留自由互动，不展示普通审核操作', async () => {
    mockedService.loadTodo.mockResolvedValue({
      ...todo,
      pendingActionKind: 'requirement_confirmation',
      stateReason: '需求确认中',
    });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [{ ...productProgress.stages[0], status: 'reviewing' }],
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [productInteraction()],
      canSend: true,
      timeline: {
        ...productTimeline,
        events: [
          ...productTimeline.events,
          {
            eventId: 'timeline-clarification-required',
            todoId: 'todo-1',
            eventType: 'clarification_required',
            occurredAt: '2026-11-27T10:06:00Z',
            title: '确认定价口径',
            stageCode: 'analyze',
            stageName: '需求分析',
            clarificationRef: 'clarification-1',
            clarificationQuestion: '竞品价格是否统一按年付折算？',
            clarificationContext: '需要确认价格比较口径。',
          },
        ],
        sessions: productTimeline.sessions.map((session, index) =>
          index === productTimeline.sessions.length - 1
            ? { ...session, eventIds: [...session.eventIds, 'timeline-clarification-required'] }
            : session,
        ),
      },
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByText('需求确认：竞品价格是否统一按年付折算？')).toBeInTheDocument();
    expect(within(productComposer()).getByText('竞品价格是否统一按年付折算？')).toBeInTheDocument();
    expect(within(productComposer()).getByLabelText('当前阶段互动提示')).toHaveClass('text-warning');
    expect(within(interactionView).queryByRole('region', { name: '人工介入操作' })).not.toBeInTheDocument();
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();
    expect(productCommentInput()).toBeEnabled();
    expect(screen.getByRole('region', { name: '发起 Product 待办互动' })).toBeInTheDocument();
  });

  it('点击通过确认当前 stage 审核通过并刷新 todo 状态', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          reviewStageInstanceId: 'approval-stage',
        },
      ],
    });
    mockedService.completeTodoStageReview.mockResolvedValue({ ...todo, status: 'in_progress' });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '通过' }));

    await waitFor(() =>
      expect(mockedService.completeTodoStageReview).toHaveBeenCalledWith(
        'todo-1',
        'approval-stage',
        expect.any(String),
        { approved: true },
      ),
    );
    await waitFor(() => expect(mockedService.loadTodo).toHaveBeenCalledTimes(2));
  });

  it('人工介入由 todo 状态驱动，reviewing 的当前 stage 仍可通过且不会被历史 pending stage 抢占', async () => {
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      currentStageCode: 'develop',
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          reviewStageInstanceId: 'stale-approval-stage',
        },
        {
          ...productProgress.stages[1],
          status: 'reviewing',
          reviewRequired: true,
          reviewStageInstanceId: 'current-approval-stage',
        },
      ],
    });
    mockedService.completeTodoStageReview.mockResolvedValue({ ...todo, status: 'in_progress' });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const currentStageSection = within(interactionView).getByRole('region', { name: '代码开发 阶段执行情况' });
    const actions = within(currentStageSection).getByRole('region', { name: '人工介入操作' });
    expect(
      within(interactionView)
        .getAllByRole('region', { name: '需求分析 阶段执行情况' })
        .every((section) => !within(section).queryByRole('region', { name: '人工介入操作' })),
    ).toBe(true);
    const approve = within(actions).getByRole('button', { name: '通过' });
    expect(approve).toBeEnabled();
    fireEvent.click(approve);

    await waitFor(() =>
      expect(mockedService.completeTodoStageReview).toHaveBeenCalledWith(
        'todo-1',
        'current-approval-stage',
        expect.any(String),
        { approved: true },
      ),
    );
  });

  it('点击取消调用 todo 取消接口并刷新状态', async () => {
    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '取消' }));

    await waitFor(() => expect(mockedService.cancelTodo).toHaveBeenCalledWith('todo-1', expect.any(String)));
    await waitFor(() => expect(mockedService.loadTodo).toHaveBeenCalledTimes(2));
  });

  it('退回修改展开输入框并按普通互动消息提交', async () => {
    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    expect(within(actions).queryByLabelText('返工原因')).not.toBeInTheDocument();

    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    const reworkInput = within(actions).getByLabelText('返工原因');
    fireEvent.change(reworkInput, { target: { value: ' 请补充价格来源 ' } });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          clientRequestId: expect.any(String),
          message: '请补充价格来源',
        }),
      ),
    );
    expect(mockedService.completeTodoStageReview).not.toHaveBeenCalled();
  });

  it('退回修改提交后立即停用旧操作卡，异步处理中不会重新闪回按钮', async () => {
    mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) =>
      productInteraction({
        interactionId: 'pi-rework',
        clientRequestId: input.clientRequestId,
        requestMessage: input.message,
        deliveryState: 'sending',
        response: undefined,
      }),
    );

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    fireEvent.change(within(actions).getByLabelText('返工原因'), {
      target: { value: '请重新执行代码开发' },
    });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() => expect(within(actions).getByText('退回修改已提交，正在确认执行结果…')).toBeInTheDocument());
    expect(within(actions).queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(within(actions).queryByRole('button', { name: '退回修改' })).not.toBeInTheDocument();
    expect(within(actions).getByText('旧介入操作已停用，请勿重复提交。')).toBeInTheDocument();

    act(() => {
      useTodoStore.setState({ progressLoading: true });
    });

    expect(screen.getByText('退回修改已提交，正在确认执行结果…')).toBeInTheDocument();
    expect(screen.getByText('旧介入操作已停用，请勿重复提交。')).toBeInTheDocument();
    expect(screen.queryByText('正在确认最新执行状态，暂不展示人工操作。')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '退回修改' })).not.toBeInTheDocument();
  });

  it('DO_NOTHING 回复后在该回复下方恢复人工介入操作卡', async () => {
    let submittedClientRequestId = '';
    mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) => {
      const clientRequestId = input.clientRequestId;
      if (!clientRequestId) throw new Error('client request id is required');
      submittedClientRequestId = clientRequestId;
      return productInteraction({
        interactionId: 'pi-do-nothing',
        clientRequestId,
        requestMessage: input.message,
        deliveryState: 'sending',
        response: undefined,
      });
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    fireEvent.change(within(actions).getByLabelText('返工原因'), {
      target: { value: '先测试，不调整当前方案' },
    });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() => expect(submittedClientRequestId).not.toBe(''));
    await screen.findByText('退回修改已提交，正在确认执行结果…');

    act(() => {
      const currentPage = useTodoStore.getState().productInteractionPage;
      if (!currentPage) throw new Error('product interaction page is not loaded');
      useTodoStore.setState({
        productInteractionPage: {
          ...currentPage,
          items: [
            ...currentPage.items,
            productInteraction({
              interactionId: 'pi-do-nothing',
              clientRequestId: submittedClientRequestId,
              requestMessage: '先测试，不调整当前方案',
              deliveryState: 'succeeded',
              response: { type: 'DO_NOTHING', message: '保持当前方案。' },
            }),
          ],
        },
      });
    });

    expect(await within(interactionView).findByText('保持当前方案。')).toBeInTheDocument();
    expect(within(interactionView).queryByText('DO_NOTHING')).not.toBeInTheDocument();
    expect(within(interactionView).getByText('无需调整')).toBeInTheDocument();
    const restoredActions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    expect(within(restoredActions).getByRole('button', { name: '通过' })).toBeEnabled();
    expect(within(restoredActions).getByRole('button', { name: '退回修改' })).toBeEnabled();
    const restoredHint = within(restoredActions).getByText(
      '待办助手已回复：保持当前方案。当前仍在等待人工处理，可继续选择取消、通过或退回修改。',
    );
    expect(restoredHint).toHaveClass('text-destructive');

    const content = interactionView.textContent ?? '';
    expect(content.indexOf('先测试，不调整当前方案')).toBeLessThan(content.indexOf('保持当前方案。'));
    expect(content.indexOf('保持当前方案。')).toBeLessThan(
      content.indexOf('待办助手已回复：保持当前方案。当前仍在等待人工处理，可继续选择取消、通过或退回修改。'),
    );
  });

  it('RE_DO 回复不会因历史 DO_NOTHING 恢复旧人工介入操作卡', async () => {
    let submittedClientRequestId = '';
    mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) => {
      const clientRequestId = input.clientRequestId;
      if (!clientRequestId) throw new Error('client request id is required');
      submittedClientRequestId = clientRequestId;
      return productInteraction({
        interactionId: 'pi-re-do',
        clientRequestId,
        requestMessage: input.message,
        deliveryState: 'sending',
        response: undefined,
      });
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    fireEvent.change(within(actions).getByLabelText('返工原因'), {
      target: { value: '重新执行当前节点' },
    });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() => expect(submittedClientRequestId).not.toBe(''));
    await screen.findByText('退回修改已提交，正在确认执行结果…');

    act(() => {
      const currentPage = useTodoStore.getState().productInteractionPage;
      if (!currentPage) throw new Error('product interaction page is not loaded');
      useTodoStore.setState({
        productInteractionPage: {
          ...currentPage,
          items: [
            productInteraction({
              interactionId: 'pi-historical-do-nothing',
              clientRequestId: 'historical-client-request',
              requestMessage: '历史互动',
              response: { type: 'DO_NOTHING', message: '历史保持当前方案。' },
              createdAt: '2026-11-27T09:59:00Z',
            }),
            ...currentPage.items,
            productInteraction({
              interactionId: 'pi-re-do',
              clientRequestId: submittedClientRequestId,
              requestMessage: '重新执行当前节点',
              deliveryState: 'succeeded',
              response: { type: 'RE_DO', message: '重新执行。' },
            }),
          ],
        },
      });
    });

    expect(await within(interactionView).findByText('重新执行。')).toBeInTheDocument();
    expect(within(interactionView).queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(within(interactionView).queryByRole('button', { name: '退回修改' })).not.toBeInTheDocument();
    expect(
      within(interactionView).queryByText('待办助手已回复：保持当前方案。当前仍在等待人工处理，可继续选择取消、通过或退回修改。'),
    ).not.toBeInTheDocument();
  });

  it('单节点人工介入标识补全后仍停用已提交退回修改的旧操作卡', async () => {
    const initialProgress: TodoProgress = {
      ...productProgress,
      rolloutRevision: 3,
      stages: [
        {
          ...productProgress.stages[0],
          status: 'pending_action',
          reviewRequired: true,
          stageRolloutId: undefined,
          reviewStageInstanceId: 'approval-stage',
        },
      ],
    };
    mockedService.loadTodoProgress.mockResolvedValue(initialProgress);
    mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) =>
      productInteraction({
        interactionId: 'pi-single-stage-rework',
        clientRequestId: input.clientRequestId,
        requestMessage: input.message,
        deliveryState: 'sending',
        response: undefined,
      }),
    );

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    fireEvent.change(within(actions).getByLabelText('返工原因'), {
      target: { value: '请重新执行唯一节点' },
    });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() => expect(within(actions).getByText('退回修改已提交，正在确认执行结果…')).toBeInTheDocument());

    act(() => {
      useTodoStore.setState({
        progress: {
          ...initialProgress,
          stages: [
            {
              ...initialProgress.stages[0],
              stageRolloutId: 21,
              reviewStageInstanceId: 'approval-stage',
            },
          ],
        },
      });
    });

    expect(screen.getByText('退回修改已提交，正在确认执行结果…')).toBeInTheDocument();
    expect(screen.getByText('旧介入操作已停用，请勿重复提交。')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '退回修改' })).not.toBeInTheDocument();

    act(() => {
      useTodoStore.setState({
        progress: {
          ...initialProgress,
          rolloutRevision: 4,
          stages: [
            {
              ...initialProgress.stages[0],
              stageRolloutId: 22,
              reviewStageInstanceId: 'approval-stage',
            },
          ],
        },
      });
    });

    await waitFor(() => expect(screen.getByRole('button', { name: '通过' })).toBeEnabled());
    expect(screen.getByRole('button', { name: '退回修改' })).toBeEnabled();
  });

  it('退回修改提交失败时恢复操作卡并保留原输入', async () => {
    mockedService.addTodoProductInteraction.mockRejectedValue(new Error('network timeout'));

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const actions = within(interactionView).getByRole('region', { name: '人工介入操作' });
    fireEvent.click(within(actions).getByRole('button', { name: '退回修改' }));
    fireEvent.change(within(actions).getByLabelText('返工原因'), {
      target: { value: '请保留这段返工说明' },
    });
    fireEvent.click(within(actions).getByRole('button', { name: '提交退回' }));

    await waitFor(() => expect(within(actions).getByText('退回修改提交失败，已保留填写内容，请重试。')).toBeInTheDocument());
    expect(within(actions).getByLabelText('返工原因')).toHaveValue('请保留这段返工说明');
    expect(within(actions).getByRole('button', { name: '通过' })).toBeEnabled();
    expect(within(actions).getByRole('button', { name: '退回修改' })).toBeEnabled();
  });

  it('人工介入操作后 todo 恢复普通执行态时自动恢复自由回复框', async () => {
    let status: 'pending_action' | 'in_progress' = 'pending_action';
    mockedService.loadTodo.mockImplementation(async () => ({ ...todo, status }));
    mockedService.completeTodoStageReview.mockResolvedValue({ ...todo, status: 'in_progress' });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByRole('region', { name: '人工介入操作' })).toBeInTheDocument();

    status = 'in_progress';
    fireEvent.click(
      within(within(interactionView).getByRole('region', { name: '人工介入操作' })).getByRole('button', {
        name: '通过',
      }),
    );

    await waitFor(() => expect(productCommentInput()).toBeEnabled());
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();
    expect(within(interactionView).queryByRole('region', { name: '人工介入操作' })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: '发起 Product 待办互动' })).toBeInTheDocument();
  });

  it('普通执行态发送互动时展示发送中状态', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    let resolveInteraction: ((interaction: TodoProductInteraction) => void) | undefined;
    mockedService.addTodoProductInteraction.mockImplementation(
      () =>
        new Promise<TodoProductInteraction>((resolve) => {
          resolveInteraction = resolve;
        }),
    );

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    fireEvent.change(productCommentInput(), {
      target: { value: '补充一个问题' },
    });
    fireEvent.click(within(productComposer()).getByRole('button', { name: '发送评论' }));

    await waitFor(() => expect(useTodoStore.getState().mutationLoading).toBe(true));
    expect(within(interactionView).getByText('发送中')).toBeInTheDocument();

    resolveInteraction?.(productInteraction({ interactionId: 'pi-2' }));
    await waitFor(() => expect(useTodoStore.getState().mutationLoading).toBe(false));
  });

  it('Product 进度按小队节点名称展示完整节点骨架', async () => {
    render(<TodoDetailPage />);
    const progressView = await screen.findByRole('region', { name: '执行阶段进度' });

    expect(within(progressView).getByText('需求分析')).toBeInTheDocument();
    expect(within(progressView).getByText('已完成需求澄清')).toBeInTheDocument();
    expect(within(progressView).getByText('代码开发')).toBeInTheDocument();
    expect(within(progressView).getByText('当前阶段')).toBeInTheDocument();
  });

  it('Product Bot 阶段在新页面打开对应历史会话', async () => {
    render(<TodoDetailPage />);
    const progressView = await screen.findByRole('region', { name: '执行阶段进度' });

    const link = within(progressView).getByRole('link', { name: '查看会话' });

    expect(link).toHaveAttribute('href', '/workspace/chat?bot=bot-1%3Aactual-owner-id&session=session-1');
    expect(link).toHaveAttribute('target', '_blank');
    expect(mockedHistory.push).not.toHaveBeenCalled();
  });

  it('Human 阶段和缺失 owner 的 Bot 阶段不展示会话入口', async () => {
    mockedService.loadTodoBots.mockResolvedValue([]);
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      stages: [{ ...productProgress.stages[0], kind: 'human' }, productProgress.stages[1]],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('region', { name: '执行阶段进度' });

    expect(screen.queryByRole('link', { name: '查看会话' })).not.toBeInTheDocument();
    expect(mockedHistory.push).not.toHaveBeenCalled();
  });

  it('Product 未人工介入时也展示待办助手历史且不暴露小队名', async () => {
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [],
      canSend: true,
      timeline: {
        ...productTimeline,
        sessions: [productTimeline.sessions[0]],
      },
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    await waitFor(() => expect(within(interactionView).getByText('进度：已完成需求澄清')).toBeInTheDocument());
    expect(within(interactionView).getAllByText('待办助手').length).toBeGreaterThan(0);
    expect(within(interactionView).queryByText('数据分析助手')).not.toBeInTheDocument();
    expect(within(interactionView).getByText('开始需求分析')).toBeInTheDocument();
  });

  it('Product 互动按 rollout 版本归档历史和人工产出', async () => {
    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).queryByText('产出产物「旧版本分析报告」')).not.toBeInTheDocument();
    expect(within(interactionView).getByText('产出产物「新版本分析报告」')).toBeInTheDocument();

    const executionButtons = within(interactionView).getAllByRole('button', {
      name: /阶段执行详情/,
    });
    expect(executionButtons).toHaveLength(2);
    expect(executionButtons[0]).toHaveAttribute('aria-expanded', 'false');
    expect(executionButtons[1]).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(executionButtons[0]);
    const oldArtifact = within(interactionView).getByText('产出产物「旧版本分析报告」');
    const oldExecution = oldArtifact.closest('section') as HTMLElement;
    expect(within(oldExecution).queryByText('产出产物「新版本分析报告」')).not.toBeInTheDocument();

    const newArtifact = within(interactionView).getByText('产出产物「新版本分析报告」');
    const newExecution = newArtifact.closest('section') as HTMLElement;
    expect(within(newExecution).queryByText('产出产物「旧版本分析报告」')).not.toBeInTheDocument();
  });

  it('Product 历史文件产物展示预览和下载操作', async () => {
    const createObjectURL = jest.fn(() => 'blob:product-interaction');
    const revokeObjectURL = jest.fn();
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
    const clickSpy = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);

    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [productInteraction()],
      canSend: true,
      timeline: productTimeline,
      artifacts: [interactionFileArtifact],
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByText('新版本分析报告')).toBeInTheDocument();
    expect(within(interactionView).getByRole('button', { name: '预览' })).toBeInTheDocument();
    const downloadButton = within(interactionView).getByRole('button', { name: '下载' });
    expect(downloadButton).toBeInTheDocument();

    fireEvent.click(downloadButton);
    await waitFor(() =>
      expect(mockedService.downloadTodoArtifactContent).toHaveBeenCalledWith('todo-1', 'artifact-file', 'attachment'),
    );
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(clickSpy).toHaveBeenCalled();
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:product-interaction');
    clickSpy.mockRestore();
  });

  it('Product 待办展示平台互动并提交到 Product 互动接口', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByText('请补充价格来源')).toBeInTheDocument();
    expect(within(interactionView).getByText('已接受补充要求，正在重做。')).toBeInTheDocument();
    expect(within(interactionView).getByText('重新执行')).toBeInTheDocument();

    fireEvent.change(productCommentInput(), {
      target: { value: ' 补充价格来源 ' },
    });
    fireEvent.click(within(productComposer()).getByRole('button', { name: '发送评论' }));
    expect(productCommentInput()).toHaveValue('');
    expect(within(interactionView).getByText('发送中')).toBeInTheDocument();

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          clientRequestId: expect.any(String),
          message: '补充价格来源',
        }),
      ),
    );
    expect(mockedService.addTodoInteraction).not.toHaveBeenCalled();
  });

  it('gate_failure 系统互动不会成为 Product 回复目标', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [
        productInteraction(),
        productInteraction({
          interactionId: 'gate_failure:todo_d057a95dc2a94cda90c5b1a3569af8df:305',
          kind: 'gate_failure',
          actorId: 'todo_assistant',
          actorName: '待办助手',
          requestMessage: 'gate_failure_not_replanned',
          deliveryState: 'succeeded',
          response: undefined,
          targetInteractionId: undefined,
          createdAt: '2026-11-27T10:01:00Z',
          updatedAt: '2026-11-27T10:01:00Z',
        }),
      ],
      canSend: true,
      timeline: productTimeline,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    await screen.findByRole('region', { name: 'Product 待办互动' });
    fireEvent.change(productCommentInput(), {
      target: { value: '回复人工消息' },
    });
    fireEvent.click(within(productComposer()).getByRole('button', { name: '发送评论' }));

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          message: '回复人工消息',
        }),
      ),
    );
  });

  it('还没有 human 介入时待办助手会话可以发起第一条评论', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [],
      canSend: true,
      timeline: assistantOnlyTimeline,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    await screen.findByRole('region', { name: 'Product 待办互动' });
    const reply = productCommentInput();
    expect(reply).toBeEnabled();
    fireEvent.change(reply, { target: { value: ' 当前做到哪一步了 ' } });
    fireEvent.click(within(productComposer()).getByRole('button', { name: '发送评论' }));

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          clientRequestId: expect.any(String),
          message: '当前做到哪一步了',
        }),
      ),
    );
  });

  it('待办助手会话可以收起并再次展开', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [],
      canSend: true,
      timeline: assistantOnlyTimeline,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    const collapseButton = within(interactionView).getByRole('button', {
      name: '收起待办助手会话',
    });
    expect(collapseButton).toHaveAttribute('aria-expanded', 'true');

    fireEvent.click(collapseButton);
    const expandButton = await within(interactionView).findByRole('button', {
      name: '展开待办助手会话',
    });
    expect(expandButton).toHaveAttribute('aria-expanded', 'false');
    expect(within(interactionView).queryByText('进度：已完成需求澄清')).not.toBeInTheDocument();
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();

    fireEvent.click(expandButton);
    expect(within(interactionView).getByText('进度：已完成需求澄清')).toBeInTheDocument();
    expect(within(interactionView).queryByLabelText('继续当前互动')).not.toBeInTheDocument();
    expect(productCommentInput()).toBeEnabled();
  });

  it('最外层评论会发起新的 Product 互动会话', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const composer = screen.getByRole('region', { name: '发起 Product 待办互动' });
    fireEvent.change(within(composer).getByLabelText('评论，与待办助手对话'), {
      target: { value: ' 新开一个验收问题 ' },
    });
    fireEvent.click(within(composer).getByRole('button', { name: '发送评论' }));

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          clientRequestId: expect.any(String),
          message: '新开一个验收问题',
        }),
      ),
    );
  });

  it('平台未返回前显示停止入口并禁止继续发送', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [
        productInteraction({
          interactionId: 'pi-blocking',
          deliveryState: 'delivery_unknown',
          response: undefined,
        }),
      ],
      canSend: false,
      blockingInteractionId: 'pi-blocking',
      timeline: productTimeline,
    });
    mockedService.stopTodoProductInteraction.mockResolvedValue(
      productInteraction({ interactionId: 'pi-blocking', deliveryState: 'cancel_requested' }),
    );
    useTodoStore.setState({ mutationLoading: true });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByText('结果确认中')).toBeInTheDocument();
    expect(within(interactionView).getByText('待办助手正在处理，返回前暂不能继续发送。')).toBeInTheDocument();
    expect(productCommentInput()).toBeDisabled();
    expect(screen.getByLabelText('评论，与待办助手对话')).toBeDisabled();

    const stopButton = within(interactionView).getByRole('button', { name: '终止' });
    expect(stopButton).toBeEnabled();
    fireEvent.click(stopButton);
    await waitFor(() => expect(mockedService.stopTodoProductInteraction).toHaveBeenCalledWith('todo-1', 'pi-blocking'));
  });

  it('未获取取消权限时仍展示执行状态，但不展示终止入口', async () => {
    mockedService.loadTodo.mockResolvedValue({
      ...todo,
      status: 'in_progress',
      canCancel: false,
    });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
    });
    mockedService.loadTodoProductInteractionPage.mockResolvedValue({
      items: [
        productInteraction({
          interactionId: 'pi-blocking',
          deliveryState: 'delivery_unknown',
          response: undefined,
        }),
      ],
      canSend: false,
      blockingInteractionId: 'pi-blocking',
      timeline: productTimeline,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });
    expect(within(interactionView).getByText('执行中')).toBeInTheDocument();
    expect(within(interactionView).queryByRole('button', { name: '终止' })).not.toBeInTheDocument();
    expect(within(interactionView).getByText('请补充价格来源')).toBeInTheDocument();
  });

  it('Product 待办进行中仍允许继续互动', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
      currentStageCode: 'develop',
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    fireEvent.click(screen.getByRole('tab', { name: '互动' }));

    const composer = screen.getByRole('region', { name: '发起 Product 待办互动' });
    expect(within(composer).getByLabelText('评论，与待办助手对话')).toBeEnabled();

    fireEvent.change(within(composer).getByLabelText('评论，与待办助手对话'), {
      target: { value: '当前进展如何？' },
    });
    fireEvent.click(within(composer).getByRole('button', { name: '发送评论' }));

    await waitFor(() =>
      expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
        'todo-1',
        expect.objectContaining({
          clientRequestId: expect.any(String),
          message: '当前进展如何？',
        }),
      ),
    );
  });

  it('进入普通互动时定位外层评论框并高亮 5 秒', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
      currentStageCode: 'develop',
      stages: productProgress.stages.map((stage) =>
        stage.code === 'develop' ? { ...stage, status: 'in_progress' } : stage,
      ),
    });
    const scrollIntoView = jest.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollIntoView,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    jest.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole('tab', { name: '互动' }));

      const composer = productComposer();
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'center' });
      expect(productCommentInput()).toHaveFocus();
      expect(composer).toHaveClass('ring-2');

      act(() => jest.advanceTimersByTime(5_000));
      expect(composer).not.toHaveClass('ring-2');
    } finally {
      jest.useRealTimers();
    }
  });

  it('进入人工介入互动时定位操作卡并高亮 5 秒', async () => {
    const scrollIntoView = jest.fn();
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value: scrollIntoView,
    });

    render(<TodoDetailPage />);
    await screen.findByRole('heading', { name: 'Q3 竞品分析' });
    jest.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole('tab', { name: '互动' }));

      const actions = screen.getByRole('region', { name: '人工介入操作' });
      expect(scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'center' });
      expect(actions).toHaveClass('ring-2');
      expect(screen.queryByRole('region', { name: '发起 Product 待办互动' })).not.toBeInTheDocument();

      act(() => jest.advanceTimersByTime(5_000));
      expect(actions).not.toHaveClass('ring-2');
    } finally {
      jest.useRealTimers();
    }
  });

  it('通知深链首次进入互动时展示真实加载与空状态，不伪造待办助手消息', async () => {
    let resolveProductInteractions: ((page: TodoProductInteractionPage) => void) | undefined;
    mockedService.loadTodo.mockResolvedValue({ ...todo, status: 'in_progress' });
    mockedService.loadTodoProgress.mockResolvedValue({
      ...productProgress,
      status: 'in_progress',
      stages: productProgress.stages.map((stage) =>
        stage.code === productProgress.currentStageCode ? { ...stage, status: 'in_progress' } : stage,
      ),
    });
    mockedService.loadTodoProductInteractionPage.mockImplementation(
      () =>
        new Promise<TodoProductInteractionPage>((resolve) => {
          resolveProductInteractions = resolve;
        }),
    );
    (globalThis as { __todoFocusQuery?: string }).__todoFocusQuery = '?focus=interaction';

    try {
      render(<TodoDetailPage />);
      const interactionView = await screen.findByRole('region', { name: 'Product 待办互动' });

      expect(within(interactionView).getByText('正在加载互动记录…')).toBeInTheDocument();
      expect(within(interactionView).queryByText('已收到当前任务，开始处理。')).not.toBeInTheDocument();

      await act(async () => {
        resolveProductInteractions?.({
          items: [],
          canSend: true,
          timeline: { events: [], sessions: [] },
        });
      });

      expect(
        await within(interactionView).findByText('暂无互动记录，任务执行动态将在这里展示。'),
      ).toBeInTheDocument();
      expect(within(interactionView).queryByText('已收到当前任务，开始处理。')).not.toBeInTheDocument();
    } finally {
      (globalThis as { __todoFocusQuery?: string }).__todoFocusQuery = undefined;
    }
  });

  it('通知深链打开时直接进入互动视图', async () => {
    (globalThis as { __todoFocusQuery?: string }).__todoFocusQuery = '?focus=interaction';
    try {
      render(<TodoDetailPage />);
      expect(await screen.findByRole('region', { name: 'Product 待办互动' })).toBeInTheDocument();
    } finally {
      (globalThis as { __todoFocusQuery?: string }).__todoFocusQuery = undefined;
    }
  });
});
