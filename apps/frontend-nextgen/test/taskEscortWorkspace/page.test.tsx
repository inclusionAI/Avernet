/** @jest-environment jsdom */
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import type { ApprovalScope } from '@/hooks/approvalWorkbench';
import { useEditorAuthoringNavigation } from '@/hooks/taskEscortParity/useEditorAuthoringNavigation';
import TaskEscortPage from '@/pages/TaskEscort';
import { useTaskEscortDashboardAccess } from '@/hooks/taskEscortWorkspace/useTaskEscortDashboardAccess';
import { ApprovalWorkbench } from '@/pages/TaskEscort/ApprovalWorkbench';
import { Dashboard } from '@/pages/TaskEscort/Dashboard';
import { taskEscortService } from '@/services/taskEscort/taskEscortService';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { workflowCreationPermissionService } from '@/services/taskEscortParity/workflowCreationPermissionService';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';
import { navigationItems } from '@/shell/navigation';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { history } from '@umijs/max';
import { createMemoryHistory } from 'history';

const mockScope = {
  key: 'user-a:97',
  spaceId: '97',
  userId: 'user-a',
  ready: true,
  loading: false,
  error: undefined as string | undefined,
  retry: jest.fn(),
};
const mockLeafReads = jest.fn();
let mockEditorDirty = false;
function mockLeaf(name: string) {
  return function MockLeaf({ context }: { context: TaskEscortParityContext }) {
    const navigation = useEditorAuthoringNavigation(name === 'editor' && mockEditorDirty);
    mockLeafReads(name, context);
    return (
      <>
        <div data-testid="parity-leaf">
          {name}:{context.workflowId}:{context.query.runId}
        </div>
        {navigation.leave && (
          <div role="dialog" aria-label="未保存编辑">
            <button type="button" onClick={navigation.cancelLeave}>
              继续编辑
            </button>
            <button type="button" onClick={navigation.discardAndLeave}>
              放弃并离开
            </button>
          </div>
        )}
      </>
    );
  };
}
jest.mock('../../src/pages/TaskEscort/parity/overview/OverviewPage', () => ({ OverviewPage: mockLeaf('runs') }), {
  virtual: true,
});
jest.mock('../../src/pages/TaskEscort/parity/evolution/IssuePage', () => ({ IssuePage: mockLeaf('issues') }), {
  virtual: true,
});
jest.mock(
  '../../src/pages/TaskEscort/parity/evolution/ExperiencePage',
  () => ({ ExperiencePage: mockLeaf('experiences') }),
  { virtual: true },
);
jest.mock(
  '../../src/pages/TaskEscort/parity/editor/WorkflowEditorPage',
  () => ({ WorkflowEditorPage: mockLeaf('editor') }),
  { virtual: true },
);
jest.mock(
  '../../src/pages/TaskEscort/parity/management/ManagementPage',
  () => ({ ManagementPage: mockLeaf('settings') }),
  { virtual: true },
);
jest.mock('@/pages/TaskEscort/Dashboard', () => ({ Dashboard: jest.fn(() => <h1>数据大盘</h1>) }));
jest.mock('@/pages/TaskEscort/ApprovalWorkbench', () => ({
  ApprovalWorkbench: jest.fn(({ scope }: { scope: ApprovalScope }) => (
    <div data-testid="approval-workbench">approvals:{scope.workflowId}:{scope.key}:{String(scope.ready)}</div>
  )),
}));
jest.mock('@umijs/max', () => {
  const router = require('history').createMemoryHistory();
  const React = require('react');
  return {
    history: router,
    useLocation: () =>
      React.useSyncExternalStore(
        (notify: () => void) => router.listen(notify),
        () => router.location,
      ),
  };
});
jest.mock('@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope', () => ({
  useTaskEscortWorkspaceScope: () => mockScope,
}));
jest.mock('@/hooks/taskEscortWorkspace/useTaskEscortDashboardAccess', () => ({
  useTaskEscortDashboardAccess: jest.fn(() => 'allowed'),
}));
jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('@/services/taskEscort/taskEscortService', () => ({
  taskEscortService: {
    listWorkflows: jest.fn(),
    listFlowRuns: jest.fn(),
    getFlowRun: jest.fn(),
  },
}));
jest.mock('@/services/taskEscortParity/workspaceService', () => ({ readTaskEscortWorkflows: jest.fn() }));
jest.mock('@/hooks/taskEscortParity/useWorkflowCreationBots', () => ({
  useWorkflowCreationBots: jest.fn(() => ({
    options: [{ id: 'bot-a', name: '发布助手' }],
    loading: false, error: undefined, ready: true, retry: jest.fn(),
  })),
}));
jest.mock('@/services/taskEscortParity/workflowCreationPermissionService', () => ({
  workflowCreationPermissionService: { grant: jest.fn() },
}));
Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.scrollIntoView ??= () => undefined;
jest.mock('@/services/taskEscortParity/workflowAuthoringService', () => ({
  workflowAuthoringService: { createBlank: jest.fn() },
}));
const read = jest.mocked(readTaskEscortWorkflows);
const dashboardAccess = jest.mocked(useTaskEscortDashboardAccess);
const rows = [{ id: 'real-a', title: '真实工作流 A', runCount: 0, lastStatus: 'succeeded', ownerId: 'owner-a' }];
const workspaceLabels = ['数据大盘', '运行概览', '问题与优化', '可复用经验', '工作台', '编辑器', '管理设置'];
const items = [
  ['dashboard', '数据大盘'],
  ['runs', '运行概览'],
  ['issues', '问题与优化'],
  ['experiences', '可复用经验'],
  ['editor', '编辑器'],
  ['settings', '管理设置'],
];

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(workflowCreationPermissionService.grant).mockResolvedValue(undefined);
  dashboardAccess.mockReturnValue('allowed');
  mockEditorDirty = false;
  Object.assign(mockScope, { key: 'user-a:97', spaceId: '97', userId: 'user-a', ready: true, loading: false, error: undefined });
  read.mockResolvedValue(rows);
  localStorage.clear();
  history.replace('/evolution-factory/task-escort');
});

