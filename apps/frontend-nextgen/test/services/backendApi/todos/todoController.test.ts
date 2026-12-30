import { backendRequest } from '@/services/backendApi/httpClient';
import {
  cancelTodo,
  createBotTeam,
  createTodoAutoImportRule,
  createTodo,
  createTodoInteraction,
  createTodoProductInteraction,
  getTodo,
  getTodoSourceDraft,
  importDimaTodos,
  listTodoEvents,
  listTodoInteractions,
  listTodoSpaces,
  listTodos,
  listTodoSourceProjects,
  listTodoSourceWorkItems,
  listTodoAutoImportRules,
  runTodo,
  submitTodoAcceptance,
  updateTodoAutoImportRule,
} from '@/services/backendApi/todos/todoController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/backendApi/bots/botController', () => ({
  userScopedParams: jest.fn((params: Record<string, unknown> = {}) => ({
    ...params,
    user_id: 'human-1',
  })),
}));

const request = jest.mocked(backendRequest);

const userParams = { user_id: 'human-1' };

describe('todoController', () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue({ code: 200000, data: { items: [], total: 0 } } as never);
  });

  it('从产品公开 Space OpenAPI 查询 Todo 可访问空间', async () => {
    await listTodoSpaces();

    expect(request).toHaveBeenCalledWith('/openapi/v1/bots/spaces', {
      method: 'GET',
      params: {
        page_no: 1,
        page_size: 100,
        scope: 'accessible',
        user_id: 'human-1',
      },
      operation: 'list-todo-spaces',
      retryOnTransient: true,
    });
  });

  it('全量查询不下发空筛选键', async () => {
    await listTodos({
      spaceId: 10,
      page: 1,
      pageSize: 10,
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos', {
      method: 'GET',
      params: {
        space_id: 10,
        page: 1,
        page_size: 10,
        user_id: 'human-1',
      },
      operation: 'list-todos',
      retryOnTransient: true,
    });
  });

  it('下发当前用户、空间、状态、执行方、负责人和搜索条件', async () => {
    await listTodos({
      spaceId: 10,
      status: 'pending_action',
      botId: 'bot-1',
      relatedUserId: 'owner-1',
      keyword: '方案',
      page: 2,
      pageSize: 20,
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos', {
      method: 'GET',
      params: {
        space_id: 10,
        keyword: '方案',
        status: 'pending_action',
        bot_id: 'bot-1',
        related_user_id: 'owner-1',
        page: 2,
        page_size: 20,
        user_id: 'human-1',
      },
      operation: 'list-todos',
      retryOnTransient: true,
    });
  });

  it('查询待办详情时下发当前用户', async () => {
    await getTodo('todo/1');

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1', {
      method: 'GET',
      params: userParams,
      operation: 'get-todo',
      retryOnTransient: true,
    });
  });

  it('创建待办时下发当前用户', async () => {
    await createTodo({
      spaceId: 10,
      title: '标题',
      description: '描述',
      executor: { type: 'bot', id: 'bot-1' },
      owner: { userId: 'human-1', userName: '测试用户' },
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos', {
      method: 'POST',
      params: userParams,
      data: {
        space_id: 10,
        title: '标题',
        description: '描述',
        bot_id: 'bot-1',
        executor: { type: 'bot', id: 'bot-1' },
        owner: { user_id: 'human-1', user_name: '测试用户' },
      },
      operation: 'create-todo',
    });
  });

  it('创建 Dima 待办时序列化来源身份', async () => {
    await createTodo({
      spaceId: 10,
      title: '标题',
      description: '描述',
      executor: { type: 'bot', id: 'bot-1' },
      owner: { userId: 'human-1', userName: '测试用户' },
      source: {
        type: 'dima',
        containerId: 'P1',
        itemId: 'work-1',
        url: 'https://dima.example/items/work-1',
        updatedAt: '2026-11-20T12:00:00Z',
        metadata: {
          processor_id: '149844',
          processor_name: '张三',
        },
      },
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos', {
      method: 'POST',
      params: userParams,
      data: {
        space_id: 10,
        title: '标题',
        description: '描述',
        bot_id: 'bot-1',
        executor: { type: 'bot', id: 'bot-1' },
        owner: { user_id: 'human-1', user_name: '测试用户' },
        source: {
          type: 'dima',
          container_id: 'P1',
          item_id: 'work-1',
          url: 'https://dima.example/items/work-1',
          updated_at: '2026-11-20T12:00:00Z',
          metadata: {
            processor_id: '149844',
            processor_name: '张三',
          },
        },
      },
      operation: 'create-todo',
    });
  });

  it('批量导入 Dima 待办时保留 Bot 执行者字符串身份', async () => {
    await importDimaTodos({
      spaceId: 107,
      executor: { type: 'bot', id: '20261103_wcapfdkz' },
      owner: { userId: '149844', userName: '持续' },
      items: [
        {
          title: '测试',
          description: '111111',
          source: {
            type: 'dima',
            containerId: 'P1',
            itemId: '2026112400120935582',
            metadata: {},
          },
        },
      ],
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/products/dima-imports', {
      method: 'POST',
      params: userParams,
      data: {
        space_id: 107,
        executor: { type: 'bot', id: '20261103_wcapfdkz' },
        owner: { user_id: '149844', user_name: '持续' },
        items: [
          {
            title: '测试',
            description: '111111',
            source: {
              type: 'dima',
              container_id: 'P1',
              item_id: '2026112400120935582',
              url: undefined,
              updated_at: undefined,
              metadata: {},
            },
          },
        ],
      },
      operation: 'import-dima-todos',
    });
  });

  it('查询 Dima 来源时编码路径并下发当前用户', async () => {
    await listTodoSourceProjects();
    expect(request).toHaveBeenLastCalledWith('/openapi/v1/collaboration/tasks/todos/sources/dima/projects', {
      method: 'GET',
      params: userParams,
      operation: 'list-todo-source-projects',
      retryOnTransient: true,
    });

    await listTodoSourceWorkItems('P/1', { spaceId: 10, query: '  支付  ' });
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/projects/P%2F1/work-items',
      {
        method: 'GET',
        params: { query: '支付', space_id: 10, user_id: 'human-1' },
        operation: 'list-todo-source-work-items',
        retryOnTransient: true,
      },
    );

    await getTodoSourceDraft('P/1', 'work/1');
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/projects/P%2F1/work-items/work%2F1',
      {
        method: 'GET',
        params: userParams,
        operation: 'get-todo-source-draft',
        retryOnTransient: true,
      },
    );
  });

  it('Dima 工作项空搜索不下发 query', async () => {
    await listTodoSourceWorkItems('P1', { spaceId: 10, query: '   ' });

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/projects/P1/work-items',
      expect.objectContaining({ params: { space_id: 10, user_id: 'human-1' } }),
    );
  });

  it('创建、查询和更新 Dima 自动导入规则时使用用户作用域', async () => {
    await createTodoAutoImportRule({
      spaceId: 10,
      name: '自动导入',
      sourceContainerIds: ['W1', 'P1'],
      filterText: '只导入需要研发处理且尚未完成的事项',
      botId: 'bot-owned:u-1',
      schedulerBotId: 'scheduler-bot-owned:u-1',
      triggerIntervalSeconds: 1800,
      scheduleType: 'cron',
      cronExpression: '*/30 * * * *',
      timeoutSecs: 1800,
    });
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules',
      {
        method: 'POST',
        params: userParams,
        data: {
          space_id: 10,
          name: '自动导入',
          source_container_ids: ['W1', 'P1'],
          filter_text: '只导入需要研发处理且尚未完成的事项',
          bot_id: 'bot-owned:u-1',
          scheduler_bot_id: 'scheduler-bot-owned:u-1',
          trigger_interval_seconds: 1800,
          schedule_type: 'cron',
          cron_expression: '*/30 * * * *',
          timeout_secs: 1800,
        },
        operation: 'create-todo-auto-import-rule',
      },
    );

    await listTodoAutoImportRules(10, 'enabled');
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules',
      {
        method: 'GET',
        params: { space_id: 10, status: 'enabled', user_id: 'human-1' },
        operation: 'list-todo-auto-import-rules',
        retryOnTransient: true,
      },
    );

    await updateTodoAutoImportRule('rule/1', { status: 'disabled' });
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/rule%2F1',
      {
        method: 'PATCH',
        params: userParams,
        data: { status: 'disabled' },
        operation: 'update-todo-auto-import-rule',
      },
    );
  });

  it('创建 Bot 小队时保留节点的多个 Bot 和文本门禁', async () => {
    await createBotTeam({
      spaceId: 10,
      name: 'Coding 小队',
      description: '完成代码交付',
      nodes: [
        {
          code: 'develop',
          name: '代码开发',
          botIds: ['bot-developer', 'bot-reviewer'],
          approvalRequired: true,
          completionGate: '代码已提交并通过验证',
          gateFailureAction: 'automated_replan',
          stageInstruction: '执行前先阅读需求文档。',
          reviewNotifyBotId: 'bot-notify',
        },
      ],
    });

    expect(request).toHaveBeenLastCalledWith('/openapi/v1/collaboration/tasks/bot-teams', {
      method: 'POST',
      params: userParams,
      data: {
        space_id: 10,
        name: 'Coding 小队',
        description: '完成代码交付',
        nodes: [
          {
            code: 'develop',
            name: '代码开发',
            bot_ids: ['bot-developer', 'bot-reviewer'],
            approval_required: true,
            completion_gate: '代码已提交并通过验证',
            gate_failure_action: 'automated_replan',
            stage_instruction: '执行前先阅读需求文档。',
            review_notify_bot_id: 'bot-notify',
          },
        ],
      },
      operation: 'create-todo-bot-team',
    });
  });

  it('提交验收时下发当前用户', async () => {
    await submitTodoAcceptance('todo/1', {
      decisionId: 'decision-1',
      verdict: 'approved',
      message: '通过',
      targets: [],
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/acceptance', {
      method: 'POST',
      params: userParams,
      data: {
        decision_id: 'decision-1',
        verdict: 'approved',
        message: '通过',
        targets: [],
      },
      operation: 'accept-todo',
    });
  });

  it('取消待办时下发给定的原因与当前用户', async () => {
    await cancelTodo('todo/1', '不再需要');

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/cancel', {
      method: 'POST',
      params: userParams,
      data: { reason: '不再需要' },
      operation: 'cancel-todo',
    });
  });

  it('查询互动时下发当前用户', async () => {
    await listTodoInteractions('todo/1');

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/interactions', {
      method: 'GET',
      params: userParams,
      operation: 'list-todo-interactions',
      retryOnTransient: true,
    });
  });

  it('创建互动时下发当前用户', async () => {
    await createTodoInteraction('todo/1', { message: '补充信息' });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/interactions', {
      method: 'POST',
      params: userParams,
      data: { message: '补充信息' },
      operation: 'create-todo-interaction',
    });
  });

  it('创建楼层回复时映射稳定事件和结构化 Bot mention', async () => {
    await createTodoInteraction('todo/1', {
      message: '@复核助手 请确认价格来源',
      replyToEventId: 'event-3',
      mentions: [{ actorType: 'bot', actorId: 'bot-review' }],
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/interactions', {
      method: 'POST',
      params: userParams,
      data: {
        message: '@复核助手 请确认价格来源',
        reply_to_event_id: 'event-3',
        mentions: [{ actor_type: 'bot', actor_id: 'bot-review' }],
      },
      operation: 'create-todo-interaction',
    });
  });

  it('创建 Product 互动时下发稳定 client request id', async () => {
    await createTodoProductInteraction('todo/1', {
      clientRequestId: 'client-request-1',
      message: '补充价格来源',
      replyToInteractionId: 'interaction-1',
    });

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/todo%2F1/product-interactions',
      {
        method: 'POST',
        params: userParams,
        data: {
          client_request_id: 'client-request-1',
          message: '补充价格来源',
          reply_to_interaction_id: 'interaction-1',
        },
        operation: 'create-todo-product-interaction',
      },
    );
  });

  it('查询事件时下发当前用户', async () => {
    await listTodoEvents('todo/1');

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/events', {
      method: 'GET',
      params: userParams,
      operation: 'list-todo-events',
      retryOnTransient: true,
    });
  });

  it('运行待办时下发当前用户', async () => {
    await runTodo('todo/1');

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/todo%2F1/run', {
      method: 'POST',
      params: userParams,
      operation: 'run-todo',
    });
  });
});
