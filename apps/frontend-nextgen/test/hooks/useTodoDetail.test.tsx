/** @jest-environment jsdom */
import type {
  TodoArtifact,
  TodoEvent,
  TodoProductInteraction,
  TodoProductInteractionPage,
  TodoProgress,
  TodoRecord,
} from '@/domain/todos/models';
import { useTodoDetail } from '@/hooks/useTodoDetail';
import * as todoService from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/todos/todoService');
jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

const mockedService = jest.mocked(todoService);

const runningTodo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: '编写方案',
  description: '补齐实施方案',
  botId: 'bot-1',
  botName: '写作助手',
  status: 'in_progress',
  collabContextId: 'ctx-1',
  createdAt: '2026-11-10T01:00:00Z',
  updatedAt: '2026-11-10T02:00:00Z',
};

const awaitingAcceptanceTodo: TodoRecord = { ...runningTodo, status: 'pending_action' };
const pendingDispatchTodo: TodoRecord = { ...runningTodo, status: 'not_started', collabContextId: undefined };

const todoProgress: TodoProgress = {
  todoId: 'todo-1',
  status: 'in_progress',
  runtimeKind: 'product_collet',
  runtimeUnavailable: false,
  currentStageCode: 'analyze',
  rolloutRevision: 3,
  stopped: false,
  stages: [
    {
      stageInstanceId: 'stage-1',
      code: 'analyze',
      name: '需求分析',
      order: 1,
      kind: 'bot',
      status: 'in_progress',
      ownerUserId: 'human-1',
      ownerUserName: 'Human One',
      executorSubjectId: 'bot-1',
      executorSubjectName: 'Coding Bot',
      summary: '正在分析需求',
      currentStep: '形成需求理解',
      steps: [
        {
          stepId: 'message-1',
          name: '形成需求理解',
          detail: '形成需求理解',
        },
      ],
      outputs: [{ artifactId: 'artifact-1', kind: 'text', name: '需求理解', summary: '已形成需求理解' }],
      attemptCount: 2,
      detailsLoaded: true,
      messagesComplete: false,
      ignoredMessageCount: 1,
      reviewRequired: false,
      updatedAt: '2026-11-10T02:00:00Z',
    },
  ],
};

const productTimeline: TodoProductInteractionPage['timeline'] = {
  sessions: [],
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
      stageCode: 'analysis',
      stageName: '需求分析',
      description: '已完成需求澄清',
    },
    {
      eventId: 'timeline-progress-1',
      todoId: 'todo-1',
      eventType: 'progress',
      occurredAt: '2026-11-27T09:56:00Z',
      title: '已完成需求澄清',
      stageCode: 'analysis',
      stageName: '需求分析',
    },
  ],
};

function createDeferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((promiseResolve) => {
    resolve = promiseResolve;
  });
  return { promise, resolve };
}

function event(eventSeq: number, overrides: Partial<TodoEvent> = {}): TodoEvent {
  return {
    eventId: `event-${eventSeq}`,
    eventSeq,
    eventType: 'execution.status',
    actorId: 'bot-1',
    actorType: 'bot',
    content: `事件 ${eventSeq}`,
    executionId: 'execution-1',
    contextVersion: 1,
    status: 'in_progress',
    createdAt: `2026-11-10T02:0${eventSeq}:00Z`,
    artifacts: [],
    payload: {},
    ...overrides,
  };
}

afterEach(() => {
  jest.useRealTimers();
});

beforeEach(() => {
  jest.clearAllMocks();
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
    listLoading: false,
    detailLoading: false,
    eventsLoading: false,
    mutationLoading: false,
    listError: null,
    detailError: null,
    eventsError: null,
  });
  mockedService.loadTodo.mockResolvedValue(awaitingAcceptanceTodo);
  mockedService.loadTodoInteractions.mockResolvedValue([]);
  mockedService.loadTodoEvents.mockResolvedValue([]);
  mockedService.loadTodoArtifacts.mockResolvedValue([]);
  mockedService.loadTodoProgress.mockResolvedValue(todoProgress);
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [],
    canSend: true,
    timeline: productTimeline,
  });
  mockedService.loadTodoMentionBots.mockResolvedValue([]);
});

