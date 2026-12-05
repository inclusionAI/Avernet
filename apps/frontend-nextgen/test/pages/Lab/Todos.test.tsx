/** @jest-environment jsdom */
import type { TodoRecord } from '@/domain/todos/models';
import LabTodosPage from '@/pages/Lab/Todos';
import * as todoService from '@/services/todos/todoService';
import type { TodoPage } from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { history } from '@umijs/max';

const mockPersonalSpace = {
  spaceId: 10,
  spaceName: '测试用户的个人空间',
  spaceType: 'PERSONAL' as const,
};

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({ pathname: '/lab/todos' }),
}));

jest.mock('@/hooks/useHumanIdentity', () => ({
  useHumanIdentity: jest.fn(() => ({
    identity: { userId: 'u-1', displayName: '测试用户' },
    status: 'ready',
  })),
}));

jest.mock('@/services/todos/todoService', () => ({
  loadTodoSpaces: jest.fn(),
  loadTodoBots: jest.fn(),
  loadTodoOwners: jest.fn(),
  loadTodos: jest.fn(),
  loadTodo: jest.fn(),
  addTodo: jest.fn(),
  acceptTodo: jest.fn(),
  loadTodoInteractions: jest.fn(),
  addTodoInteraction: jest.fn(),
  loadTodoEvents: jest.fn(),
  loadTodoArtifacts: jest.fn(),
  loadTodoMentionBots: jest.fn(),
  downloadTodoArtifactContent: jest.fn(),
  startTodoRun: jest.fn(),
  loadTodoSourceProjects: jest.fn(),
  loadTodoSourceWorkItems: jest.fn(),
  loadTodoSourceDraft: jest.fn(),
  importTodoDimaItems: jest.fn(),
  createTodoAutoImportRule: jest.fn(),
  loadTodoAutoImportRules: jest.fn(),
  updateTodoAutoImportRule: jest.fn(),
  loadBotTeams: jest.fn(),
  loadBotTeam: jest.fn(),
  addBotTeam: jest.fn(),
  saveBotTeam: jest.fn(),
  archiveTodoBotTeam: jest.fn(),
}));

jest.mock('@/components/ui/notify', () => ({
  notifySuccess: jest.fn(),
  notifyWarning: jest.fn(),
}));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.setPointerCapture ??= () => undefined;
Element.prototype.releasePointerCapture ??= () => undefined;
Element.prototype.scrollIntoView ??= () => undefined;

const mockedService = jest.mocked(todoService);
const mockedHistory = jest.mocked(history);

const awaitingAcceptanceTodo: TodoRecord = {
  todoId: 'todo-1',
  spaceId: 10,
  title: '编写实施方案',
  description: '整理需求并输出实施方案',
  botId: 'bot-owned:u-1',
  botName: '写作助手',
  ownerId: 'u-1',
  ownerName: '测试用户',
  status: 'pending_action',
  collabContextId: 'ctx-1',
  createdAt: '2026-11-10T01:00:00Z',
  updatedAt: '2026-11-10T02:00:00Z',
};

const runningTodo: TodoRecord = {
  ...awaitingAcceptanceTodo,
  todoId: 'todo-2',
  title: '整理会议纪要',
  status: 'in_progress',
};

const dimaTodo: TodoRecord = {
  ...awaitingAcceptanceTodo,
  todoId: 'todo-dima',
  title: '同步 Dima 需求',
  ownerId: '149844',
  ownerName: undefined,
  sourceType: 'dima',
  completedAt: '2026-11-22T03:04:00Z',
};

const publishedBotTeam = {
  botTeamId: 'todo_tpl_1',
  spaceId: 10,
  name: 'Coding 小队',
  description: '需求分析、开发与验证',
  status: 'active' as const,
  publishedRevisionId: 'todo_tplv_1',
  createdBy: 'u-1',
  updatedBy: 'u-1',
  createdAt: '2026-11-27T00:00:00Z',
  updatedAt: '2026-11-27T00:00:00Z',
};

