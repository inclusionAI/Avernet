import { mapTodoDto } from '@/services/backendApi/todos/todoMapper';

describe('Todo follower mapping', () => {
  it('maps the detail follower state into caller-relative flags', () => {
    const todo = mapTodoDto({
      todo_id: 'todo_1',
      space_id: 7,
      title: 'Follow me',
      description: 'body',
      status: 'in_progress',
      created_at: '2026-12-23T00:00:00Z',
      updated_at: '2026-12-23T00:00:00Z',
      follower_state: {
        todo_id: 'todo_1',
        user_id: 'user_1',
        is_following: true,
        is_owner: false,
        is_related: true,
        follower_count: 3,
      },
    });

    expect(todo.isFollowing).toBe(true);
    expect(todo.isOwner).toBe(false);
    expect(todo.isRelated).toBe(true);
    expect(todo.followerCount).toBe(3);
  });
});
