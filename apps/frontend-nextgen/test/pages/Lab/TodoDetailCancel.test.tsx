/** @jest-environment jsdom */
import type { BotDomain } from '@/domain/botWorkshop';
import type { TodoProgress, TodoRecord } from '@/domain/todos/models';
import TodoDetailPage from '@/pages/Lab/Todos/TodoDetailPage';
import * as todoService from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const mockIdentity: { userId: string; displayName: string; avatarUrl?: string; online: boolean } = {
  userId: 'owner-1',
  displayName: '负责人',
  online: true,
};
const mockSpace: { spaceId: number; spaceName: string; spaceType: string; currentUserRole?: string } = {
  spaceId: 10,
  spaceName: '测试空间',
  spaceType: 'TEAM',
};

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({ pathname: '/lab/todos/todo-1', search: '' }),
  useParams: () => ({ todoId: 'todo-1' }),
}));

jest.mock('@/hooks/useSpaceContext', () => ({
  useSpaceContext: (selector: (value: unknown) => unknown) =>
    selector({
      currentSpace: mockSpace,
      currentSpaceId: mockSpace.spaceId,
      spaces: [],
      initialized: true,
    }),
}));

jest.mock('@/hooks/useHumanIdentity', () => ({
  useHumanIdentity: () => ({ identity: mockIdentity, status: 'ready' }),
}));

jest.mock('@/services/todos/todoService', () => ({
  loadTodo: jest.fn(),
  loadTodoOwners: jest.fn(),
  loadTodoBots: jest.fn(),
  acceptTodo: jest.fn(),
  cancelTodo: jest.fn(),
  loadTodoInteractions: jest.fn(),
  addTodoInteraction: jest.fn(),
  addTodoProductInteraction: jest.fn(),
  loadTodoProductInteractionPage: jest.fn(),
  stopTodoProductInteraction: jest.fn(),
  loadTodoEvents: jest.fn(),
  loadTodoArtifacts: jest.fn(),
  loadTodoMentionBots: jest.fn(),
  downloadTodoArtifactContent: jest.fn(),
  startTodoRun: jest.fn(),
  reportTodoUserActionInBackground: jest.fn(),
  loadTodoProgress: jest.fn(),
}));

jest.mock('@/domain/botAvatar', () => ({
  generateBotAvatar: jest.fn(() => ''),
  generateBotAvatarBatch: jest.fn(() => []),
  resolveBotAvatarUrl: jest.fn(() => ''),
}));

jest.mock('@/components/ui/notify', () => ({ notifySuccess: jest.fn() }));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

const mockedService = jest.mocked(todoService);

const todo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: '待取消的待办',
  description: '验证取消入口',
  botId: 'bot-1',
  botName: '数据分析助手',
  ownerId: 'owner-1',
  ownerName: '负责人',
  status: 'pending_action',
  canCancel: true,
  createdAt: '2026-12-10T01:00:00Z',
  updatedAt: '2026-12-10T01:00:00Z',
};

const todoProgress: TodoProgress = {
  todoId: 'todo-1',
  status: 'pending_action',
  runtimeKind: 'legacy_context',
  runtimeUnavailable: false,
  currentStageCode: 'analyze',
  stages: [],
};