function expectNoSecondarySidebar(container: HTMLElement) {
  expect(container.querySelector('.guard-sidebar, .guard-brand, .guard-sidebar-resize')).toBeNull();
  expect(screen.queryByRole('navigation', { name: '工作流导航' })).not.toBeInTheDocument();
  expect(screen.queryByRole('separator')).not.toBeInTheDocument();
  expect(container.querySelector('[style*="--guard-sidebar-width"]')).toBeNull();
}

function expectIntroductionShell(container: HTMLElement) {
  expectNoSecondarySidebar(container);
  expect(screen.getByRole('heading', { name: '工作流', level: 1 })).toBeInTheDocument();
  expect(screen.getByText(/围绕工作流的每一次执行，完成「观测 → 诊断 → 优化 → 验证」/)).toBeInTheDocument();
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox', { name: /切换工作流/ })).not.toBeInTheDocument();
  expect(container.querySelector('.workspace-context-header')).toBeNull();
  expect(screen.queryByText('0 次运行')).not.toBeInTheDocument();
  expect(screen.queryByText('owner-a')).not.toBeInTheDocument();
}

const navigationCases = [
  { id: 'workbench', heading: '工作流', selectedLabels: ['工作台'] },
  { id: 'dashboard', heading: '数据大盘', selectedLabels: ['数据大盘'] },
  ...items.slice(1).map(([id, label]) => ({ id, heading: '工作流', selectedLabels: [label] })),
];
it.each(navigationCases.flatMap((entry) => [false, true].map((legacy) => ({ ...entry, legacy }))))(
  '$id legacy=$legacy has the shared header and horizontal workflow tabs, never a secondary sidebar',
  async ({ id, heading, selectedLabels, legacy }) => {
    history.replace(`/evolution-factory/task-escort?view=${id}${legacy ? '&demo=1' : ''}`);
    const { container } = render(<TaskEscortPage />);
    await screen.findByText('0 次运行');
    expect(read).toHaveBeenCalledTimes(1);
    expectNoSecondarySidebar(container);
    expect(screen.getByRole('heading', { name: heading, level: 1 })).toBeInTheDocument();
    expect(screen.getByText(/围绕工作流的每一次执行，完成「观测 → 诊断 → 优化 → 验证」/)).toBeInTheDocument();
    const nav = screen.getByRole('tablist', { name: '工作流导航' });
    const tabs = within(nav).getAllByRole('tab');
    expect(tabs).toHaveLength(7);
    workspaceLabels.forEach((label, index) => expect(tabs[index]).toHaveAccessibleName(label));
    expect(within(nav).getByRole('tab', { name: '数据大盘' })).toBeInTheDocument();
    expect(
      within(nav)
        .queryAllByRole('tab', { selected: true })
        .map((tab) => tab.textContent?.trim()),
    ).toEqual(selectedLabels);
    expect(within(nav).getByRole('tab', { name: '工作台' })).toBeEnabled();
    expect(within(nav).getByRole('tab', { name: '工作台' }).textContent?.trim()).toBe('工作台');
    expect(taskEscortService.listWorkflows).not.toHaveBeenCalled();
    expect(taskEscortService.listFlowRuns).not.toHaveBeenCalled();
    const root = container.querySelector('.task-escort-workspace-root')!;
    expect(root.textContent).not.toMatch(/DEMO|无工作流|演示|合成|研发效能|真实只读|护航工作台/i);
    expect(screen.getByRole('button', { name: '产品导航' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: '工作区' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('tab', { name: '进化任务' })).not.toBeInTheDocument();
  },
);

it.each(items.slice(1))('%s receives a real workflow context and truthful metadata', async (id) => {
  history.replace(`/evolution-factory/task-escort?view=${id}`);
  render(<TaskEscortPage />);
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent(`${id}:real-a:`);
  expect(screen.getByText('0 次运行')).toBeInTheDocument();
  expect(screen.getByText('owner-a')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: /切换工作流/ })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '新建工作流' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: '新建工作流' }));
  expect(screen.getByRole('dialog', { name: '新建工作流' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '空白工作流' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('missing metadata stays unknown instead of becoming fabricated totals, owners or statuses', async () => {
  read.mockResolvedValue([{ ...rows[0], runCount: null, ownerId: null, lastStatus: null }]);
  history.replace('/evolution-factory/task-escort?view=runs');
  render(<TaskEscortPage />);
  expect(await screen.findByText('运行次数未知')).toBeInTheDocument();
  expect(screen.getByText('最近状态未知')).toBeInTheDocument();
  expect(screen.queryByText('0 次运行')).not.toBeInTheDocument();
  expect(screen.queryByText(/负责人/)).not.toBeInTheDocument();
});

it.each(['view', 'tab'])('workbench deep links using %s open approvals for the selected workflow and preserve workflow focus when leaving', async (key) => {
  history.replace(`/evolution-factory/task-escort?${key}=workbench&workflowId=real-a&runId=actual-run`);
  render(<TaskEscortPage />);
  expect(await screen.findByTestId('approval-workbench')).toHaveTextContent('approvals:real-a:user-a:97:true');
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
  expect(mockLeafReads).not.toHaveBeenCalled();
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  await act(async () => {
    await read.mock.results.at(-1)!.value;
  });
  fireEvent.click(screen.getByRole('tab', { name: '可复用经验' }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('experiences:real-a:actual-run');
  expect(screen.queryByTestId('approval-workbench')).not.toBeInTheDocument();
});

it('navigation removes old demo but preserves host query/hash, and does not refetch generic samples', async () => {
  history.replace('/evolution-factory/task-escort?view=runs&demo=1&host=yes#detail');
  render(<TaskEscortPage />);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  for (const [id, label] of [...items.slice(1), ['workbench', '工作台']]) {
    fireEvent.click(screen.getByRole('tab', { name: label }));
    expect(new URLSearchParams(history.location.search).get('view')).toBe(id);
    expect(history.location.search).not.toContain('demo=');
    expect(history.location.search).toContain('host=yes');
    expect(history.location.hash).toBe('#detail');
    if (id === 'workbench') await screen.findByTestId('approval-workbench');
    else await screen.findByTestId('parity-leaf');
  }
  expect(read).toHaveBeenCalledTimes(1);
  expect(taskEscortService.listFlowRuns).not.toHaveBeenCalled();
});

it('dashboard keeps the actual legacy controller/scope, with sequential context navigation + workflow selection', async () => {
  let resolveWorkflows!: (workflows: typeof rows) => void;
  const workflows = new Promise<typeof rows>((resolve) => {
    resolveWorkflows = resolve;
  });
  read.mockReturnValue(workflows);
  history.replace('/evolution-factory/task-escort?view=dashboard');
  render(<TaskEscortPage />);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  // Wait for metadata, not just request dispatch, before capturing workflow-selection callbacks.
  await act(async () => {
    resolveWorkflows([...rows, { ...rows[0], id: 'real-b', title: 'B' }]);
    await workflows;
  });
  const props = jest.mocked(Dashboard).mock.calls.at(-1)![0] as unknown as {
    demo: { navigate: (page: 'workbench') => void; setWorkflowId: (id: string) => void };
    scope: unknown;
  };
  expect(props.scope).toBe(mockScope);
  act(() => {
    props.demo.navigate('workbench');
    props.demo.setWorkflowId('real-b');
  });
  expect(Object.fromEntries(new URLSearchParams(history.location.search))).toMatchObject({
    view: 'workbench',
    workflowId: 'real-b',
  });
  expect(await screen.findByTestId('approval-workbench')).toHaveTextContent('approvals:real-b:user-a:97:true');
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: '运行概览' }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-b:');
  expect(read).toHaveBeenCalledTimes(1);
});

it.each(['403 forbidden', '工作流列表格式无效'])(
  'metadata errors block leaves and retry truthfully: %s',
  async (message) => {
    history.replace('/evolution-factory/task-escort?view=runs');
    read.mockRejectedValueOnce(new Error(message));
    render(<TaskEscortPage />);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
    expect(await screen.findByTestId('parity-leaf')).toBeInTheDocument();
  },
);

it.each(items)(
  '%s shows introduction for a successfully loaded empty collection without mounting readers',
  async (id) => {
    read.mockResolvedValue([]);
    history.replace(`/evolution-factory/task-escort?view=${id}&period=30d&demo=1&keep=yes#detail`);
    const before = history.location;
    const { container } = render(<TaskEscortPage />);
    expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
    expectIntroductionShell(container);
    expect(screen.getByRole('button', { name: '创建第一个工作流' })).toBeEnabled();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
    expect(Dashboard).not.toHaveBeenCalled();
    expect(history.location).toBe(before);
    expect(screen.getByRole('button', { name: '产品导航' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '工作区' })).toBeDisabled();
    expect(screen.getByRole('region', { name: '工作流内容' }).textContent).not.toMatch(/DEMO|无工作流/i);
    expect(screen.queryByRole('button', { name: /示例|演示/ })).not.toBeInTheDocument();
  },
);

it('the global Task Escort entry opens product navigation and offers real creation when the list is empty', async () => {
  read.mockResolvedValue([]);
  history.push(navigationItems.find((item) => item.id === 'task-escort')!.path);
  render(<TaskEscortPage />);
  const create = await screen.findByRole('button', { name: '创建第一个工作流' });
  expect(screen.getByRole('button', { name: '产品导航' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: '工作区' })).toBeDisabled();
  expect(mockLeafReads).not.toHaveBeenCalled();
  fireEvent.click(create);
  expect(screen.getByRole('dialog', { name: '新建工作流' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '空白工作流' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '基于已有工作流' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'AI 生成' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(history.location.search).toBe('');
});

it('default entry distinguishes pending, failed, successfully empty and revoked identity without empty flashes', async () => {
  let resolve!: (value: typeof rows) => void;
  read.mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  const { rerender } = render(<TaskEscortPage />);
  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(Dashboard).not.toHaveBeenCalled();
  await act(async () => resolve([]));
  fireEvent.click(screen.getByRole('button', { name: '创建第一个工作流' }));
  Object.assign(mockScope, { ready: false, loading: true });
  rerender(<TaskEscortPage />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(screen.getByRole('status')).toBeInTheDocument();
  Object.assign(mockScope, { loading: false, error: '身份不可用' });
  rerender(<TaskEscortPage />);
  expect(screen.getByText('身份不可用')).toBeInTheDocument();
  Object.assign(mockScope, { error: undefined });
  rerender(<TaskEscortPage />);
  expect(screen.getByText('工作区尚未就绪')).toBeInTheDocument();
  expect(screen.queryByText('暂无可访问的工作流')).not.toBeInTheDocument();
  Object.assign(mockScope, { ready: true });
  read.mockRejectedValueOnce(new Error('403 forbidden'));
  rerender(<TaskEscortPage />);
  expect(await screen.findByText('403 forbidden')).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(Dashboard).not.toHaveBeenCalled();
  read.mockResolvedValueOnce([]);
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
});

it.each(['missing', ''])(
  'default entry retains invalid explicit selection workflowId=%j even on an empty list',
  async (id) => {
    read.mockResolvedValue([]);
    history.replace(`/evolution-factory/task-escort?workflowId=${id}&keep=yes#detail`);
    render(<TaskEscortPage />);
    expect(await screen.findByText(/所选工作流不存在或当前身份无权访问/)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
    expect(Dashboard).not.toHaveBeenCalled();
    expect(history.location.search).toContain('keep=yes');
    expect(history.location.hash).toBe('#detail');
  },
);

it('identity loading/failure blocks reads and retries the existing scope adapter', async () => {
  history.replace('/evolution-factory/task-escort?view=editor');
  Object.assign(mockScope, { ready: false, loading: true });
  const { rerender } = render(<TaskEscortPage />);
  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  Object.assign(mockScope, { loading: false, error: '身份不可用' });
  rerender(<TaskEscortPage />);
  expect(screen.getByText('身份不可用')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(mockScope.retry).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
});

it.each(items.slice(1))(
  '%s blocks inaccessible explicit workflow detail instead of mounting a fallback leaf',
  async (id) => {
    history.replace(
      `/evolution-factory/task-escort?view=${id}&workflowId=not-accessible&runId=old-run&analysisId=old-analysis&issueSignature=old-issue`,
    );
    render(<TaskEscortPage />);
    expect(await screen.findByText(/所选工作流不存在或当前身份无权访问/)).toBeInTheDocument();
    expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
    expect(mockLeafReads).not.toHaveBeenCalled();
    expect(screen.queryByText('0 次运行')).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /切换工作流/ })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(/所选工作流不存在或当前身份无权访问/)).toBeInTheDocument();
    expect(mockLeafReads).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('combobox', { name: /切换工作流/ }));
    fireEvent.click(await screen.findByRole('button', { name: /真实工作流 A/ }));
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent(`${id}:real-a:`);
    expect(history.location.search).not.toMatch(/runId|analysisId|issueSignature/);
  },
);

it.each(items)(
  '%s opens product navigation over real data and returns without rewriting selection, query or hash',
  async (id) => {
    const search = `?view=${id}&workflowId=real-a&runId=actual-run&analysisId=actual-analysis&nodeId=actual-node&period=30d&host=yes&host=other`;
    history.replace(`/evolution-factory/task-escort${search}#detail`);
    const { container } = render(<TaskEscortPage />);
    if (id === 'dashboard') await screen.findByRole('heading', { name: '数据大盘' });
    else await screen.findByTestId('parity-leaf');
    const readsBefore = mockLeafReads.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
    expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '产品导航' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '工作区' })).toBeEnabled();
    expect(new URLSearchParams(history.location.search).get('productNavigation')).toBe('1');
    const underlying = new URLSearchParams(history.location.search);
    underlying.delete('productNavigation');
    expect(underlying.toString()).toBe(search.slice(1));
    expect(history.location.hash).toBe('#detail');
    expect(container.textContent).not.toMatch(/DEMO|无工作流/i);
    expect(container.querySelector('.task-escort-workspace-root')).not.toHaveClass('task-escort-editor');
    expectIntroductionShell(container);
    expect(screen.getByRole('region', { name: '工作流内容' })).toHaveClass(
      'page-scroll',
      'task-escort-introduction-page',
    );
    expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
    expect(mockLeafReads).toHaveBeenCalledTimes(readsBefore);
    expect(read).toHaveBeenCalledTimes(1);
    expect(taskEscortService.listWorkflows).not.toHaveBeenCalled();
    expect(taskEscortService.listFlowRuns).not.toHaveBeenCalled();
    expect(workflowAuthoringService.createBlank).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '工作区' }));
    expect(history.location.search).toBe(search);
    expect(history.location.hash).toBe('#detail');
    const destination =
      id === 'dashboard' ? screen.getByRole('heading', { name: '数据大盘' }) : await screen.findByTestId('parity-leaf');
    expect(destination).toHaveTextContent(id === 'dashboard' ? '数据大盘' : `${id}:real-a:actual-run`);
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
    expect(container.querySelector('.task-escort-workspace-root')).toHaveClass(
      id === 'editor' ? 'task-escort-editor' : 'task-escort-workspace-root',
    );
  },
);

