/** @jest-environment jsdom */
import type { TodoRecord } from '@/domain/todos/models';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import LabTodosPage from '@/pages/Lab/Todos';
import * as todoService from '@/services/todos/todoService';
import type { TodoPage } from '@/services/todos/todoService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import { useTodoStore } from '@/stores/todoStore';
import * as errorToast from '@/utils/errorToast';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { history } from '@umijs/max';

const mockPersonalSpace = {
  spaceId: 10,
  spaceCode: 'personal-u-1',
  spaceName: '测试用户的个人空间',
  spaceType: 'PERSONAL' as const,
  memberCount: 1,
  gmtModified: '2026-11-10T00:00:00Z',
};

const mockTeamSpace = {
  spaceId: 11,
  spaceCode: 'team-11',
  spaceName: '协作空间',
  spaceType: 'TEAM' as const,
  memberCount: 2,
  gmtModified: '2026-11-11T00:00:00Z',
};

let mockTodoListSearch = '';

jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: () => ({ pathname: '/lab/todos', search: mockTodoListSearch }),
}));

jest.mock('@/hooks/useHumanIdentity', () => ({
  useHumanIdentity: jest.fn(() => ({
    identity: { userId: 'u-1', displayName: '测试用户', online: true },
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
  reportTodoUserActionInBackground: jest.fn(),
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
const mockedUseHumanIdentity = jest.mocked(useHumanIdentity);
const mockedErrorToast = jest.mocked(errorToast);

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
  sourceImportMode: 'automatic',
  completedAt: '2026-11-22T03:04:00Z',
};

const autoImportRuleOf = (createdBy: string) => ({
  ruleId: `rule-${createdBy}`,
  spaceId: 10,
  name: createdBy === 'u-1' ? '我的周期导入' : '同事的周期导入',
  sourceContainerIds: ['W1'],
  filterText: '只导入高优任务',
  botId: 'todo_tpl_1',
  schedulerBotId: 'bot-owned:u-1',
  triggerIntervalSeconds: 1800,
  scheduleType: 'cron' as const,
  cronExpression: '*/30 * * * *',
  timeoutSecs: 1800,
  status: 'enabled' as const,
  createdBy,
  cursorUpdatedAt: '2026-12-07T03:00:00Z',
  createdAt: '2026-11-25T07:00:00Z',
  updatedAt: '2026-11-25T08:00:00Z',
});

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

const createdBotTeamRecord = {
  ...publishedBotTeam,
  botTeamId: 'todo_tpl_new',
  name: '新小队',
  description: '新小队描述',
  publishedRevisionId: 'todo_tplv_new',
  createdAt: '2026-12-11T09:00:00Z',
  updatedAt: '2026-12-11T09:00:00Z',
};

const createdBotTeamDetail = {
  botTeam: createdBotTeamRecord,
  revisions: [
    {
      botTeamRevisionId: 'todo_tplv_new',
      botTeamId: 'todo_tpl_new',
      revisionNo: 1,
      name: '新小队',
      description: '新小队描述',
      nodes: [
        {
          code: 'node_1',
          name: '节点 1',
          botIds: ['bot-owned:u-1'],
          approvalRequired: false,
          completionGate: '',
          gateFailureAction: 'human_intervention' as const,
          stageInstruction: '',
        },
      ],
      definitionHash: 'hash-new',
      createdBy: 'u-1',
      publishedBy: 'u-1',
      publishedAt: '2026-12-11T09:00:00Z',
      createdAt: '2026-12-11T09:00:00Z',
      updatedAt: '2026-12-11T09:00:00Z',
    },
  ],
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

async function openBotTeamCreateEditor(name: string) {
  render(<LabTodosPage />);
  await screen.findByText('编写实施方案');
  fireEvent.click(screen.getByRole('button', { name: 'Bot 小队' }));
  await screen.findByRole('heading', { name: 'Bot 小队' });

  fireEvent.click(screen.getByRole('button', { name: '创建小队' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.change(within(dialog).getByRole('textbox', { name: '名称' }), {
    target: { value: name },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: '创建' }));

  fireEvent.click(await screen.findByRole('button', { name: '添加首个节点' }));
  fireEvent.click(screen.getByRole('checkbox', { name: '选择执行 Bot 写作助手' }));
  return screen.getByRole('button', { name: '创建并发布' });
}

beforeEach(() => {
  jest.clearAllMocks();
  mockTodoListSearch = '';
  mockedUseHumanIdentity.mockReturnValue({
    identity: { userId: 'u-1', displayName: '测试用户', online: true },
    status: 'ready',
  });
  localStorage.clear();
  resetTodoStore();
  useSpaceContextStore.getState().reset();
  useSpaceContextStore.setState({
    spaces: [mockPersonalSpace],
    currentSpaceId: mockPersonalSpace.spaceId,
    currentSpace: mockPersonalSpace,
    initialized: true,
    loading: false,
    error: undefined,
  });
  mockedService.loadTodoBots.mockResolvedValue([
    { id: 'bot-foreign:u-2', name: '他人助手', ownerId: 'u-2' },
    { id: 'bot-owned:u-1', name: '写作助手', ownerId: 'u-1' },
  ] as never);
  mockedService.loadTodoOwners.mockResolvedValue([
    { userId: 'u-1', userName: '测试用户' },
    { userId: 'u-2', userName: '其他成员' },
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
  it('复用全局空间直接加载待办，不查询 Todo 自己的空间列表', async () => {
    render(<LabTodosPage />);

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
    expect(mockedService.loadTodoSpaces).not.toHaveBeenCalled();
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
  });

  it('全局空间切换后加载新空间的待办', async () => {
    render(<LabTodosPage />);
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();

    act(() => {
      useSpaceContextStore.setState({
        spaces: [mockPersonalSpace, mockTeamSpace],
        currentSpaceId: mockTeamSpace.spaceId,
        currentSpace: mockTeamSpace,
      });
    });

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 11,
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
    expect(mockedService.loadTodoSpaces).not.toHaveBeenCalled();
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
    expect(within(table).getByRole('columnheader', { name: '更新时间' })).toBeInTheDocument();
    expect(within(table).queryByRole('columnheader', { name: '完成时间' })).not.toBeInTheDocument();
    expect(within(table).getAllByText('手动创建')).toHaveLength(2);
    expect(screen.getByRole('combobox', { name: '待办状态' })).toHaveTextContent('全部状态 (2)');
    expect(screen.getByRole('combobox', { name: '执行方' })).toHaveTextContent('全部执行方');
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('测试用户');
    expect(screen.getByRole('button', { name: '周期导入' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Bot 小队' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '从 Dima 导入' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '发起待办' })).toBeInTheDocument();
  });

  it('待办列表头部提供返回实验室的回退箭头', async () => {
    render(<LabTodosPage />);
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();

    const backToLab = screen.getByRole('button', { name: '返回' });
    fireEvent.click(backToLab);
    expect(mockedHistory.push).toHaveBeenCalledWith('/lab');
  });

  it('负责人下拉把当前登录用户排在首位、去重且保持其他负责人顺序', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
      { userId: 'u-3', userName: '成员三' },
      { userId: 'u-1', userName: '重复的测试用户' },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    await waitFor(() => expect(mockedService.loadTodoOwners).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('combobox', { name: '相关人' }));
    const options = await screen.findAllByRole('option');

    expect(options.map((option) => option.textContent)).toEqual([
      '测试用户',
      '其他成员',
      '成员三',
      '全部相关人',
    ]);
  });

  it('负责人下拉内搜索只展示匹配项，当前用户匹配时仍排第一', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
      { userId: 'u-3', userName: '成员三' },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    await waitFor(() => expect(mockedService.loadTodoOwners).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('combobox', { name: '相关人' }));
    const searchInput = await screen.findByRole('textbox', { name: '搜索相关人' });

    fireEvent.change(searchInput, { target: { value: '成员' } });
    await waitFor(() => {
      expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual(['其他成员', '成员三']);
    });
    expect(screen.queryByRole('option', { name: '测试用户' })).not.toBeInTheDocument();

    fireEvent.change(searchInput, { target: { value: '测试' } });
    await waitFor(() => {
      expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual(['测试用户']);
    });
  });

  it('已选中非当前负责人后仍保持选中值，重新打开时当前用户仍排第一', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('相关人', '其他成员');
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('其他成员');

    fireEvent.click(screen.getByRole('combobox', { name: '相关人' }));
    const options = await screen.findAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['测试用户', '其他成员', '全部相关人']);
  });

  it('当前用户不在权限候选人列表时不强行插入', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-3', userName: '成员三' },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    await waitFor(() => expect(mockedService.loadTodoOwners).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('combobox', { name: '相关人' }));
    const options = await screen.findAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['其他成员', '成员三', '全部相关人']);
    expect(screen.queryByRole('option', { name: '测试用户' })).not.toBeInTheDocument();
  });

  it('选择当前登录用户作为负责人后按其身份查询待办', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('相关人', '测试用户');
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('测试用户');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
  });

  it('清除负责人筛选后不携带 ownerId 查询', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('相关人', '其他成员');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-2',
      page: 1,
      pageSize: 10,
    }));

    await chooseSelect('相关人', '全部相关人');
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('全部相关人');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      page: 1,
      pageSize: 10,
    }));
  });

  it('长标题截断后悬浮仍展示完整标题', async () => {
    const longTitle =
      '这是一个用于验证列表截断展示的超长待办标题，悬浮时必须能完整读取';
    mockedService.loadTodos.mockResolvedValueOnce({
      items: [{ ...awaitingAcceptanceTodo, title: longTitle }],
      total: 1,
      page: 1,
      pageSize: 10,
    });

    render(<LabTodosPage />);
    const title = await screen.findByTitle(longTitle);
    expect(title).toHaveTextContent(longTitle);
    expect(title).toHaveClass('truncate');
  });

  it('Dima 待办展示来源、花名兜底和更新时间', async () => {
    const updatedAt = new Date(dimaTodo.updatedAt)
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
    expect(within(table).getByText('Dima 自动导入')).toBeInTheDocument();
    expect(within(table).getByText('测试用户')).toBeInTheDocument();
    expect(within(table).getByText(updatedAt)).toBeInTheDocument();
  });

  it('状态和搜索条件进入后端查询，执行方重置到第一页', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('待办状态', '进行中');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      status: 'in_progress',
      page: 1,
      pageSize: 10,
    }));

    fireEvent.change(screen.getByRole('textbox', { name: '搜索待办' }), { target: { value: '会议' } });
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      keyword: '会议',
      status: 'in_progress',
      page: 1,
      pageSize: 10,
    }));

    await chooseSelect('执行方', 'Coding 小队');
    expect(screen.getByRole('combobox', { name: '执行方' })).toHaveTextContent('Coding 小队');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      keyword: '会议',
      status: 'in_progress',
      templateId: 'todo_tpl_1',
      page: 1,
      pageSize: 10,
    }));
    expect(await screen.findByText('编写实施方案')).toBeInTheDocument();
    expect(mockedService.loadTodos.mock.calls.at(-1)?.[0]).not.toHaveProperty('botId');

    await chooseSelect('相关人', '其他成员');
    expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('其他成员');
    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      keyword: '会议',
      status: 'in_progress',
      templateId: 'todo_tpl_1',
      relatedUserId: 'u-2',
      page: 1,
      pageSize: 10,
    }));
  });

  it('从 URL 恢复列表筛选、分页，并在进入详情时保留', async () => {
    mockTodoListSearch = '?keyword=meeting&status=in_progress&executor=bot_team%3Atodo_tpl_1&related_user_id=u-2&page=2&page_size=20';

    render(<LabTodosPage />);

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      keyword: 'meeting',
      status: 'in_progress',
      templateId: 'todo_tpl_1',
      relatedUserId: 'u-2',
      page: 2,
      pageSize: 20,
    }));
    expect(screen.getByRole('textbox', { name: '搜索待办' })).toHaveValue('meeting');
    expect(screen.getByRole('combobox', { name: '待办状态' })).toHaveTextContent('进行中');
    await waitFor(() => {
      expect(screen.getByRole('combobox', { name: '执行方' })).toHaveTextContent('Coding 小队');
      expect(screen.getByRole('combobox', { name: '相关人' })).toHaveTextContent('其他成员');
    });

    fireEvent.click(await screen.findByRole('row', { name: /编写实施方案/ }));
    expect(mockedHistory.push).toHaveBeenCalledWith(
      '/lab/todos/todo-1?keyword=meeting&status=in_progress&executor=bot_team%3Atodo_tpl_1&related_user_id=u-2&page=2&page_size=20',
    );
  });

  it('修改筛选时同步列表 URL', async () => {
    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    await chooseSelect('待办状态', '进行中');
    await chooseSelect('相关人', '其他成员');

    await waitFor(() => expect(mockedHistory.replace).toHaveBeenLastCalledWith(
      '/lab/todos?status=in_progress&related_user_id=u-2',
    ));
  });

  it('分页区展示总条数与每页条数下拉，切换后重置到第一页并按新条数查询', async () => {
    mockTodoListSearch = '?page=2&status=in_progress';

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');

    expect(screen.getByText(/共 2 条/)).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '每页条数' })).toHaveTextContent('10 条/页');

    await chooseSelect('每页条数', '20 条/页');

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      status: 'in_progress',
      page: 1,
      pageSize: 20,
    }));
    expect(screen.getByRole('combobox', { name: '每页条数' })).toHaveTextContent('20 条/页');
    await waitFor(() => expect(mockedHistory.replace).toHaveBeenLastCalledWith(
      '/lab/todos?status=in_progress&related_user_id=u-1&page_size=20',
    ));
  });

  it('URL 中不支持的每页条数回退为默认 10', async () => {
    mockTodoListSearch = '?page_size=15';

    render(<LabTodosPage />);

    await waitFor(() => expect(mockedService.loadTodos).toHaveBeenLastCalledWith({
      spaceId: 10,
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
    expect(screen.getByRole('combobox', { name: '每页条数' })).toHaveTextContent('10 条/页');
    await waitFor(() => expect(mockedHistory.replace).toHaveBeenLastCalledWith('/lab/todos?related_user_id=u-1'));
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

  it('Dima 已导入的工作项仅作标识且不可选择', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([{ userId: 'u-1', userName: '测试用户' }]);
    mockedService.loadTodoSourceProjects.mockResolvedValue([{ id: 'P1', name: '支付项目', kind: 'project' }]);
    mockedService.loadTodoSourceWorkItems.mockResolvedValue([
      {
        id: '2026112000000000001',
        projectId: 'P1',
        category: 'req',
        title: '新需求',
        status: '处理中',
      },
      {
        id: '2026112000000000002',
        projectId: 'P1',
        category: 'req',
        title: '已导入需求',
        status: '处理中',
        alreadyImported: true,
      },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('combobox', { name: '选择 Dima 空间或项目' }));
    fireEvent.click(await screen.findByRole('option', { name: '支付项目' }));
    await screen.findByText('已导入需求');

    expect(within(dialog).getByRole('checkbox', { name: '已导入 已导入需求' })).toBeDisabled();
    expect(within(dialog).getByRole('checkbox', { name: '选择 新需求' })).toBeEnabled();
  });

  it('从 Dima 多选导入并携带稳定来源身份', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
    ]);
    mockedService.loadTodoSourceProjects.mockResolvedValue([{ id: 'P1', name: '支付项目', kind: 'project' }]);
    mockedService.loadTodoSourceWorkItems.mockResolvedValue([{
      id: '2026112000000000001',
      projectId: 'P1',
      category: 'req',
      title: '优化支付体验',
      status: '处理中',
      priorityName: '中',
      sourceUrl: 'https://dima.example/items/2026112000000000001',
      createdAt: '2026-11-20 08:00:00',
      alreadyImported: false,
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
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('测试用户');
    await chooseSelect('选择导入待办负责人', '其他成员');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('其他成员');

    fireEvent.click(within(dialog).getByRole('combobox', { name: '选择 Dima 空间或项目' }));
    fireEvent.click(await screen.findByRole('option', { name: '支付项目' }));
    await waitFor(() => expect(mockedService.loadTodoSourceWorkItems).toHaveBeenCalledWith('P1', { spaceId: 10 }));
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: '选择 优化支付体验' }));
    await waitFor(() => expect(mockedService.loadTodoSourceDraft).toHaveBeenCalledWith('P1', '2026112000000000001'));
    fireEvent.click(within(dialog).getByRole('button', { name: '导入 1 个待办' }));

    await waitFor(() => expect(mockedService.importTodoDimaItems).toHaveBeenCalledWith({
      spaceId: 10,
      executor: { type: 'bot_team', id: 'todo_tpl_1', revisionId: 'todo_tplv_1' },
      owner: { userId: 'u-2', userName: '其他成员' },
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
      relatedUserId: 'u-1',
      page: 1,
      pageSize: 10,
    }));
  });

  it('Dima 导入时展示创建时间和优先级并禁选已导入项', async () => {
    mockedService.loadTodoSourceProjects.mockResolvedValue([{ id: 'P1', name: '支付项目', kind: 'project' }]);
    mockedService.loadTodoSourceWorkItems.mockResolvedValue([
      {
        id: '2026112000000000001',
        projectId: 'P1',
        category: 'req',
        title: '已导入需求',
        status: '处理中',
        priorityName: '中',
        sourceUrl: 'https://dima.example/items/2026112000000000001',
        createdAt: '2026-11-20 08:00:00',
        alreadyImported: true,
      },
      {
        id: '2026112000000000002',
        projectId: 'P1',
        category: 'bug',
        title: '未导入缺陷',
        status: '待处理',
        priorityName: '高',
        sourceUrl: 'https://dima.example/items/2026112000000000002',
        createdAt: '2026-11-20 09:00:00',
        alreadyImported: false,
      },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');
    await waitFor(() => expect(mockedService.loadTodoSourceProjects).toHaveBeenCalledTimes(1));
    fireEvent.click(within(dialog).getByRole('combobox', { name: '选择 Dima 空间或项目' }));
    fireEvent.click(await screen.findByRole('option', { name: '支付项目' }));
    await screen.findByRole('table', { name: 'Dima 工作项列表' });

    expect(within(dialog).getByText('优先级')).toBeInTheDocument();
    expect(within(dialog).getAllByText('中').length).toBeGreaterThan(0);
    expect(within(dialog).getByText('未导入缺陷').closest('a')).toHaveAttribute(
      'href',
      'https://dima.example/items/2026112000000000002',
    );
    expect(within(dialog).getByRole('checkbox', { name: '已导入 已导入需求' })).toBeDisabled();
    expect(within(dialog).getByRole('checkbox', { name: '选择 未导入缺陷' })).toBeEnabled();
  });

  it('Dima 导入状态筛选支持切换未导入和已导入', async () => {
    mockedService.loadTodoSourceProjects.mockResolvedValue([{ id: 'P1', name: '支付项目', kind: 'project' }]);
    mockedService.loadTodoSourceWorkItems.mockResolvedValue([
      {
        id: '2026112000000000001',
        projectId: 'P1',
        category: 'req',
        title: '已导入需求',
        status: '处理中',
        alreadyImported: true,
      },
      {
        id: '2026112000000000002',
        projectId: 'P1',
        category: 'bug',
        title: '未导入缺陷',
        status: '待处理',
        alreadyImported: false,
      },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('combobox', { name: '选择 Dima 空间或项目' }));
    fireEvent.click(await screen.findByRole('option', { name: '支付项目' }));
    await within(dialog).findByRole('table', { name: 'Dima 工作项列表' });
    const requestCount = mockedService.loadTodoSourceWorkItems.mock.calls.length;

    fireEvent.click(within(dialog).getByRole('button', { name: '未导入 1' }));
    expect(within(dialog).getByText('未导入缺陷')).toBeInTheDocument();
    expect(within(dialog).queryByText('已导入需求')).not.toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: '已导入 1' }));
    expect(within(dialog).getByText('已导入需求')).toBeInTheDocument();
    expect(within(dialog).queryByText('未导入缺陷')).not.toBeInTheDocument();
    expect(mockedService.loadTodoSourceWorkItems.mock.calls.length).toBe(requestCount);
  });

  it('Dima 导入每次打开都默认当前登录用户，不复用上次负责人选择', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('测试用户');

    await chooseSelect('选择导入待办负责人', '其他成员');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('其他成员');

    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('测试用户');
  });

  it('不同登录用户打开 Dima 导入弹窗时各自默认自身', async () => {
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
      { userId: 'u-3', userName: '用户C' },
    ]);

    const view = render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    let dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('测试用户');
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    mockedUseHumanIdentity.mockReturnValue({
      identity: { userId: 'u-3', displayName: '用户C', online: true },
      status: 'ready',
    });
    view.rerender(<LabTodosPage />);
    await waitFor(() => expect(mockedService.loadTodoOwners).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('用户C');
  });

  it('登录身份晚到时仍以当前登录用户为默认负责人', async () => {
    mockedUseHumanIdentity.mockReturnValue({ identity: null, status: 'loading' });
    mockedService.loadTodoOwners.mockResolvedValue([
      { userId: 'u-2', userName: '其他成员' },
      { userId: 'u-1', userName: '测试用户' },
    ]);

    const view = render(<LabTodosPage />);
    expect(screen.queryByText('编写实施方案')).not.toBeInTheDocument();
    expect(mockedService.loadTodos).not.toHaveBeenCalled();

    mockedUseHumanIdentity.mockReturnValue({
      identity: { userId: 'u-1', displayName: '测试用户', online: true },
      status: 'ready',
    });
    view.rerender(<LabTodosPage />);

    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '从 Dima 导入' }));
    const dialog = await screen.findByRole('dialog');

    await waitFor(() =>
      expect(within(dialog).getByRole('combobox', { name: '选择导入待办负责人' })).toHaveTextContent('测试用户'),
    );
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

  it('可进入 Bot 小队和周期导入独立工作区', async () => {
    const { rerender } = render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: 'Bot 小队' }));
    expect(await screen.findByRole('heading', { name: 'Bot 小队' })).toBeInTheDocument();
    expect(mockedService.loadBotTeams).toHaveBeenCalledWith(10, 'active');
    const botTeamTable = screen.getByRole('table', { name: 'Bot 小队列表' });
    expect(within(botTeamTable).getAllByText('测试用户')).toHaveLength(2);
    expect(within(botTeamTable).queryByText('u-1')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '返回待办' }));
    rerender(<LabTodosPage />);
    fireEvent.click(await screen.findByRole('button', { name: '周期导入' }));
    expect(await screen.findByRole('heading', { name: '周期导入' })).toBeInTheDocument();
    expect(mockedService.loadTodoAutoImportRules).toHaveBeenCalledWith(10);

    const createAutomation = await screen.findByRole('button', { name: '创建周期导入' });
    expect(createAutomation).toBeEnabled();
    fireEvent.click(createAutomation);
    const automationDialog = await screen.findByRole('dialog');
    await chooseSelect('选择待办执行方', 'Coding 小队');
    await chooseSelect('选择导入 Bot', '写作助手');
    expect(within(automationDialog).getByRole('combobox', { name: '选择待办执行方' })).toHaveTextContent('Coding 小队');
    expect(within(automationDialog).getByRole('combobox', { name: '选择导入 Bot' })).toHaveTextContent('写作助手');
    fireEvent.click(
      within(within(automationDialog).getByRole('group', { name: '执行频率输入方式' }))
        .getByRole('button', { name: '固定间隔' }),
    );
    expect(within(automationDialog).getByRole('spinbutton', { name: '执行间隔（秒）' })).toHaveValue(1800);
    expect(within(automationDialog).getByText('每 1800 秒触发一次。')).toBeInTheDocument();
  });

  it('空间成员可见他人周期导入，但编辑和启停仅创建者可操作', async () => {
    mockedService.loadTodoAutoImportRules.mockResolvedValue([
      autoImportRuleOf('u-1'),
      autoImportRuleOf('u-2'),
    ]);

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '周期导入' }));

    const automationTable = await screen.findByRole('table', { name: 'Dima 周期导入列表' });
    expect(within(automationTable).getByText('我的周期导入')).toBeInTheDocument();
    expect(within(automationTable).getByText('同事的周期导入')).toBeInTheDocument();
    // 创建者花名来自空间成员名单；未知创建者回退为工号。
    expect(within(automationTable).getAllByText('其他成员')).toHaveLength(1);
    expect(within(automationTable).getAllByText('测试用户')).toHaveLength(1);

    const ownRow = await screen.findByRole('row', { name: /我的周期导入/ });
    const peerRow = await screen.findByRole('row', { name: /同事的周期导入/ });
    expect(within(ownRow).getByRole('button', { name: '编辑' })).toBeEnabled();
    expect(within(ownRow).getByRole('switch', { name: '停用 我的周期导入' })).toBeEnabled();
    expect(within(peerRow).queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(within(peerRow).getByText('仅创建者可编辑')).toBeInTheDocument();
    expect(
      within(peerRow).getByRole('switch', { name: '停用 同事的周期导入' }),
    ).toBeDisabled();
    expect(mockedService.updateTodoAutoImportRule).not.toHaveBeenCalled();
  });

  it('当前空间没有可选 Bot 或小队时仍可进入周期导入创建', async () => {
    mockedService.loadTodoBots.mockResolvedValue([]);
    mockedService.loadBotTeams.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 100 });

    render(<LabTodosPage />);
    await screen.findByText('编写实施方案');
    fireEvent.click(screen.getByRole('button', { name: '周期导入' }));

    const createAutomation = await screen.findByRole('button', { name: '创建周期导入' });
    expect(createAutomation).toBeEnabled();
    fireEvent.click(createAutomation);

    const automationDialog = await screen.findByRole('dialog');
    expect(within(automationDialog).getByRole('combobox', { name: '选择待办执行方' })).toBeDisabled();
    expect(within(automationDialog).getByRole('combobox', { name: '选择导入 Bot' })).toBeDisabled();
    expect(within(automationDialog).getByRole('button', { name: '保存' })).toBeDisabled();
  });

  it('点击表格行进入独立待办详情页', async () => {
    render(<LabTodosPage />);
    const row = await screen.findByRole('row', { name: /编写实施方案/ });
    fireEvent.click(row);
    expect(mockedHistory.push).toHaveBeenCalledWith('/lab/todos/todo-1?related_user_id=u-1');
  });

  it('创建 Bot 小队成功后自动返回列表并刷新，使新小队可见', async () => {
    let teams = [publishedBotTeam];
    mockedService.loadBotTeams.mockImplementation(async () => ({
      items: teams,
      total: teams.length,
      page: 1,
      pageSize: 100,
    }));
    mockedService.addBotTeam.mockImplementation(async () => {
      teams = [createdBotTeamRecord, ...teams];
      return createdBotTeamDetail;
    });

    const save = await openBotTeamCreateEditor('新小队');
    const callsBeforeSave = mockedService.loadBotTeams.mock.calls.length;
    fireEvent.click(save);

    await waitFor(() =>
      expect(mockedService.addBotTeam).toHaveBeenCalledWith(
        expect.objectContaining({ spaceId: 10, name: '新小队' }),
      ),
    );

    expect(await screen.findByRole('heading', { name: 'Bot 小队' })).toBeInTheDocument();
    const table = await screen.findByRole('table', { name: 'Bot 小队列表' });
    expect(within(table).getByText('新小队')).toBeInTheDocument();
    await waitFor(() =>
      expect(mockedService.loadBotTeams.mock.calls.length).toBeGreaterThan(callsBeforeSave),
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('创建 Bot 小队失败时停留在创建界面并保留已输入内容', async () => {
    mockedService.addBotTeam.mockRejectedValue(new Error('小队名称已存在'));

    const save = await openBotTeamCreateEditor('新小队');
    fireEvent.click(save);

    await waitFor(() =>
      expect(mockedErrorToast.safeReportError).toHaveBeenCalledWith(expect.any(Error), {
        title: 'Bot 小队创建失败',
      }),
    );
    expect(screen.getByRole('button', { name: '创建并发布' })).toBeInTheDocument();
    expect(screen.getByDisplayValue('新小队')).toBeInTheDocument();
    expect(screen.queryByRole('table', { name: 'Bot 小队列表' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Bot 小队' })).not.toBeInTheDocument();
  });
});
