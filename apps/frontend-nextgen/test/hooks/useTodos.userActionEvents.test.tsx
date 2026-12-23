/** @jest-environment jsdom */
import { useTodos } from '@/hooks/useTodos';
import * as todoService from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/todos/todoService');
jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

const mockedService = jest.mocked(todoService);

const todoPage = {
  items: [],
  total: 0,
  page: 1,
  pageSize: 10,
};

beforeEach(() => {
  jest.clearAllMocks();
  useTodoStore.setState({
    todos: [],
    total: 0,
    listLoading: false,
    mutationLoading: false,
    listError: null,
  });
  mockedService.loadTodos.mockResolvedValue(todoPage);
  mockedService.reportTodoUserActionInBackground.mockImplementation(() => undefined);
});

test('列表首次加载记一次，分页不重复记列表访问', async () => {
  const { result } = renderHook(() =>
    useTodos({ currentSpaceId: 10, initialized: true }),
  );

  await waitFor(() => expect(result.current.loading).toBe(false));

  act(() => {
    result.current.setPage(2);
  });
  await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledTimes(2));

  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledTimes(1);
  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledWith({
    eventName: 'todo_list_view',
    spaceId: 10,
  });
});

test('显式筛选成功加载后记一次搜索，分页不重复记搜索', async () => {
  const { result } = renderHook(() =>
    useTodos({ currentSpaceId: 10, initialized: true }),
  );

  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledTimes(1);

  act(() => {
    result.current.setKeyword('需求');
  });
  await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledTimes(2));

  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledWith({
    eventName: 'todo_search',
    spaceId: 10,
  });

  const reportCount = mockedService.reportTodoUserActionInBackground.mock.calls.length;
  act(() => {
    result.current.setPage(2);
  });
  await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledTimes(3));

  expect(mockedService.reportTodoUserActionInBackground.mock.calls.length).toBe(reportCount);
});

test('手工创建成功后使用新 Todo 的空间和 ID 记一次创建', async () => {
  const createdTodo = {
    todoId: 'todo-created',
    spaceId: 10,
    title: '新待办',
    description: '',
    botId: 'bot-1',
    botName: '',
    status: 'not_started' as const,
    createdAt: '2026-12-21T00:00:00Z',
    updatedAt: '2026-12-21T00:00:00Z',
  };
  mockedService.addTodo.mockResolvedValue(createdTodo);

  const { result } = renderHook(() =>
    useTodos({ currentSpaceId: 10, initialized: true }),
  );
  await waitFor(() => expect(result.current.loading).toBe(false));

  await act(async () => {
    await result.current.create({ title: '新待办', description: '', owner: { userId: 'user-1', userName: '负责人' } });
  });

  expect(mockedService.reportTodoUserActionInBackground).toHaveBeenCalledWith({
    eventName: 'todo_create_manual',
    spaceId: 10,
    todoId: 'todo-created',
  });
});