it('the global Task Escort entry opens the workspace when a workflow exists even with zero runs', async () => {
  const entry = navigationItems.find((item) => item.id === 'task-escort')!;
  history.push(entry.path);
  render(<TaskEscortPage />);
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
  expect(screen.getByRole('combobox', { name: /切换工作流/ })).toHaveTextContent('真实工作流 A');
  expect(screen.getByText('0 次运行')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '工作区' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('tab', { name: '运行概览' })).toHaveAttribute('aria-selected', 'true');

  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
  act(() => history.push(entry.path));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(history.location.search).toBe('');
  expect(read).toHaveBeenCalledTimes(1);
});

it.each(['', '?host=yes', '?demo=1'])(
  'a bare route with a successfully loaded nonempty collection enters the workspace directly: %s',
  async (search) => {
    history.replace(`${TASK_ESCORT_PATH}${search}#detail`);
    const before = history.location;
    const { container } = render(<TaskEscortPage />);
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
    expectNoSecondarySidebar(container);
    expect(history.location).toBe(before);
    expect(Dashboard).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '产品导航' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: '工作区' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('tab', { name: '运行概览' })).toHaveAttribute('aria-selected', 'true');
    expect(read).toHaveBeenCalledTimes(1);
    expect(workflowAuthoringService.createBlank).not.toHaveBeenCalled();
  },
);

