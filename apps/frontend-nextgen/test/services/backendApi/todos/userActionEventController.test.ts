import { backendRequest } from '@/services/backendApi/httpClient';
import { createTodoUserActionEvent } from '@/services/backendApi/todos/todoController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/backendApi/bots/botController', () => ({
  userScopedParams: jest.fn((params: Record<string, unknown> = {}) => ({
    ...params,
    user_id: 'human-1',
  })),
}));

const request = jest.mocked(backendRequest);

describe('Todo user-action event controller', () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue({ code: 200000, data: { created: true } } as never);
  });

  it('posts one product action with an explicit user identity', async () => {
    await createTodoUserActionEvent({
      eventId: 'evt-1',
      eventName: 'todo_detail_view',
      spaceId: 10,
      todoId: 'todo/1',
    });

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/user-action-events',
      {
        method: 'POST',
        params: { user_id: 'human-1' },
        data: {
          event_id: 'evt-1',
          event_name: 'todo_detail_view',
          space_id: 10,
          todo_id: 'todo/1',
        },
        operation: 'record-todo-user-action',
        retryOnTransient: true,
      },
    );
  });

  it('omits absent optional references instead of sending empty identities', async () => {
    await createTodoUserActionEvent({
      eventId: 'evt-2',
      eventName: 'todo_create_from_dima',
      spaceId: 10,
    });

    expect(request).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        data: {
          event_id: 'evt-2',
          event_name: 'todo_create_from_dima',
          space_id: 10,
        },
      }),
    );
  });
});
