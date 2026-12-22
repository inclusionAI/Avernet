import { createTodoUserActionEvent } from '@/services/backendApi/todos/todoController';
import {
  reportTodoUserActionEvent,
  reportTodoUserActionInBackground,
} from '@/services/todos/todoService';

jest.mock('@/services/backendApi/todos/todoController', () => ({
  createTodoUserActionEvent: jest.fn(),
  TODO_ENDPOINTS: { userActionEvents: '/openapi/v1/collaboration/tasks/todos/user-action-events' },
}));
jest.mock('@/domain/todos/userActionEvents', () => ({
  createTodoUserActionEventId: jest.fn(() => 'evt-1'),
}));

const createEvent = jest.mocked(createTodoUserActionEvent);

describe('Todo user-action metrics facade', () => {
  it('maps the backend idempotency response', async () => {
    jest.mocked(createEvent).mockResolvedValueOnce({
      code: 200000,
      data: { event_id: 'evt-1', event_name: 'todo_list_view', created: true },
    } as never);

    await expect(
      reportTodoUserActionEvent({ eventName: 'todo_list_view', spaceId: 10 }),
    ).resolves.toEqual({
      eventId: 'evt-1',
      eventName: 'todo_list_view',
      created: true,
    });
  });

  it('keeps metrics failures out of the main product result', async () => {
    jest.mocked(createEvent).mockRejectedValueOnce(new Error('metrics unavailable') as never);
    console.error = jest.fn();
    reportTodoUserActionInBackground({ eventName: 'todo_search', spaceId: 10 });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    expect(console.error).toHaveBeenCalled();
  });
});