it.each(['?productNavigation=1', '?productNavigation=1&host=yes'])(
  'an explicit guide on a route without a functional target still enters runs only on request: %s',
  async (search) => {
    history.replace(`${TASK_ESCORT_PATH}${search}#detail`);
    const before = history.location;
    const { container } = render(<TaskEscortPage />);
    await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
    expectIntroductionShell(container);
    expect(history.location).toBe(before);
    expect(Dashboard).not.toHaveBeenCalled();
    expect(mockLeafReads).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '工作区' }));
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
    const query = new URLSearchParams(history.location.search);
    expect(query.get('view')).toBe('runs');
    expect(query.has('productNavigation')).toBe(false);
    expect(query.get('host')).toBe(new URLSearchParams(search).get('host'));
    expect(history.location.hash).toBe('#detail');
    expect(read).toHaveBeenCalledTimes(1);
    expect(workflowAuthoringService.createBlank).not.toHaveBeenCalled();
  },
);

it.each(items.slice(1))('%s tab is reached only after explicitly leaving product navigation', async (id, label) => {
  history.replace(
    '/evolution-factory/task-escort?view=runs&workflowId=real-a&runId=actual-run&productNavigation=1&host=yes#detail',
  );
  const { container } = render(<TaskEscortPage />);
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  expectIntroductionShell(container);
  expect(screen.queryByRole('tab', { name: label })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '工作区' }));
  await screen.findByTestId('parity-leaf');
  fireEvent.click(within(screen.getByRole('tablist', { name: '工作流导航' })).getByRole('tab', { name: label }));
  expect(new URLSearchParams(history.location.search).has('productNavigation')).toBe(false);
  expect(new URLSearchParams(history.location.search).get('view')).toBe(id);
  expect(new URLSearchParams(history.location.search).get('workflowId')).toBe('real-a');
  expect(new URLSearchParams(history.location.search).get('runId')).toBe('actual-run');
  expect(history.location.search).toContain('host=yes');
  expect(history.location.hash).toBe('#detail');
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent(`${id}:real-a:actual-run`);
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
});