test('切换待办时立即清理旧详情，避免先渲染上一个待办', async () => {
  const firstTodo: TodoRecord = { ...runningTodo, todoId: 'todo-1', title: '第一个待办' };
  const secondTodo: TodoRecord = { ...runningTodo, todoId: 'todo-2', title: '第二个待办' };
  const firstArtifact: TodoArtifact = {
    artifactId: 'artifact-1',
    todoId: 'todo-1',
    executionId: 'execution-1',
    artifactName: '第一个产物',
    kind: 'text',
    content: { text: '第一个待办的产物', isFinalArtifact: true },
    createdAt: '2026-11-10T01:30:00Z',
  };
  mockedService.loadTodo.mockResolvedValueOnce(firstTodo);
  mockedService.loadTodoInteractions.mockResolvedValueOnce([event(1)]);
  mockedService.loadTodoEvents.mockResolvedValueOnce([event(1)]);
  mockedService.loadTodoArtifacts.mockResolvedValueOnce([firstArtifact]);

  const { result, rerender } = renderHook((todoId) => useTodoDetail(todoId), {
    initialProps: 'todo-1',
  });
  await waitFor(() => {
    expect(result.current.selectedTodo).toEqual(firstTodo);
    expect(result.current.interactions).toHaveLength(1);
    expect(result.current.events).toHaveLength(1);
    expect(result.current.artifacts).toEqual([firstArtifact]);
  });

  const secondDetail = createDeferred<TodoRecord>();
  const secondInteractions = createDeferred<TodoEvent[]>();
  const secondEvents = createDeferred<TodoEvent[]>();
  const secondArtifacts = createDeferred<TodoArtifact[]>();
  mockedService.loadTodo.mockResolvedValueOnce(secondDetail.promise);
  mockedService.loadTodoInteractions.mockResolvedValueOnce(secondInteractions.promise);
  mockedService.loadTodoEvents.mockResolvedValueOnce(secondEvents.promise);
  mockedService.loadTodoArtifacts.mockResolvedValueOnce(secondArtifacts.promise);

  rerender('todo-2');

  expect(result.current.selectedTodo).toBeNull();
  expect(result.current.interactions).toEqual([]);
  expect(result.current.events).toEqual([]);
  expect(result.current.artifacts).toEqual([]);
  expect(result.current.loading).toBe(true);

  await act(async () => {
    secondDetail.resolve(secondTodo);
    secondInteractions.resolve([event(2, { eventId: 'event-2' })]);
    secondEvents.resolve([event(2, { eventId: 'event-2' })]);
    secondArtifacts.resolve([
      {
        ...firstArtifact,
        artifactId: 'artifact-2',
        todoId: 'todo-2',
        artifactName: '第二个产物',
        content: { text: '第二个待办的产物', isFinalArtifact: true },
      },
    ]);
    await Promise.all([
      secondDetail.promise,
      secondInteractions.promise,
      secondEvents.promise,
      secondArtifacts.promise,
    ]);
  });

  expect(result.current.selectedTodo).toEqual(secondTodo);
  expect(result.current.loading).toBe(false);
  expect(result.current.artifacts[0]?.artifactId).toBe('artifact-2');
  expect(mockedService.loadTodo).toHaveBeenLastCalledWith('todo-2');
});

test('执行进度接口失败不阻断待办详情和事件加载', async () => {
  mockedService.loadTodoProgress.mockRejectedValueOnce(new Error('进度服务暂不可用'));

  const { result } = renderHook(() => useTodoDetail('todo-1'));

  await waitFor(() => expect(result.current.selectedTodo).toEqual(awaitingAcceptanceTodo));
  await waitFor(() => expect(result.current.progressLoading).toBe(false));

  expect(result.current.progress).toBeNull();
  expect(result.current.progressError).toBe('进度服务暂不可用');
  expect(result.current.error).toBeNull();
  expect(result.current.events).toEqual([]);
});

test('待自动处理待办不请求未就绪的 Product 互动', async () => {
  mockedService.loadTodo.mockResolvedValue(pendingDispatchTodo);
  mockedService.loadTodoProgress.mockResolvedValue({
    ...todoProgress,
    status: 'not_started',
    runtimeKind: 'product_runtime_pending',
  });
  mockedService.loadTodoProductInteractionPage.mockRejectedValueOnce(new Error('Todo product runtime is not ready'));

  const { result } = renderHook(() => useTodoDetail('todo-1'));

  await waitFor(() => expect(result.current.selectedTodo).toEqual(pendingDispatchTodo));
  await waitFor(() => expect(result.current.progressLoading).toBe(false));

  expect(result.current.progress?.runtimeKind).toBe('product_runtime_pending');
  expect(mockedService.loadTodoProductInteractionPage).not.toHaveBeenCalled();
  expect(result.current.productInteractionError).toBeNull();
});