const createdTodo: TodoRecord = {
  ...awaitingAcceptanceTodo,
  todoId: 'todo-new',
  title: '分析本周用户反馈',
  description: '输出问题分类和改进建议',
  status: 'not_started',
  collabContextId: undefined,
};

function resetTodoStore() {
  useTodoStore.setState({
    todos: [],
    total: 0,
    selectedTodo: null,
    interactions: [],
    events: [],
    artifacts: [],
    listLoading: false,
    detailLoading: false,
    eventsLoading: false,
    artifactsLoading: false,
    mutationLoading: false,
    listError: null,
    detailError: null,
    eventsError: null,
    artifactsError: null,
  });
}

async function chooseSelect(triggerName: string, optionName: string) {
  fireEvent.click(screen.getByRole('combobox', { name: triggerName }));
  fireEvent.click(await screen.findByRole('option', { name: optionName }));
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  resetTodoStore();
  mockedService.loadTodoSpaces.mockResolvedValue([mockPersonalSpace]);
  mockedService.loadTodoBots.mockResolvedValue([
    { id: 'bot-foreign:u-2', name: '他人助手', ownerId: 'u-2' },
    { id: 'bot-owned:u-1', name: '写作助手', ownerId: 'u-1' },
  ] as never);
  mockedService.loadTodoOwners.mockResolvedValue([
    { userId: 'u-1', userName: '测试用户' },
  ]);
  mockedService.loadTodos.mockResolvedValue({
    items: [awaitingAcceptanceTodo, runningTodo],
    total: 2,
    page: 1,
    pageSize: 10,
  });
  mockedService.addTodo.mockResolvedValue(createdTodo);
  mockedService.loadTodoSourceProjects.mockResolvedValue([]);
  mockedService.loadTodoSourceWorkItems.mockResolvedValue([]);
  mockedService.loadTodoAutoImportRules.mockResolvedValue([]);
  mockedService.loadBotTeams.mockResolvedValue({ items: [publishedBotTeam], total: 1, page: 1, pageSize: 100 });
  mockedService.importTodoDimaItems.mockResolvedValue([]);
});