it.each([false, true])(
  'confirmed creation exits product navigation and opens the actual new workflow; empty=%s',
  async (empty) => {
    read.mockResolvedValueOnce(empty ? [] : rows);
    history.replace(
      `/evolution-factory/task-escort?view=runs${
        empty ? '' : '&workflowId=real-a&runId=actual-run'
      }&productNavigation=1&host=yes#detail`,
    );
    const created = { id: 'created-flow', title: '新工作流', version: '1.0.0', nodes: [] };
    jest.mocked(workflowAuthoringService.createBlank).mockResolvedValueOnce(created);
    render(<TaskEscortPage />);
    await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
    fireEvent.click(screen.getByRole('button', { name: empty ? '创建第一个工作流' : '新建工作流' }));
    expect(workflowAuthoringService.createBlank).not.toHaveBeenCalled();
    expect(workflowCreationPermissionService.grant).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: '工号' })).toHaveValue('user-a');
    fireEvent.change(screen.getByRole('textbox', { name: '工号' }), { target: { value: 'employee-42' } });
    fireEvent.keyDown(screen.getByRole('combobox', { name: '当前空间 Bot' }), { key: 'Enter' });
    fireEvent.click(await screen.findByRole('option', { name: /发布助手.*bot-a/ }));
    fireEvent.change(screen.getByRole('textbox', { name: '工作流 ID' }), { target: { value: created.id } });
    fireEvent.change(screen.getByRole('textbox', { name: '工作流名称' }), { target: { value: created.title } });
    read.mockResolvedValue([{ ...rows[0], ...created }]);
    fireEvent.click(screen.getByRole('button', { name: '创建' }));
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('editor:created-flow:');
    expect(workflowAuthoringService.createBlank).toHaveBeenCalledWith(
      { workflowId: created.id, title: created.title },
      { user_id: 'user-a' },
      expect.any(AbortSignal),
    );
    expect(workflowCreationPermissionService.grant).toHaveBeenCalledTimes(1);
    expect(workflowCreationPermissionService.grant).toHaveBeenCalledWith(
      created.id, { botOwnerId: 'employee-42', botId: 'bot-a' }, 'user-a', expect.any(AbortSignal),
    );
    expect(new URLSearchParams(history.location.search).has('productNavigation')).toBe(false);
    expect(new URLSearchParams(history.location.search).has('runId')).toBe(false);
    expect(history.location.search).toContain('host=yes');
    expect(history.location.hash).toBe('#detail');
    expect(read).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  },
);

it.each(['403 forbidden', '工作流列表格式无效'])(
  'manual guide marker never masks workflow read failure: %s',
  async (message) => {
    read.mockRejectedValueOnce(new Error(message));
    history.replace('/evolution-factory/task-escort?view=runs&productNavigation=1');
    render(<TaskEscortPage />);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
    expect(Dashboard).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
    expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
  },
);

it.each(['missing', ''])('manual guide marker cannot hide inaccessible selection workflowId=%j', async (id) => {
  history.replace(`/evolution-factory/task-escort?productNavigation=1&workflowId=${id}`);
  render(<TaskEscortPage />);
  expect(await screen.findByText(/所选工作流不存在或当前身份无权访问/)).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(mockLeafReads).not.toHaveBeenCalled();
  expect(Dashboard).not.toHaveBeenCalled();
});

it('manual introduction never upgrades identity readiness and closes creation on identity revocation', async () => {
  history.replace('/evolution-factory/task-escort?productNavigation=1&workflowId=real-a');
  Object.assign(mockScope, { ready: false, loading: true });
  const { rerender } = render(<TaskEscortPage />);
  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  Object.assign(mockScope, { ready: true, loading: false });
  rerender(<TaskEscortPage />);
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  fireEvent.click(screen.getByRole('button', { name: '新建工作流' }));
  expect(screen.getByRole('dialog', { name: '新建工作流' })).toBeInTheDocument();
  Object.assign(mockScope, { ready: false, loading: false, error: '身份不可用' });
  rerender(<TaskEscortPage />);
  expect(screen.getByText('身份不可用')).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expect(mockLeafReads).not.toHaveBeenCalled();
  expect(Dashboard).not.toHaveBeenCalled();
  expect(workflowAuthoringService.createBlank).not.toHaveBeenCalled();
  Object.assign(mockScope, { error: undefined });
  rerender(<TaskEscortPage />);
  expect(screen.getByText('工作区尚未就绪')).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
});