test('B 事件接口失败时不阻断 A 的详情和互动加载', async () => {
  mockedService.loadTodoEvents.mockRejectedValue(new Error('事件服务暂不可用'));

  const { result } = renderHook(() => useTodoDetail('todo-1'));

  await waitFor(() => expect(result.current.selectedTodo).toEqual(awaitingAcceptanceTodo));
  await waitFor(() => expect(result.current.eventsLoading).toBe(false));

  expect(result.current.loading).toBe(false);
  expect(result.current.error).toBeNull();
  expect(result.current.interactions).toEqual([]);
  expect(result.current.events).toEqual([]);
  expect(result.current.eventsError).toBe('事件服务暂不可用');
});

test('事件时序可独立重试且按 eventSeq 排序', async () => {
  mockedService.loadTodoEvents
    .mockRejectedValueOnce(new Error('事件服务暂不可用'))
    .mockResolvedValueOnce([event(2), event(1)]);

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.eventsError).toBe('事件服务暂不可用'));

  await act(async () => {
    await result.current.refreshEvents();
  });

  expect(result.current.eventsError).toBeNull();
  expect(result.current.events.map((item) => item.eventSeq)).toEqual([1, 2]);
});

test('待处理互动保留稳定回复和结构化 mention，只修剪 message', async () => {
  mockedService.loadTodo.mockResolvedValue(awaitingAcceptanceTodo);
  mockedService.addTodoInteraction.mockResolvedValue(event(3, { eventType: 'user_interaction.posted' }));

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.selectedTodo).toEqual(awaitingAcceptanceTodo));

  await act(async () => {
    expect(
      await result.current.interact({
        message: ' @复核助手 补充回滚方案 ',
        replyToEventId: 'event-2',
        mentions: [{ actorType: 'bot', actorId: 'bot-review' }],
      }),
    ).toBe(true);
  });

  expect(mockedService.addTodoInteraction).toHaveBeenCalledWith(
    'todo-1',
    expect.objectContaining({
      message: '@复核助手 补充回滚方案',
      replyToEventId: 'event-2',
      mentions: [{ actorType: 'bot', actorId: 'bot-review' }],
    }),
  );
  expect(mockedService.startTodoRun).not.toHaveBeenCalled();
});

test('空间 Bot 候选加载失败不阻断待办详情和互动历史', async () => {
  mockedService.loadTodoInteractions.mockResolvedValue([event(1)]);
  mockedService.loadTodoMentionBots.mockRejectedValue(new Error('Bot 目录暂不可用'));

  const { result } = renderHook(() => useTodoDetail('todo-1'));

  await waitFor(() => expect(result.current.selectedTodo).toEqual(awaitingAcceptanceTodo));
  await waitFor(() => expect(result.current.mentionBotsLoading).toBe(false));

  expect(mockedService.loadTodoMentionBots).toHaveBeenCalledWith(10);
  expect(result.current.interactions).toHaveLength(1);
  expect(result.current.mentionBots).toEqual([]);
  expect(result.current.mentionBotsError).toBe('Bot 目录暂不可用');
  expect(result.current.error).toBeNull();
});

test('拒绝验收提交稳定决策与问题目标，不再调用 Run 接口', async () => {
  mockedService.acceptTodo.mockResolvedValue(awaitingAcceptanceTodo);

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.selectedTodo).toEqual(awaitingAcceptanceTodo));

  await act(async () => {
    expect(
      await result.current.accept({
        decisionId: 'decision-1',
        verdict: 'rejected',
        message: ' 请修改 ',
        targets: [{ kind: 'event', id: 'event-3', floor: 3 }],
      }),
    ).toBe(true);
  });

  expect(mockedService.acceptTodo).toHaveBeenCalledWith('todo-1', {
    decisionId: 'decision-1',
    verdict: 'rejected',
    message: '请修改',
    targets: [{ kind: 'event', id: 'event-3', floor: 3 }],
  });
  expect(mockedService.startTodoRun).not.toHaveBeenCalled();
});