describe('LabTodosPage（产品待办工作台）', () => {
  it('空间加载失败时可重试，空间就绪后再请求待办', async () => {
    mockedService.loadTodoSpaces.mockRejectedValueOnce(new Error('加载空间列表失败'));
    render(<LabTodosPage />);

    expect(await screen.findByText('加载空间列表失败')).toBeInTheDocument();
    expect(mockedService.loadTodos).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(mockedService.loadTodoSpaces).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledWith({
      spaceId: 10,
      page: 1,
      pageSize: 10,
    }));
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
  });

  it('按原型展示待办列表、筛选和产品入口', async () => {
    render(<LabTodosPage />);

    expect(screen.getByRole('heading', { name: '待办' })).toBeInTheDocument();
    expect(screen.getByText('在同一空间内，让 Bot 与团队协作，与团队一起完成工作')).toBeInTheDocument();
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: '待办列表' });
    expect(within(table).getByText('整理会议纪要')).toBeInTheDocument();
    expect(within(table).getByRole('columnheader', { name: '执行方' })).toBeInTheDocument();
    expect(within(table).getByRole('columnheader', { name: '负责人' })).toBeInTheDocument();
    expect(within(table).getAllByText('手动创建')).toHaveLength(2);
    expect(screen.getByRole('combobox', { name: '待办状态' })).toHaveTextContent('全部状态 (2)');
    expect(screen.getByRole('combobox', { name: '执行方' })).toHaveTextContent('全部执行方');
    expect(screen.getByRole('combobox', { name: '负责人' })).toHaveTextContent('全部负责人');
    expect(screen.getByRole('button', { name: '自动化' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Bot 小队' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '从 Dima 导入' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '发起待办' })).toBeInTheDocument();
  });

  it('Dima 待办展示来源、花名兜底和完成时间', async () => {
    const completedAt = new Date('2026-11-22T03:04:00Z')
      .toLocaleString('zh-CN', { hour12: false });
    mockedService.loadTodos.mockResolvedValueOnce({
      items: [dimaTodo],
      total: 1,
      page: 1,
      pageSize: 10,
    });
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: '149844', userName: '测试用户' },
    ]);

    render(<LabTodosPage />);
    expect(await screen.findByText('同步 Dima 需求')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: '待办列表' });
    expect(within(table).getByText('Dima 导入')).toBeInTheDocument();
    expect(within(table).getByText('测试用户')).toBeInTheDocument();
    expect(within(table).getByText(completedAt)).toBeInTheDocument();
  });

  it('状态和搜索条件进入后端查询，执行方重置到第一页', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('待办状态', '进行中');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      status: 'in_progress',
      page: 1,
      pageSize: 10,
    }));

    fireEvent.change(screen.getByRole('textbox', { name: '搜索待办' }), { target: { value: '会议' } });
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      keyword: '会议',
      status: 'in_progress',
      page: 1,
      pageSize: 10,
    }));

    await chooseSelect('执行方', 'Coding 小队');
    expect(screen.getByRole('combobox', { name: '执行方' })).toHaveTextContent('Coding 小队');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      keyword: '会议',
      status: 'in_progress',
      templateId: 'todo_tpl_1',
      page: 1,
      pageSize: 10,
    }));
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
    expect(mockedService.loadTodos.mock.calls.at(-1)?.[0]).not.toHaveProperty('botId');
  });

  it('负责人筛选使用空间成员多选并作为 ownerIds 进入后端查询', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-1', userName: '测试用户' },
      { userId: 'u-2', userName: '另一位负责人' },
    ]);
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    fireEvent.click(screen.getByRole('combobox', { name: '负责人' }));
    fireEvent.change(screen.getByRole('textbox', { name: '搜索负责人' }), { target: { value: '另一' } });
    const options = screen.getByRole('group', { name: '负责人选项' });
    expect(within(options).queryByText('测试用户')).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('checkbox', { name: '选择负责人 另一位负责人' }));
    fireEvent.change(screen.getByRole('textbox', { name: '搜索负责人' }), { target: { value: '' } });
    fireEvent.click(await screen.findByRole('checkbox', { name: '选择负责人 测试用户' }));
    expect(screen.getByRole('combobox', { name: '负责人' })).toHaveTextContent('已选 2 位负责人');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      ownerIds: ['u-2', 'u-1'],
      page: 1,
      pageSize: 10,
    }));
    expect(mockedService.loadTodos.mock.calls.at(-1)?.[0]).not.toHaveProperty('botId');
    expect(mockedService.loadTodos.mock.calls.at(-1)?.[0]).not.toHaveProperty('templateId');
  });

  it('结果为空时仍保留仅存在于待办快照中的负责人选项', async () => {
    const snapshotTodo = {
      ...awaitingAcceptanceTodo,
      todoId: 'todo-snapshot-owner',
      title: '快照负责人待办',
      ownerId: 'snap-1',
      ownerName: '快照负责人',
    };
    mockedService.loadTodos.mockResolvedValueOnce({
      items: [snapshotTodo],
      total: 1,
      page: 1,
      pageSize: 10,
    });
    render(<LabTodosPage />);
    await screen.findByText('快照负责人待办');

    fireEvent.click(screen.getByRole('combobox', { name: '负责人' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: '选择负责人 快照负责人' }));
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      ownerIds: ['snap-1'],
      page: 1,
      pageSize: 10,
    }));

    mockedService.loadTodos.mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      pageSize: 10,
    });
    await chooseSelect('执行方', 'Coding 小队');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      templateId: 'todo_tpl_1',
      ownerIds: ['snap-1'],
      page: 1,
      pageSize: 10,
    }));
    expect(screen.getByRole('combobox', { name: '负责人' })).toHaveTextContent('快照负责人');
  });

  it('执行方与负责人组合筛选同时下发并回到第一页', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-1', userName: '测试用户' },
      { userId: 'u-2', userName: '另一位负责人' },
    ]);
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('执行方', 'Coding 小队');
    fireEvent.click(screen.getByRole('combobox', { name: '负责人' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: '选择负责人 另一位负责人' }));

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      templateId: 'todo_tpl_1',
      ownerIds: ['u-2'],
      page: 1,
      pageSize: 10,
    }));
    expect(mockedService.loadTodos.mock.calls.at(-1)?.[0]).not.toHaveProperty('botId');
  });

  it('创建待办提交执行方和人工负责人，不在前端自动 Run', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    fireEvent.click(screen.getByRole('button', { name: '发起待办' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: '发起待办' })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByRole('textbox', { name: '标题' }), {
      target: { value: ' 分析本周用户反馈 ' },
    });
    fireEvent.change(within(dialog).getByRole('textbox', { name: '正文' }), {
      target: { value: '输出问题分类和改进建议' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: '创建待办' }));

    await waitFor(() => expect(mockedService.addTodo).toHaveBeenCalledWith({
      spaceId: 10,
      title: '分析本周用户反馈',
      description: '输出问题分类和改进建议',
      executor: { type: 'bot_team', id: 'todo_tpl_1', revisionId: 'todo_tplv_1' },
      owner: { userId: 'u-1', userName: '测试用户' },
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(mockedService.startTodoRun).not.toHaveBeenCalled();
  });

  it('页面卸载后旧请求不会覆盖新页面的待办列表', async () => {
    let resolveOldRequest!: (page: TodoPage) => void;
    const oldRequest = new Promise<TodoPage>((resolve) => {
      resolveOldRequest = resolve;
    });
    mockedService.loadTodos.mockReturnValueOnce(oldRequest);

    const firstPage = render(<LabTodosPage />);
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledTimes(1));
    firstPage.unmount();
    resetTodoStore();

    const currentTodo = { ...runningTodo, todoId: 'todo-current', title: '新页面待办' };
    mockedService.loadTodos.mockResolvedValueOnce({
      items: [currentTodo],
      total: 1,
      page: 1,
      pageSize: 10,
    });
    render(<LabTodosPage />);
    expect(await screen.findByText('新页面待办')).toBeInTheDocument();

    await act(async () => {
      resolveOldRequest({ items: [], total: 0, page: 1, pageSize: 10 });
      await oldRequest;
    });

    expect(screen.getByText('新页面待办')).toBeInTheDocument();
  });

  it('从 Dima 多选导入并携带稳定来源身份', async () => {
    mockedService.loadTodoSourceProjects.mockResolvedValue([{ id: 'P1', name: '支付项目', kind: 'project' }]);
    mockedService.loadTodoSourceWorkItems.mockResolvedValue([{
      id: '2026112000000000001',
      projectId: 'P1',
      category: 'req',
      title: '优化支付体验',
      status: '处理中',
    }]);
    mockedService.loadTodoSourceDraft.mockResolvedValue({
      sourceType: 'dima',
      projectId: 'P1',
      workItemId: '2026112000000000001',
      category: 'req',
      title: '优化支付体验',
      description: '原始需求描述',
      sourceUrl: 'https://dima.example/items/2026112000000000001',
      sourceUpdatedAt: '2026-11-20T12:00:00Z',
      metadata: { processor_name: '张三', priority: '高' },
    });
    mockedService.importTodoDimaItems.mockResolvedValue([{
      sourceWorkItemId: '2026112000000000001',
      status: 'imported',
      todoId: 'todo-dima-1',
      productRuntimeStatus: 'ready',
      retryable: false,
    }]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: '从 Dima 导入' })).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('combobox', { name: '选择 Dima 空间或项目' }));
    fireEvent.click(await screen.findByRole('option', { name: '支付项目' }));
    await waitFor(() => expect(mockedService.loadTodoSourceWorkItems).toHaveBeenCalledWith('P1'));
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: '选择 优化支付体验' }));
    await waitFor(() => expect(mockedService.loadTodoSourceDraft).toHaveBeenCalledWith('P1', '2026112000000000001'));
    fireEvent.click(within(dialog).getByRole('button', { name: '导入 1 个待办' }));

    await waitFor(() => expect(mockedService.importTodoDimaItems).toHaveBeenCalledWith({
      spaceId: 10,
      executor: { type: 'bot_team', id: 'todo_tpl_1', revisionId: 'todo_tplv_1' },
      owner: { userId: 'u-1', userName: '测试用户' },
      items: [{
        title: '优化支付体验',
        description: '原始需求描述',
        source: {
          type: 'dima',
          containerId: 'P1',
          itemId: '2026112000000000001',
          url: 'https://dima.example/items/2026112000000000001',
          updatedAt: '2026-11-20T12:00:00Z',
          metadata: { processor_name: '张三', priority: '高' },
        },
      }],
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledWith({
      spaceId: 10,
      page: 1,
      pageSize: 10,
    }));
  });

  it('Dima 来源失败时展示可恢复错误且不执行导入', async () => {
    mockedService.loadTodoSourceProjects.mockRejectedValue(new Error('provider detail'));
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Dima 空间与项目加载失败，请重试。');
    expect(within(dialog).getByRole('button', { name: '重新加载项目' })).toBeInTheDocument();
    expect(mockedService.importTodoDimaItems).not.toHaveBeenCalled();
  });

  it('可进入 Bot 小队和自动化独立工作区', async () => {
    const { rerender } = render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: 'Bot 小队' }));
    expect(await screen.findByRole('heading', { name: 'Bot 小队' })).toBeInTheDocument();
    expect(mockedService.loadBotTeams).toHaveBeenCalledWith(10, 'active');

    fireEvent.click(screen.getByRole('button', { name: '返回待办' }));
    rerender(<LabTodosPage />);
    fireEvent.click(await screen.findByRole('button', { name: '自动化' }));
    expect(await screen.findByRole('heading', { name: '自动化' })).toBeInTheDocument();
    expect(mockedService.loadTodoAutoImportRules).toHaveBeenCalledWith(10);

    const createAutomation = await screen.findByRole('button', { name: '创建自动化' });
    expect(createAutomation).toBeEnabled();
    fireEvent.click(createAutomation);
    const automationDialog = await screen.findByRole('dialog');
    await chooseSelect('选择待办执行方', 'Coding 小队');
    await chooseSelect('选择自动化 Bot', '写作助手');
    expect(within(automationDialog).getByRole('combobox', { name: '选择待办执行方' })).toHaveTextContent('Coding 小队');
    expect(within(automationDialog).getByRole('combobox', { name: '选择自动化 Bot' })).toHaveTextContent('写作助手');
    fireEvent.click(
      within(within(automationDialog).getByRole('group', { name: '执行频率输入方式' }))
        .getByRole('button', { name: '固定间隔' }),
    );
    expect(within(automationDialog).getByRole('spinbutton', { name: '执行间隔（秒）' })).toHaveValue(1800);
    expect(within(automationDialog).getByText('每 1800 秒触发一次。')).toBeInTheDocument();
  });

  it('当前空间没有可选 Bot 或小队时仍可进入自动化创建', async () => {
    mockedService.loadTodoBots.mockResolvedValue([]);
    mockedService.loadBotTeams.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100 });

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '自动化' }));

    const createAutomation = await screen.findByRole('button', { name: '创建自动化' });
    expect(createAutomation).toBeEnabled();
    fireEvent.click(createAutomation);

    const automationDialog = await screen.findByRole('dialog');
    expect(within(automationDialog).getByRole('combobox', { name: '选择待办执行方' })).toBeDisabled();
    expect(within(automationDialog).getByRole('combobox', { name: '选择自动化 Bot' })).toBeDisabled();
    expect(within(automationDialog).getByRole('button', { name: '保存' })).toBeDisabled();
  });

  it('点击表格行进入独立待办详情页', async () => {
    render(<LabTodosPage />);
    const row = await screen.findByRole('row', { name: /编写实施方案/ });
    fireEvent.click(row);
    expect(mockedHistory.push).toHaveBeenCalledWith('/lab/todos/todo-1');
  });
});
