/** @jest-environment jsdom */
import type { TodoRecord } from '@/domain/todos/models';
import LabTodosPage from '@/pages/Lab/Todos';
import * as todoService from '@/services/todos/todoService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import { useTodoStore } from '@/stores/todoStore';

import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, render, screen, waitFor } from '@testing-library/react';

let mockTodoListSearch = '';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({ pathname: '/lab/todos', search: mockTodoListSearch }),
}));

jest.mock('@/hooks/useHumanIdentity', () => ({
  useHumanIdentity: jest.fn(),
}));

jest.mock('@/services/todos/todoService', () => ({
  loadTodoBots: jest.fn(),
  loadBotTeams: jest.fn(),
  loadTodoOwners: jest.fn(),
  loadTodos: jest.fn(),
  reportTodoUserActionInBackground: jest.fn(),
}));

jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

const mockedService = jest.mocked(todoService);
const mockedUseHumanIdentity = jest.mocked(useHumanIdentity);

const mockTodo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: '编写实施方案',
  description: '整理需求并输出实施方案',
  botId: 'bot-1',
  botName: '写作助手',
  ownerId: 'u-1',
  ownerName: '测试用户',
  status: 'pending_action',
  collabContextId: 'ctx-1',
  createdAt: '2026-12-16 01:00:00Z',
  updatedAt: '2026-12-16 02:00:00Z',
};

function resetTodoStore() {
  useTodoStore.setState({
    todos: [],
    total: 0,
    listLoading: false,
    listError: null,
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockTodoListSearch = '';
  mockedUseHumanIdentity.mockReturnValue({
    identity: { userId: 'u-1', displayName: '测试用户', online: true },
    status: 'ready',
  });
  resetTodoStore();
  useSpaceContextStore.getState().reset();
  useSpaceContextStore.setState({
    spaces: [{
      spaceId: 10,
      spaceCode: 'team-10',
      spaceName: '协作空间',
      spaceType: 'TEAM',
      memberCount: 2,
      gmtModified: '2026-12-16T00:00:00Z',
    }],
    currentSpaceId: 10,
    currentSpace: {
      spaceId: 10,
      spaceCode: 'team-10',
      spaceName: '协作空间',
      spaceType: 'TEAM',
      memberCount: 2,
      gmtModified: '2026-12-16T00:00:00Z',
    },
    initialized: true,
    loading: false,
    error: undefined,
  });
  mockedService.loadTodoBots.mockResolvedValue([]);
  mockedService.loadBotTeams.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100 });
  mockedService.loadTodoOwners.mockResolvedValue([
    { userId: 'u-1', userName: '测试用户' },
    { userId: 'u-2', userName: '其他成员' },
  ]);
  mockedService.loadTodos.mockResolvedValue({
    items: [mockTodo],
    total: 1,
    page: 1,
    pageSize: 10,
  });
});

describe('LabTodosPage 负责人默认加载', () => {
  it('首次进入待办列表默认按当前登录负责人加载', async () => {
    render(<LabTodosPage />);

    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('测试用户');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
  });

  it('URL 已带负责人时优先恢复 URL 的负责人选择', async () => {
    mockTodoListSearch = '?related_user_id=u-2';

    render(<LabTodosPage />);

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-2',
      page: 1,
      pageSize: 10,
    }));
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('其他成员'),
    );
  });

  it('登录身份晚到时不先加载全部，再按当前登录负责人加载', async () => {
    mockedUseHumanIdentity.mockReturnValue({ identity: null, status: 'loading' });

    const view = render(<LabTodosPage />);
    expect(screen.queryByText('编写实施方案')).not.toBeInTheDocument();
    expect(mockedService.loadTodos).not.toHaveBeenCalled();

    act(() => {
      mockedUseHumanIdentity.mockReturnValue({
        identity: { userId: 'u-1', displayName: '测试用户', online: true },
        status: 'ready',
      });
      view.rerender(<LabTodosPage />);
    });

    await waitFor(() =>
      expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
        spaceId: 10,
        relatedUserId: 'u-1',
        page: 1,
        pageSize: 10,
      }),
    );
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('测试用户'),
    );
  });
});