test('待处理 Todo 不暴露普通用户 Run 操作', async () => {
  mockedService.loadTodo.mockResolvedValue(pendingDispatchTodo);

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.selectedTodo).toEqual(pendingDispatchTodo));

  expect('run' in result.current).toBe(false);
  expect(mockedService.startTodoRun).not.toHaveBeenCalled();
});

test('执行中详情打开期间轮询刷新 Todo 和事件', async () => {
  jest.useFakeTimers();
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoEvents.mockResolvedValue([event(1)]);
  useTodoStore.setState({ selectedTodo: runningTodo });

  const { result, unmount } = renderHook(() => useTodoDetail('todo-1'));
  await act(async () => {
    await Promise.resolve();
  });
  expect(result.current.loading).toBe(false);

  await act(async () => {
    jest.advanceTimersByTime(5100);
  });

  expect(mockedService.loadTodo.mock.calls.length).toBeGreaterThanOrEqual(2);
  expect(mockedService.loadTodoEvents.mock.calls.length).toBeGreaterThanOrEqual(2);
  unmount();
  jest.useRealTimers();
});

test('执行中自动轮询不会叠加未完成的进度请求', async () => {
  jest.useFakeTimers();
  const progressDeferred = createDeferred<TodoProgress>();
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoProgress.mockReturnValue(progressDeferred.promise);
  useTodoStore.setState({ selectedTodo: runningTodo });

  const { unmount } = renderHook(() => useTodoDetail('todo-1'));
  await act(async () => {
    await Promise.resolve();
  });
  expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(1);

  await act(async () => {
    jest.advanceTimersByTime(10_100);
    await Promise.resolve();
  });
  expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(1);

  await act(async () => {
    progressDeferred.resolve(todoProgress);
    await Promise.resolve();
  });
  await act(async () => {
    jest.advanceTimersByTime(5_100);
    await Promise.resolve();
  });
  expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(2);
  unmount();
});

test('过期进度响应不会触发 Product 互动刷新', async () => {
  const firstProgress = createDeferred<TodoProgress>();
  const latestProgress = createDeferred<TodoProgress>();
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoProgress.mockReturnValueOnce(firstProgress.promise).mockReturnValueOnce(latestProgress.promise);
  useTodoStore.setState({ selectedTodo: runningTodo });

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(1));

  let latestRequest!: Promise<void>;
  act(() => {
    latestRequest = result.current.refreshProgress('analyze');
  });
  expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(2);

  await act(async () => {
    firstProgress.resolve(todoProgress);
    await Promise.resolve();
  });
  expect(mockedService.loadTodoProductInteractionPage).not.toHaveBeenCalled();

  await act(async () => {
    latestProgress.resolve(todoProgress);
    await latestRequest;
  });
  expect(mockedService.loadTodoProductInteractionPage).toHaveBeenCalledTimes(1);
});

test('加载历史子步骤和自动刷新不会互相覆盖已加载详情', async () => {
  const currentStage = {
    ...todoProgress.stages[0],
    code: 'stage-current',
    name: '代码开发',
    stageRolloutId: 101,
    detailsLoaded: true,
    steps: [
      {
        stepId: 'step-current',
        name: '正在编写代码',
        status: 'in_progress' as const,
        detail: '',
      },
    ],
  };
  const historicalStage = {
    ...todoProgress.stages[0],
    code: 'stage-history',
    name: '需求分析',
    status: 'completed' as const,
    stageRolloutId: 100,
    currentStep: undefined,
    detailsLoaded: false,
    steps: [],
  };
  const initialProgress: TodoProgress = {
    ...todoProgress,
    currentStageCode: 'stage-current',
    stages: [historicalStage, currentStage],
  };
  const expandedHistory: TodoProgress = {
    ...initialProgress,
    stages: [
      {
        ...historicalStage,
        detailsLoaded: true,
        summary: '需求分析已完成',
        steps: [
          {
            stepId: 'step-history',
            name: '完成需求分析',
            detail: '',
          },
        ],
      },
      { ...currentStage, detailsLoaded: false, steps: [], currentStep: undefined },
    ],
  };
  const polledCurrent: TodoProgress = {
    ...initialProgress,
    stages: [
      historicalStage,
      {
        ...currentStage,
        currentStep: '正在运行测试',
      },
    ],
  };
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoProgress
    .mockResolvedValueOnce(initialProgress)
    .mockResolvedValueOnce(expandedHistory)
    .mockResolvedValueOnce(polledCurrent);

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.progress).toEqual(initialProgress));

  await act(async () => {
    await result.current.refreshProgress('stage-history');
  });
  expect(result.current.progress?.stages[0].steps[0]?.stepId).toBe('step-history');
  expect(result.current.progress?.stages[1].steps[0]?.stepId).toBe('step-current');

  await act(async () => {
    await result.current.refreshProgress();
  });
  expect(result.current.progress?.stages[0].steps[0]?.stepId).toBe('step-history');
  expect(result.current.progress?.stages[1].currentStep).toBe('正在运行测试');
});

