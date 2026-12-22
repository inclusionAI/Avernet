import {
  TODO_USER_ACTION_EVENT_NAMES,
  createTodoUserActionEventId,
} from '@/domain/todos/userActionEvents';

describe('Todo user-action event contract', () => {
  it('locks metrics to the five product-level actions in scope', () => {
    expect(TODO_USER_ACTION_EVENT_NAMES).toEqual([
      'todo_list_view',
      'todo_detail_view',
      'todo_search',
      'todo_create_manual',
      'todo_create_from_dima',
    ]);
  });

  it('creates unique idempotency identities for retries', () => {
    const first = createTodoUserActionEventId('todo_detail_view');
    const second = createTodoUserActionEventId('todo_detail_view');

    expect(first).not.toEqual(second);
    expect(first).toMatch(/^todo_todo_detail_view_[\w-]+$/);
  });
});