function resetStore() {
  useTodoStore.setState({
    todos: [],
    total: 0,
    selectedTodo: null,
    interactions: [],
    events: [],
    artifacts: [],
    progress: null,
    productInteractionPage: null,
    productInteractionLoading: false,
    productInteractionError: null,
    listLoading: false,
    detailLoading: false,
    eventsLoading: false,
    artifactsLoading: false,
    progressLoading: false,
    mutationLoading: false,
    listError: null,
    detailError: null,
    eventsError: null,
    artifactsError: null,
    progressError: null,
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockIdentity.userId = 'owner-1';
  mockSpace.currentUserRole = undefined;
  resetStore();
  mockedService.loadTodo.mockResolvedValue(todo);
  mockedService.loadTodoOwners.mockResolvedValue([{ userId: 'owner-1', userName: '负责人' }]);
  mockedService.loadTodoBots.mockResolvedValue([
    { id: 'bot-1', name: '数据分析助手' } as unknown as BotDomain,
  ]);
  mockedService.loadTodoInteractions.mockResolvedValue([]);
  mockedService.loadTodoEvents.mockResolvedValue([]);
  mockedService.loadTodoArtifacts.mockResolvedValue([]);
  mockedService.loadTodoProgress.mockResolvedValue(todoProgress);
  mockedService.loadTodoProductInteractionPage.mockResolvedValue({
    items: [],
    canSend: true,
    timeline: { events: [], sessions: [] },
  });
  mockedService.loadTodoMentionBots.mockResolvedValue([]);
  mockedService.cancelTodo.mockResolvedValue({ ...todo, status: 'cancelled' });
});

describe('TodoDetailPage cancel entry', () => {
  it('后端授权时显示取消入口，确认后调用接口并刷新为已取消', async () => {
    mockedService.loadTodo
      .mockResolvedValueOnce(todo)
      .mockResolvedValue({ ...todo, status: 'cancelled' });
    useTodoStore.setState({ todos: [todo], total: 1 });

    render(<TodoDetailPage />);

    const cancelButton = await screen.findByRole('button', { name: '取消待办' });
    fireEvent.click(cancelButton);

    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toBeInTheDocument();
    expect(within(dialog).getByText('取消待办')).toBeInTheDocument();
    expect(
      within(dialog).getByText('取消后不会再继续执行，已产生的进度和产物仍会保留。'),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '确认取消' })).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '暂不取消' })).toBeInTheDocument();
    expect(mockedService.cancelTodo).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '确认取消' }));

    await waitFor(() => expect(mockedService.cancelTodo).toHaveBeenCalledWith('todo-1', undefined));
    expect(await screen.findAllByText('已取消')).not.toHaveLength(0);
    expect(useTodoStore.getState().todos[0]?.status).toBe('cancelled');
  });

  it('确认框点“暂不取消”不发起取消请求', async () => {
    render(<TodoDetailPage />);

    fireEvent.click(await screen.findByRole('button', { name: '取消待办' }));
    await screen.findByRole('alertdialog');
    fireEvent.click(screen.getByRole('button', { name: '暂不取消' }));

    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(mockedService.cancelTodo).not.toHaveBeenCalled();
  });

  it('后端授权的 Space 管理员可见取消入口', async () => {
    mockIdentity.userId = 'admin-1';
    mockSpace.currentUserRole = 'ADMIN';

    render(<TodoDetailPage />);

    expect(await screen.findByRole('button', { name: '取消待办' })).toBeInTheDocument();
  });

  it('后端未授权的普通成员不可见取消入口', async () => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, canCancel: false });

    render(<TodoDetailPage />);

    await screen.findByRole('heading', { name: '待取消的待办' });
    expect(screen.queryByRole('button', { name: '取消待办' })).not.toBeInTheDocument();
  });

  it.each(['completed', 'cancelled'] as const)('%s 终态待办不可见取消入口', async (status) => {
    mockedService.loadTodo.mockResolvedValue({ ...todo, status, canCancel: false });
    mockedService.loadTodoProgress.mockResolvedValue({ ...todoProgress, status });

    render(<TodoDetailPage />);

    await screen.findByRole('heading', { name: '待取消的待办' });
    expect(screen.queryByRole('button', { name: '取消待办' })).not.toBeInTheDocument();
  });

  it('取消请求失败（403）时保持原状态、提示错误且可重试', async () => {
    const { safeReportError } = jest.requireMock('@/utils/errorToast');
    mockedService.cancelTodo.mockRejectedValue(
      Object.assign(new Error('Forbidden'), { status: 403 }),
    );

    render(<TodoDetailPage />);

    fireEvent.click(await screen.findByRole('button', { name: '取消待办' }));
    await screen.findByRole('alertdialog');
    fireEvent.click(screen.getByRole('button', { name: '确认取消' }));

    await waitFor(() => expect(safeReportError).toHaveBeenCalled());
    expect(screen.queryByText('已取消')).not.toBeInTheDocument();
    expect(screen.getAllByText('待人工介入').length).toBeGreaterThan(0);
    expect(await screen.findByRole('button', { name: '取消待办' })).toBeEnabled();
  });
});