function productInteraction(overrides: Partial<TodoProductInteraction> = {}): TodoProductInteraction {
  return {
    interactionId: 'pi-1',
    todoId: 'todo-1',
    kind: 'human_message',
    actorId: '149844',
    actorName: 'Human One',
    requestMessage: '请补充价格来源',
    deliveryState: 'succeeded',
    productColletId: 1,
    colletRolloutId: 10,
    expectedRevision: 3,
    response: { type: 'RE_DO', message: '已接受处理要求。' },
    createdAt: '2026-11-27T10:00:00Z',
    updatedAt: '2026-11-27T10:00:01Z',
    ...overrides,
  };
}

test('Product 互动已返回时不等待进度接口即可识别运行时', async () => {
  const progressDeferred = createDeferred<TodoProgress>();
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoProgress.mockReturnValue(progressDeferred.promise);
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
  useTodoStore.setState({ selectedTodo: runningTodo });

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(1));

  await act(async () => {
    await result.current.refreshProductInteractions();
  });

  expect(result.current.progress).toBeNull();
  expect(result.current.productInteractionPage?.items).toHaveLength(1);
  expect(result.current.isProductInteractionRuntime).toBe(true);
});

test('Product 待办消息发送后立即显示本地发送中消息', async () => {
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
  const deferred = createDeferred<TodoProductInteraction>();
  mockedService.addTodoProductInteraction.mockReturnValueOnce(deferred.promise);

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.progress?.runtimeKind).toBe('product_collet'));

  let submission: Promise<boolean> | undefined;
  act(() => {
    submission = result.current.productInteract({ message: ' 请补充价格来源 ' });
  });
  const localItem = result.current.productInteractionPage?.items.at(-1);
  expect(localItem?.interactionId).toMatch(/^local-interaction-/);
  expect(localItem?.requestMessage).toBe('请补充价格来源');
  expect(localItem?.deliveryState).toBe('sending');
  expect(localItem?.clientRequestId).toEqual(expect.any(String));
  expect(result.current.productInteractionPage?.canSend).toBe(false);
  expect(result.current.productInteractionPage?.blockingInteractionId).toBe(localItem?.interactionId);

  await act(async () => {
    deferred.resolve(
      productInteraction({
        interactionId: 'pi-2',
        clientRequestId: localItem?.clientRequestId,
        requestMessage: '请补充价格来源',
        deliveryState: 'sending',
        response: undefined,
      }),
    );
    await submission;
  });
});

test('Product 待办提交互动后只刷新互动页，不把入队 ACK 当最终结果', async () => {
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
  mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) =>
    productInteraction({
      interactionId: 'pi-2',
      clientRequestId: input.clientRequestId,
      deliveryState: 'sending',
      response: undefined,
    }),
  );

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.progress?.runtimeKind).toBe('product_collet'));

  await act(async () => {
    expect(await result.current.productInteract({ message: ' 请补充价格来源 ' })).toBe(true);
  });

  expect(mockedService.addTodoProductInteraction).toHaveBeenCalledWith(
    'todo-1',
    expect.objectContaining({
      clientRequestId: expect.any(String),
      message: '请补充价格来源',
      replyToInteractionId: undefined,
    }),
  );
  expect(mockedService.addTodoInteraction).not.toHaveBeenCalled();
  expect(result.current.productInteractionPage?.items[0]?.interactionId).toBe('pi-1');
  expect(mockedService.loadTodoProductInteractionPage).toHaveBeenCalledTimes(2);
  expect(mockedService.loadTodoProgress).toHaveBeenCalledTimes(1);
});

