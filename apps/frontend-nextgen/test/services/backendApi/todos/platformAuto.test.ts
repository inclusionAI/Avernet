import { backendRequest } from '@/services/backendApi/httpClient';
import { createTodo } from '@/services/backendApi/todos/todoController';
import { mapTodoDto } from '@/services/backendApi/todos/todoMapper';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/backendApi/bots/botController', () => ({
  userScopedParams: jest.fn(() => ({ user_id: 'human-1' })),
}));

it('代理请求携带 mode，清除残留的小队和 Bot 选择', async () => {
  await createTodo({
    spaceId: 7, title: 'delegate', description: '', mode: 'platform_auto',
    executor: { type: 'bot_team', id: 'stale-team', revisionId: 'v1' },
    owner: { userId: 'human-1', userName: 'Owner' },
  });
  expect(jest.mocked(backendRequest)).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({
    method: 'POST', params: { user_id: 'human-1' }, data: {
      space_id: 7, title: 'delegate', description: '', mode: 'platform_auto',
      owner: { user_id: 'human-1', user_name: 'Owner' },
    },
  }));
});

it('领域投影保留代理模式，旧响应默认手动', () => {
  expect(mapTodoDto({ todo_id: 'a', status: 'not_started', mode: 'platform_auto' }).mode).toBe('platform_auto');
  expect(mapTodoDto({ todo_id: 'b', status: 'not_started' }).mode).toBe('manual');
});
