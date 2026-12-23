import { backendRequest } from '@/services/backendApi/httpClient';
import {
  followTodo,
  listTodos,
  unfollowTodo,
} from '@/services/backendApi/todos/todoController';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/backendApi/bots/botController', () => ({
  userScopedParams: jest.fn((params: Record<string, unknown> = {}) => ({
    ...params,
    user_id: 'human-1',
  })),
}));

const request = jest.mocked(backendRequest);

describe('Todo follower controller', () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue({ code: 200000, data: {} } as never);
  });

  it('posts follow for the authenticated caller', async () => {
    await followTodo('todo/1');

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/todo%2F1/follow',
      {
        method: 'POST',
        params: { user_id: 'human-1' },
        operation: 'follow-todo',
      },
    );
  });

  it('deletes follow for the authenticated caller', async () => {
    await unfollowTodo('todo/1');

    expect(request).toHaveBeenCalledWith(
      '/openapi/v1/collaboration/tasks/todos/todo%2F1/follow',
      {
        method: 'DELETE',
        params: { user_id: 'human-1' },
        operation: 'unfollow-todo',
      },
    );
  });

  it('sends related_user_id instead of owner_user_id for the related filter', async () => {
    await listTodos({
      spaceId: 10,
      relatedUserId: 'user-2',
      page: 1,
      pageSize: 10,
    });

    const options = request.mock.calls[0][1] as { params: Record<string, unknown> };
    expect(options.params.related_user_id).toBe('user-2');
    expect(options.params.owner_user_id).toBeUndefined();
  });
});