test('Product 互动 POST 成功后不等待详情与互动刷新即可解除提交锁', async () => {
  mockedService.loadTodo.mockResolvedValue(runningTodo);
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
  mockedService.addTodoProductInteraction.mockImplementation(async (_todoId, input) =>
    productInteraction({
      interactionId: 'pi-2',
      clientRequestId: input.clientRequestId,
      requestMessage: input.message,
      deliveryState: 'sending',
      response: undefined,
    }),
  );

  const { result, unmount } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.progress?.runtimeKind).toBe('product_collet'));
  await waitFor(() => expect(result.current.productInteractionPage?.items).toHaveLength(1));

  const detailRefresh = createDeferred<TodoRecord>();
  const interactionRefresh = createDeferred<TodoProductInteractionPage>();
  mockedService.loadTodo.mockReturnValueOnce(detailRefresh.promise);
  mockedService.loadTodoProductInteractionPage.mockReturnValueOnce(interactionRefresh.promise);

  await act(async () => {
    expect(await result.current.productInteract({ message: '请立即重跑' })).toBe(true);
  });

  expect(useTodoStore.getState().mutationLoading).toBe(false);
  expect(mockedService.loadTodo).toHaveBeenCalledTimes(2);
  expect(mockedService.loadTodoProductInteractionPage).toHaveBeenCalledTimes(2);

  unmount();
  detailRefresh.resolve(runningTodo);
  interactionRefresh.resolve({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });
});

test('Product 待办提交失败后重试复用同一个 client request id', async () => {
  mockedService.addTodoProductInteraction
    .mockRejectedValueOnce(new Error('network timeout'))
    .mockImplementationOnce(async (_todoId, input) =>
      productInteraction({
        interactionId: 'pi-2',
        clientRequestId: input.clientRequestId,
        deliveryState: 'sending',
        response: undefined,
      }),
    );

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.progress?.runtimeKind).toBe('product_collet'));

  await act(async () => {
    expect(await result.current.productInteract({ message: '请补充价格来源' })).toBe(false);
  });
  const firstClientRequestId = mockedService.addTodoProductInteraction.mock.calls[0]?.[1].clientRequestId;

  await act(async () => {
    expect(await result.current.productInteract({ message: '请补充价格来源' })).toBe(true);
  });

  expect(firstClientRequestId).toEqual(expect.any(String));
  expect(mockedService.addTodoProductInteraction.mock.calls[1]?.[1].clientRequestId).toBe(firstClientRequestId);
});

test('Product 互动异步成功触发重跑后隐藏旧产物并轮询到新 rollout', async () => {
  jest.useFakeTimers();
  const oldArtifact: TodoArtifact = {
    artifactId: 'artifact-old',
    todoId: 'todo-1',
    executionId: 'execution-old',
    artifactName: '旧分析报告',
    kind: 'text',
    content: { text: '旧产物', isFinalArtifact: true },
    createdAt: '2026-11-27T09:00:00Z',
  };
  const newArtifact: TodoArtifact = {
    ...oldArtifact,
    artifactId: 'artifact-new',
    executionId: 'execution-new',
    artifactName: '新分析报告',
    content: { text: '新产物', isFinalArtifact: true },
    createdAt: '2026-11-27T10:00:00Z',
  };
  const nextProgress: TodoProgress = {
    ...todoProgress,
    rolloutRevision: 4,
    stages: todoProgress.stages.map((stage) => ({
      ...stage,
      summary: '已按补充要求重新分析',
    })),
  };
  mockedService.loadTodo.mockResolvedValueOnce(awaitingAcceptanceTodo).mockResolvedValue(runningTodo);
  mockedService.loadTodoArtifacts
    .mockResolvedValueOnce([oldArtifact])
    .mockResolvedValueOnce([oldArtifact])
    .mockResolvedValue([newArtifact]);
  mockedService.loadTodoProgress.mockResolvedValueOnce(todoProgress).mockResolvedValue(nextProgress);
  const initialInteractionPage: TodoProductInteractionPage = {
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  };
  const sendingInteraction = productInteraction({
    interactionId: 'pi-2',
    clientRequestId: 'client-async-1',
    requestMessage: '请按补充要求重跑',
    deliveryState: 'sending',
    response: undefined,
  });
  const completedInteraction = productInteraction({
    ...sendingInteraction,
    deliveryState: 'succeeded',
    response: { type: 'RE_DO', message: '已接受处理要求。' },
  });
  mockedService.loadTodoProductInteractionPage
    .mockResolvedValueOnce(initialInteractionPage)
    .mockResolvedValueOnce({
      ...initialInteractionPage,
      items: [...initialInteractionPage.items, sendingInteraction],
      canSend: false,
      blockingInteractionId: sendingInteraction.interactionId,
    })
    .mockResolvedValue({
      ...initialInteractionPage,
      items: [...initialInteractionPage.items, completedInteraction],
    });
  mockedService.addTodoProductInteraction.mockResolvedValue(sendingInteraction);

  const { result, unmount } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.artifacts).toEqual([oldArtifact]));
  await waitFor(() => expect(result.current.progress?.rolloutRevision).toBe(3));

  await act(async () => {
    expect(
      await result.current.productInteract({
        clientRequestId: 'client-async-1',
        message: '请按补充要求重跑',
      }),
    ).toBe(true);
  });

  expect(result.current.artifacts).toEqual([oldArtifact]);
  expect(result.current.progress?.rolloutRevision).toBe(3);

  await act(async () => {
    jest.advanceTimersByTime(5_100);
    await Promise.resolve();
  });

  await waitFor(() => expect(result.current.artifacts).toEqual([]));
  expect(result.current.artifactsLoading).toBe(true);

  await act(async () => {
    jest.advanceTimersByTime(5_100);
    await Promise.resolve();
  });

  await waitFor(() => expect(result.current.progress?.rolloutRevision).toBe(4));
  await waitFor(() => expect(result.current.artifacts).toEqual([newArtifact]));
  expect(result.current.artifactsLoading).toBe(false);
  expect(mockedService.loadTodo.mock.calls.length).toBeGreaterThanOrEqual(3);
  expect(mockedService.loadTodoProductInteractionPage.mock.calls.length).toBeGreaterThanOrEqual(3);
  unmount();
});

