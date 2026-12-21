import { backendRequest } from '@/services/backendApi/httpClient';
import { recordTodoUsageEvent } from '@/services/backendApi/todos/todoController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/backendApi/bots/botController', () => ({
  userScopedParams: jest.fn((params: Record<string, unknown> = {}) => ({
    ...params,
    user_id: 'human-1',
  })),
}));

const request = jest.mocked(backendRequest);

describe('todoUsageController', () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue({ code: 201000, data: { event_id: 'todouse_1' } } as never);
  });

  it('以已验证用户身份上报用户主动行为', async () => {
    await recordTodoUsageEvent({
      action: 'detail_view',
      spaceId: 10,
      todoId: 'todo-1',
      clientEventId: 'client-1',
    });

    expect(request).toHaveBeenCalledWith('/openapi/v1/collaboration/tasks/todos/usage-events', {
      method: 'POST',
      params: { user_id: 'human-1' },
      data: {
        action: 'detail_view',
        space_id: 10,
        todo_id: 'todo-1',
        client_event_id: 'client-1',
      },
      operation: 'record-todo-usage-event',
      suppressErrorNotification: true,
    });
  });

  it('列表/搜索行为不带 todo_id', async () => {
    await recordTodoUsageEvent({
      action: 'search',
      spaceId: 10,
      clientEventId: 'client-2',
    });

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/usage-events',
      expect.objectContaining({
        data: {
          action: 'search',
          space_id: 10,
          client_event_id: 'client-2',
        },
      }),
    );
  });
});