it('opening product navigation from the dirty editor uses the existing history guard before changing layout', async () => {
  mockEditorDirty = true;
  history.replace('/evolution-factory/task-escort?view=editor&workflowId=real-a&runId=actual-run#detail');
  const { container } = render(<TaskEscortPage />);
  await screen.findByTestId('parity-leaf');
  const before = history.location;
  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  expect(history.location).toBe(before);
  expect(screen.getByRole('dialog', { name: '未保存编辑' })).toBeInTheDocument();
  expect(container.querySelector('.task-escort-workspace-root')).toHaveClass('task-escort-editor');
  expectNoSecondarySidebar(container);
  fireEvent.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(history.location).toBe(before);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  fireEvent.click(screen.getByRole('button', { name: '放弃并离开' }));
  expect(await screen.findByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
  expect(container.querySelector('.task-escort-workspace-root')).not.toHaveClass('task-escort-editor');
  expectIntroductionShell(container);
  expect(history.location.hash).toBe('#detail');
  expect(new URLSearchParams(history.location.search).get('runId')).toBe('actual-run');
});

it.each(['0', 'true', 'other'])('ignores unknown product-navigation marker values: %s', async (value) => {
  history.replace(`/evolution-factory/task-escort?view=runs&workflowId=real-a&productNavigation=${value}`);
  render(<TaskEscortPage />);
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
});

it.each(items.slice(1))(
  '%s has a real selected tab/panel association outside the workflow context bar',
  async (id, label) => {
    history.replace(`/evolution-factory/task-escort?view=${id}&workflowId=real-a`);
    render(<TaskEscortPage />);
    await screen.findByTestId('parity-leaf');
    const selected = screen.getByRole('tab', { name: label, selected: true });
    const panel = screen.getByRole('tabpanel', { name: label });
    expect(selected.id).not.toBe('');
    expect(panel.id).not.toBe('');
    expect(selected).toHaveAttribute('aria-controls', panel.id);
    expect(panel).toHaveAttribute('aria-labelledby', selected.id);
    expect(document.getElementById(selected.getAttribute('aria-controls')!)).toBe(panel);
    expect(within(panel).getByTestId('parity-leaf')).toHaveTextContent(`${id}:real-a:`);
    expect(panel).not.toContainElement(screen.getByRole('tablist', { name: '工作流导航' }));
    expect(panel).not.toContainElement(screen.getByRole('combobox', { name: /切换工作流/ }));
  },
);

it('enabled workbench opens the current workflow’s approvals, not issues, without fabricating pending totals', async () => {
  history.replace('/evolution-factory/task-escort?view=runs&workflowId=real-a&runId=actual-run&host=yes#detail');
  render(<TaskEscortPage />);
  await screen.findByTestId('parity-leaf');
  const workbench = screen.getByRole('tab', { name: '工作台' });
  expect(workbench).toBeEnabled();
  expect(workbench).not.toHaveAttribute('aria-describedby');
  expect(workbench.textContent?.trim()).toBe('工作台');
  const readsBefore = mockLeafReads.mock.calls.length;
  fireEvent.click(workbench);
  const panel = screen.getByRole('tabpanel', { name: '工作台' });
  expect(await within(panel).findByTestId('approval-workbench')).toHaveTextContent('approvals:real-a:user-a:97:true');
  expect(workbench).toHaveAttribute('aria-selected', 'true');
  expect(workbench).toHaveAttribute('aria-controls', panel.id);
  expect(panel).toHaveAttribute('aria-labelledby', workbench.id);
  expect(workbench.textContent?.trim()).toBe('工作台');
  expect(screen.queryByText(/待审批.*\d|\d.*待审批/)).not.toBeInTheDocument();
  expect(Object.fromEntries(new URLSearchParams(history.location.search))).toMatchObject({
    view: 'workbench', workflowId: 'real-a', runId: 'actual-run', host: 'yes',
  });
  expect(history.location.hash).toBe('#detail');
  expect(mockLeafReads).toHaveBeenCalledTimes(readsBefore);
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: /切换工作流，当前：真实工作流 A/ })).toBeEnabled();
  expect(read).toHaveBeenCalledTimes(1);
});

it.each(['loading', 'failed', 'empty', 'inaccessible'])('workbench never mounts an inbox when workflow metadata is %s', async (state) => {
  let resolveWorkflows!: (value: typeof rows) => void;
  let rejectWorkflows!: (reason: Error) => void;
  const workflows = new Promise<typeof rows>((resolve, reject) => {
    resolveWorkflows = resolve;
    rejectWorkflows = reject;
  });
  read.mockReturnValueOnce(workflows);
  const workflowQuery = state === 'empty' ? '' : '&workflowId=missing';
  history.replace(`/evolution-factory/task-escort?view=workbench${workflowQuery}&runId=actual-run&host=yes#detail`);
  const before = history.location;
  const { container } = render(<TaskEscortPage />);
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  expect(ApprovalWorkbench).not.toHaveBeenCalled();
  expect(screen.getByRole('status')).toHaveTextContent('正在读取工作流');
  if (state !== 'loading') {
    await act(async () => {
      if (state === 'failed') rejectWorkflows(new Error('workflow metadata unavailable'));
      else resolveWorkflows(state === 'empty' ? [] : rows);
    });
  }
  const expectedView = {
    loading: () => screen.getByRole('status'),
    failed: () => screen.getByText('workflow metadata unavailable'),
    empty: () => screen.getByRole('heading', { name: /让任务执行有迹可循/ }),
    inaccessible: () => screen.getByText(/所选工作流不存在/),
  };
  expect(expectedView[state as keyof typeof expectedView]()).toBeVisible();
  expect(screen.queryByTestId('approval-workbench')).not.toBeInTheDocument();
  expect(ApprovalWorkbench).not.toHaveBeenCalled();
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
  expect(mockLeafReads).not.toHaveBeenCalled();
  expect(Dashboard).not.toHaveBeenCalled();
  expect(history.location).toBe(before);
  expectNoSecondarySidebar(container);
  if (state === 'loading') await act(async () => resolveWorkflows(rows));
});