test('首次加载历史成功互动不会重新触发 rollout 刷新', async () => {
  const oldArtifact: TodoArtifact = {
    artifactId: 'artifact-old',
    todoId: 'todo-1',
    executionId: 'execution-old',
    artifactName: '旧分析报告',
    kind: 'text',
    content: { text: '旧产物', isFinalArtifact: true },
    createdAt: '2026-11-27T09:00:00Z',
  };
  mockedService.loadTodoArtifacts.mockResolvedValue([oldArtifact]);
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction()],
    canSend: true,
    timeline: productTimeline,
  });

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.artifacts).toEqual([oldArtifact]));
  await act(async () => {
    await Promise.resolve();
  });

  expect(result.current.artifacts).toEqual([oldArtifact]);
  expect(mockedService.loadTodoArtifacts).toHaveBeenCalledTimes(1);
});

test('待处理 Todo 存在发送中互动时继续轮询最终结果', async () => {
  jest.useFakeTimers();
  mockedService.loadTodo.mockResolvedValue(awaitingAcceptanceTodo);
  mockedService.loadTodoProgress.mockResolvedValue({
    ...todoProgress,
    status: 'pending_action',
  });
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction({ deliveryState: 'sending', response: undefined })],
    canSend: false,
    blockingInteractionId: 'pi-1',
    timeline: productTimeline,
  });

  const { unmount } = renderHook(() => useTodoDetail('todo-1'));
  await act(async () => {
    await Promise.resolve();
  });
  expect(mockedService.loadTodoProductInteractionPage).toHaveBeenCalledTimes(1);

  await act(async () => {
    jest.advanceTimersByTime(5_100);
    await Promise.resolve();
  });

  expect(mockedService.loadTodoProductInteractionPage.mock.calls.length).toBeGreaterThanOrEqual(2);
  unmount();
});

test('Product 停止互动复用当前运行上下文并刷新互动页', async () => {
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [productInteraction({ deliveryState: 'delivery_unknown', response: undefined })],
    canSend: false,
    blockingInteractionId: 'pi-1',
    timeline: productTimeline,
  });
  mockedService.stopTodoProductInteraction.mockResolvedValue(productInteraction({ deliveryState: 'cancel_requested' }));

  const { result } = renderHook(() => useTodoDetail('todo-1'));
  await waitFor(() => expect(result.current.isProductInteractionRuntime).toBe(true));

  await act(async () => {
    expect(await result.current.productStopInteraction('pi-1')).toBe(true);
  });

  expect(mockedService.stopTodoProductInteraction).toHaveBeenCalledWith('todo-1', 'pi-1');
  expect(mockedService.loadTodoProductInteractionPage.mock.calls.length).toBeGreaterThan(1);
});