it.each([
  ['?tab=overview&workflowId=real-a&runId=actual-run', 'runs'],
  ['?tab=evolution&evoTab=remedies&workflowId=real-a', 'experiences'],
  ['?tab=editor&workflowId=real-a&nodeId=actual-node', 'editor'],
  ['?tab=management&workflowId=real-a', 'settings'],
  ['?workflowId=real-a&runId=actual-run', 'runs'],
  ['?runId=actual-run', 'runs'],
])(
  'an explicit functional or workflow/run target bypasses default introduction and roundtrips intact: %s',
  async (search, page) => {
    history.replace(`/evolution-factory/task-escort${search}&host=yes&host=other#detail`);
    const original = history.location.search;
    const { container } = render(<TaskEscortPage />);
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent(`${page}:real-a:`);
    expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
    expectNoSecondarySidebar(container);
    fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
    await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
    expectIntroductionShell(container);
    fireEvent.click(screen.getByRole('button', { name: '工作区' }));
    expect(await screen.findByTestId('parity-leaf')).toHaveTextContent(`${page}:real-a:`);
    expect(history.location.search).toBe(original);
    expect(history.location.hash).toBe('#detail');
    expect(read).toHaveBeenCalledTimes(1);
  },
);

it('switching workflow after leaving introduction preserves the tab but drops only the old workflow detail focus', async () => {
  read.mockResolvedValue([...rows, { ...rows[0], id: 'real-b', title: '真实工作流 B' }]);
  history.replace(
    '/evolution-factory/task-escort?tab=editor&workflowId=real-a&runId=old-run&nodeId=old-node&productNavigation=1&host=yes#detail',
  );
  render(<TaskEscortPage />);
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  fireEvent.click(screen.getByRole('button', { name: '工作区' }));
  await screen.findByTestId('parity-leaf');
  fireEvent.click(screen.getByRole('combobox', { name: /切换工作流/ }));
  fireEvent.click(await screen.findByRole('button', { name: /真实工作流 B/ }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('editor:real-b:');
  const query = new URLSearchParams(history.location.search);
  expect(query.get('tab')).toBe('editor');
  expect(query.get('workflowId')).toBe('real-b');
  expect(query.has('runId')).toBe(false);
  expect(query.has('nodeId')).toBe(false);
  expect(query.has('productNavigation')).toBe(false);
  expect(query.get('host')).toBe('yes');
  expect(history.location.hash).toBe('#detail');
  expect(read).toHaveBeenCalledTimes(1);
});

it('dirty editor tab navigation remains blocked until the existing leave guard is confirmed', async () => {
  mockEditorDirty = true;
  history.replace('/evolution-factory/task-escort?view=editor&workflowId=real-a&runId=actual-run#detail');
  const { container } = render(<TaskEscortPage />);
  await screen.findByTestId('parity-leaf');
  const before = history.location;
  fireEvent.click(screen.getByRole('tab', { name: '问题与优化' }));
  expect(history.location).toBe(before);
  expect(screen.getByRole('tab', { name: '编辑器' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('dialog', { name: '未保存编辑' })).toBeInTheDocument();
  expect(container.querySelector('.task-escort-workspace-root')).toHaveClass('task-escort-editor');
  fireEvent.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(history.location).toBe(before);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: '问题与优化' }));
  fireEvent.click(screen.getByRole('button', { name: '放弃并离开' }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('issues:real-a:actual-run');
  expect(screen.getByRole('tab', { name: '问题与优化' })).toHaveAttribute('aria-selected', 'true');
  expect(history.location.hash).toBe('#detail');
  expectNoSecondarySidebar(container);
});

it('embeds the formal tab shell with real workflow selection without changing chat', async () => {
  read.mockResolvedValue([...rows, { ...rows[0], id: 'real-b', title: '真实工作流 B' }]);
  history.replace('/chat/session-a?botId=bot-a&view=messages#message-7');
  const chatLocation = history.location;
  const memory = createMemoryHistory({ initialEntries: [TASK_ESCORT_PATH] });
  const { container } = render(
    <TaskEscortNavigationProvider history={memory}>
      <TaskEscortPage />
    </TaskEscortNavigationProvider>,
  );
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  expectNoSecondarySidebar(container);
  expect(screen.getByRole('tablist', { name: '工作流导航' })).toBeInTheDocument();
  const workbench = screen.getByRole('tab', { name: '工作台' });
  expect(workbench).toBeEnabled();
  fireEvent.click(workbench);
  expect(await screen.findByTestId('approval-workbench')).toHaveTextContent('approvals:real-a:user-a:97:true');
  expect(workbench).toHaveAttribute('aria-selected', 'true');
  expect(new URLSearchParams(memory.location.search).get('view')).toBe('workbench');
  expect(history.location).toBe(chatLocation);
  fireEvent.click(screen.getByRole('tab', { name: '问题与优化' }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('issues:real-a:');
  fireEvent.click(screen.getByRole('combobox', { name: /切换工作流/ }));
  fireEvent.click(await screen.findByRole('button', { name: /真实工作流 B/ }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('issues:real-b:');
  expect(new URLSearchParams(memory.location.search).get('workflowId')).toBe('real-b');
  expect(history.location).toBe(chatLocation);
  expect(read).toHaveBeenCalledTimes(1);
});

it('embeds the introduction only after a successful empty list without mounting readers or tabs', async () => {
  let resolve!: (value: typeof rows) => void;
  read.mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  history.replace('/chat/session-a?botId=bot-a#message-7');
  const chatLocation = history.location;
  const memory = createMemoryHistory({ initialEntries: [TASK_ESCORT_PATH] });
  const { container } = render(
    <TaskEscortNavigationProvider history={memory}>
      <TaskEscortPage />
    </TaskEscortNavigationProvider>,
  );
  expect(screen.getByRole('status')).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /让任务执行有迹可循/ })).not.toBeInTheDocument();
  await act(async () => resolve([]));
  expect(screen.getByRole('heading', { name: /让任务执行有迹可循/ })).toBeInTheDocument();
  expectIntroductionShell(container);
  expect(screen.queryByTestId('parity-leaf')).not.toBeInTheDocument();
  expect(Dashboard).not.toHaveBeenCalled();
  expect(taskEscortService.listWorkflows).not.toHaveBeenCalled();
  expect(taskEscortService.listFlowRuns).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '创建第一个工作流' }));
  expect(screen.getByRole('dialog', { name: '新建工作流' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(history.location).toBe(chatLocation);
  expect(memory.location.pathname).toBe(TASK_ESCORT_PATH);
  expect(memory.location.search).toBe('');
});

it('embeds explicit product navigation and returns to its real selection, query and hash', async () => {
  history.replace('/chat/session-a?botId=bot-a#message-7');
  const chatLocation = history.location;
  const search = '?view=experiences&workflowId=real-a&runId=actual-run&host=yes&host=other';
  const memory = createMemoryHistory({ initialEntries: [`${TASK_ESCORT_PATH}${search}&productNavigation=1#detail`] });
  const { container } = render(
    <TaskEscortNavigationProvider history={memory}>
      <TaskEscortPage />
    </TaskEscortNavigationProvider>,
  );
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  expectIntroductionShell(container);
  expect(mockLeafReads).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '工作区' }));
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('experiences:real-a:actual-run');
  expect(memory.location.search).toBe(search);
  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  expectIntroductionShell(container);
  expect(new URLSearchParams(memory.location.search).get('productNavigation')).toBe('1');
  act(() => memory.back());
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('experiences:real-a:actual-run');
  expect(memory.location.search).toBe(search);
  expect(memory.location.hash).toBe('#detail');
  expect(history.location).toBe(chatLocation);
  expect(read).toHaveBeenCalledTimes(1);
});

it('guards embedded product navigation before replacing the dirty editor shell', async () => {
  mockEditorDirty = true;
  history.replace('/chat/session-a?botId=bot-a#message-7');
  const chatLocation = history.location;
  const memory = createMemoryHistory({
    initialEntries: [`${TASK_ESCORT_PATH}?view=editor&workflowId=real-a&runId=actual-run#detail`],
  });
  const { container } = render(
    <TaskEscortNavigationProvider history={memory}>
      <TaskEscortPage />
    </TaskEscortNavigationProvider>,
  );
  await screen.findByTestId('parity-leaf');
  const editorLocation = memory.location;
  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  expect(memory.location).toBe(editorLocation);
  expect(screen.getByRole('dialog', { name: '未保存编辑' })).toBeInTheDocument();
  expect(container.querySelector('.task-escort-workspace-root')).toHaveClass('task-escort-editor');
  fireEvent.click(screen.getByRole('button', { name: '继续编辑' }));
  expect(memory.location).toBe(editorLocation);
  fireEvent.click(screen.getByRole('button', { name: '产品导航' }));
  fireEvent.click(screen.getByRole('button', { name: '放弃并离开' }));
  await screen.findByRole('heading', { name: /让任务执行有迹可循/ });
  expectIntroductionShell(container);
  expect(container.querySelector('.task-escort-workspace-root')).not.toHaveClass('task-escort-editor');
  expect(new URLSearchParams(memory.location.search).get('runId')).toBe('actual-run');
  expect(memory.location.hash).toBe('#detail');
  expect(history.location).toBe(chatLocation);
});

it('hides the admin-only 数据大盘 and replaces a non-admin deep link with 运行概览 without a back loop', async () => {
  dashboardAccess.mockReturnValue('denied');
  history.replace('/evolution-factory/task-escort?view=dashboard&host=yes');
  render(<TaskEscortPage />);
  await waitFor(() => expect(new URLSearchParams(history.location.search).get('view')).toBe('runs'));
  expect(new URLSearchParams(history.location.search).get('host')).toBe('yes');
  expect(screen.queryByRole('tab', { name: '数据大盘' })).not.toBeInTheDocument();
  expect(Dashboard).not.toHaveBeenCalled();
  expect(await screen.findByTestId('parity-leaf')).toHaveTextContent('runs:real-a:');
});

it('does not mount the dashboard while the admin probe is still unknown', async () => {
  dashboardAccess.mockReturnValue('unknown');
  history.replace('/evolution-factory/task-escort?view=dashboard');
  render(<TaskEscortPage />);
  expect(await screen.findByRole('status', { name: '数据大盘权限校验中' })).toBeInTheDocument();
  expect(Dashboard).not.toHaveBeenCalled();
  expect(screen.queryByRole('tab', { name: '数据大盘' })).not.toBeInTheDocument();
});
