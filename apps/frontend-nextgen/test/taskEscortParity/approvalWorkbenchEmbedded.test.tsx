/** @jest-environment jsdom */
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import type { ApprovalDetail, ApprovalItem, ApprovalPage, ApprovalPrincipal } from '@/domain/approvalWorkbench';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import TaskEscortPage from '@/pages/TaskEscort';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import '@testing-library/jest-dom';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { history } from '@umijs/max';
import { createMemoryHistory } from 'history';

// Deliberately no useLocation: embedded UI must subscribe to its provider history.
jest.mock('@umijs/max', () => ({ history: require('history').createMemoryHistory() }));
jest.mock('@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope', () => ({
  useTaskEscortWorkspaceScope: () => ({ key: 'embedded-session:97', spaceId: '97', ready: true, userId: '000123' }),
}));
jest.mock('@/hooks/useTaskEscortWorkspace', () => ({ useTaskEscortWorkspace: () => ({}) }));
jest.mock('@/services/taskEscortParity/workspaceService', () => ({ readTaskEscortWorkflows: jest.fn() }));
// Isolate unrelated views while keeping the workflow directory, header, routing and approvals wired together.
jest.mock('@/pages/TaskEscort/Dashboard', () => ({ Dashboard: () => null }));
jest.mock('../../src/pages/TaskEscort/parity/editor/WorkflowEditorPage', () => ({ WorkflowEditorPage: () => null }), { virtual: true });
jest.mock('../../src/pages/TaskEscort/parity/evolution/ExperiencePage', () => ({ ExperiencePage: () => null }), { virtual: true });
jest.mock('../../src/pages/TaskEscort/parity/evolution/IssuePage', () => ({ IssuePage: () => null }), { virtual: true });
jest.mock('../../src/pages/TaskEscort/parity/management/ManagementPage', () => ({ ManagementPage: () => null }), { virtual: true });
jest.mock('../../src/pages/TaskEscort/parity/overview/OverviewPage', () => ({ OverviewPage: () => null }), { virtual: true });
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({
  approvalWorkbenchController: {
    principal: jest.fn(),
    search: jest.fn(),
    detail: jest.fn(),
    resolve: jest.fn(),
  },
}));

const controller = jest.mocked(approvalWorkbenchController);
const principal: ApprovalPrincipal = { userId: '000123', isAdmin: false };
const workflows = [
  { id: 'release-workflow', title: '发布流程', ownerId: principal.userId, runCount: 2, lastStatus: null },
  { id: 'audit-workflow', title: '审计流程', ownerId: principal.userId, runCount: 1, lastStatus: null },
];
const row: ApprovalItem = {
  cardId: 41,
  flowId: 'run-41',
  nodeId: 'release-review',
  workflowId: 'release-workflow',
  workflowTitle: '生产发布审批',
  message: '核对部署参数后确认发布',
  status: 'pending',
  taskStatus: 'pending',
  personalStatus: 'pending',
  canAct: true,
  actionability: 'available',
  approverIds: [principal.userId],
  approverNames: ['发布审批人'],
  notificationIds: ['000789'],
  notificationNames: ['发布观察人'],
  paramsJson: '{"replicas":2}',
  inputJson: '{"change":"deploy"}',
  inputSnapshotAt: 1796515200,
  createdAt: 1796515200,
  approvalUrl: '/approval/41',
};
const page: ApprovalPage = {
  role: 'approver',
  items: [row],
  nextCursor: null,
  page: { returned: 1, hasMore: false, nextCursor: null },
};
const detail: ApprovalDetail = {
  id: 41,
  flowId: row.flowId,
  nodeId: row.nodeId,
  workflowId: row.workflowId,
  workflowTitle: row.workflowTitle,
  approvalType: 'HUMAN_CONFIRM',
  message: row.message,
  cardFields: [{ label: '变更类型', value: '服务发布' }],
  sections: [],
  approvalPolicy: 'all',
  approvedBy: [],
  rejectedBy: [],
  status: 'pending',
  taskStatus: 'pending',
  deliveryMode: 'inbox',
  createdAt: row.createdAt,
  resolvedAt: null,
  comment: '请在发布窗口内处理',
  runStatus: 'waiting',
  approverIds: row.approverIds,
  approverNames: row.approverNames,
  notificationIds: row.notificationIds,
  notificationNames: row.notificationNames,
  paramsJson: row.paramsJson,
  inputJson: row.inputJson,
  inputSnapshotAt: row.inputSnapshotAt,
  isApprover: true,
  canAct: true,
};
const chatUrl = '/chat/session-a?botId=bot-a&view=messages#message-7';
const embeddedUrl = `${TASK_ESCORT_PATH}?view=workbench&tab=workbench&host=drawer&workflowId=${row.workflowId}#panel`;
let originalWindowUrl: string;
let originalWindowState: unknown;

beforeEach(() => {
  jest.resetAllMocks();
  originalWindowUrl = window.location.href;
  originalWindowState = window.history.state;
  history.replace(chatUrl);
  jest.mocked(readTaskEscortWorkflows).mockResolvedValue(workflows);
  controller.principal.mockResolvedValue(principal);
  controller.search.mockResolvedValue(page);
  controller.detail.mockResolvedValue(detail);
});

afterEach(() => {
  cleanup();
  jest.restoreAllMocks();
  window.history.replaceState(originalWindowState, '', originalWindowUrl);
});

function mountWorkbench(url = embeddedUrl) {
  const memory = createMemoryHistory({ initialEntries: [url] });
  const outerLocation = history.location;
  // Read the real memory-history index, without pretending Umi's public type exposes it.
  const outerIndex: unknown = Reflect.get(history, 'index');
  const push = jest.spyOn(history, 'push');
  const replace = jest.spyOn(history, 'replace');
  render(
    <TaskEscortNavigationProvider history={memory}>
      <TaskEscortPage />
    </TaskEscortNavigationProvider>,
  );
  return {
    memory,
    expectOuterUnchanged() {
      expect(history.location).toBe(outerLocation);
      expect(Reflect.get(history, 'index')).toBe(outerIndex);
      expect(`${history.location.pathname}${history.location.search}${history.location.hash}`).toBe(chatUrl);
      expect(push).not.toHaveBeenCalled();
      expect(replace).not.toHaveBeenCalled();
    },
  };
}

it('opens and closes real approval detail only inside the embedded history', async () => {
  const user = userEvent.setup();
  const { memory, expectOuterUnchanged } = mountWorkbench();
  await user.click(await screen.findByRole('button', { name: '进行审批 #41' }));
  const drawer = await screen.findByRole('dialog');
  await within(drawer).findByRole('heading', { name: '人员与审批策略' });
  expect(controller.principal).toHaveBeenCalledWith(expect.any(AbortSignal));
  expect(controller.search).toHaveBeenCalledTimes(1);
  expect(controller.search).toHaveBeenCalledWith(
    { role: 'approver', personalStatus: 'pending', workflowId: row.workflowId, limit: 20 },
    expect.any(AbortSignal),
  );
  expect(controller.detail).toHaveBeenCalledTimes(1);
  expect(controller.detail).toHaveBeenCalledWith(41, expect.any(AbortSignal));
  expect(memory.location.pathname).toBe(TASK_ESCORT_PATH);
  expect(memory.location.hash).toBe('#panel');
  expect(Object.fromEntries(new URLSearchParams(memory.location.search))).toEqual({
    view: 'workbench',
    tab: 'workbench',
    host: 'drawer',
    workflowId: row.workflowId,
    approvalId: '41',
  });
  expectOuterUnchanged();

  await user.click(within(drawer).getByRole('button', { name: /^关闭$/ }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(screen.getByRole('button', { name: '进行审批 #41' })).toBeInTheDocument();
  expect(`${memory.location.pathname}${memory.location.search}${memory.location.hash}`).toBe(embeddedUrl);
  expect(controller.search).toHaveBeenCalledTimes(1);
  expect(controller.resolve).not.toHaveBeenCalled();
  expectOuterUnchanged();
});

it('copies a canonical absolute approval link without navigating either history', async () => {
  window.history.replaceState(null, '', chatUrl);
  const user = userEvent.setup();
  const writeText = jest.spyOn(navigator.clipboard, 'writeText');
  const { memory, expectOuterUnchanged } = mountWorkbench();
  const initialLocation = memory.location;
  const initialIndex = memory.index;
  await user.click(await screen.findByRole('button', { name: '复制审批 #41 链接' }));
  await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
  const copied = new URL(writeText.mock.calls[0][0]);
  expect(copied.origin).toBe(window.location.origin);
  expect(copied.pathname).toBe(TASK_ESCORT_PATH);
  expect([...copied.searchParams.entries()].sort()).toEqual([
    ['approvalId', '41'],
    ['tab', 'workbench'],
    ['view', 'workbench'],
    ['workflowId', row.workflowId],
  ]);
  expect(copied.hash).toBe('');
  expect(memory.location).toBe(initialLocation);
  expect(memory.index).toBe(initialIndex);
  expect(`${window.location.pathname}${window.location.search}${window.location.hash}`).toBe(chatUrl);
  expect(controller.detail).not.toHaveBeenCalled();
  expect(controller.resolve).not.toHaveBeenCalled();
  expectOuterUnchanged();
});

it.each([
  ['', /让任务执行有迹可循/],
  ['&workflowId=missing', /所选工作流不存在/],
] as const)('never reads approvals without an accessible embedded workflow (%s)', async (selection, expected) => {
  jest.mocked(readTaskEscortWorkflows).mockResolvedValue([]);
  const { expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?tab=workbench&approvalId=41${selection}`);
  await screen.findByText(expected);
  expect(controller.search).not.toHaveBeenCalled();
  expect(controller.detail).not.toHaveBeenCalled();
  expect(controller.resolve).not.toHaveBeenCalled();
  expectOuterUnchanged();
});

it('closes A’s deep-linked detail and ignores a late A list after the host navigates to B', async () => {
  const [a, b] = workflows;
  let finishA!: (result: ApprovalPage) => void;
  const pendingA = new Promise<ApprovalPage>((resolve) => { finishA = resolve; });
  const bRow = { ...row, workflowId: b.id, workflowTitle: b.title, cardId: 71 };
  controller.search.mockImplementation(async ({ workflowId }) => workflowId === a.id ? pendingA : { ...page, items: [bRow] });
  const { memory, expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?tab=workbench&workflowId=${a.id}&approvalId=41`);
  const drawer = within(await screen.findByRole('dialog'));
  await drawer.findByText(detail.comment!);
  expect(controller.detail).toHaveBeenCalledWith(41, expect.any(AbortSignal));
  act(() => memory.push(`${TASK_ESCORT_PATH}?tab=workbench&workflowId=${b.id}`));
  await screen.findByRole('button', { name: '进行审批 #71' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  await act(async () => { finishA(page); });
  expect(screen.queryByRole('button', { name: '进行审批 #41' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '进行审批 #71' })).toBeVisible();
  expect(controller.search.mock.calls.map(([params]) => params.workflowId)).toEqual([a.id, b.id]);
  expect(controller.detail).toHaveBeenCalledTimes(1);
  expect(controller.resolve).not.toHaveBeenCalled();
  expectOuterUnchanged();
});

it('switches from A’s second page to B’s first page without reusing rows, cursors or a global search', async () => {
  const user = userEvent.setup();
  const [a, b] = workflows;
  const next = 'after-release-page-1';
  let finishB!: (result: ApprovalPage) => void;
  const pendingB = new Promise<ApprovalPage>((resolve) => { finishB = resolve; });
  controller.search.mockImplementation(async ({ workflowId, cursor }) => {
    if (workflowId === b.id) return pendingB;
    if (workflowId === a.id && cursor === next) return { ...page, items: [{ ...row, cardId: 42 }] };
    return { ...page, nextCursor: next, page: { returned: 1, hasMore: true, nextCursor: next } };
  });
  // With no explicit ID the directory selects A; there must not be an earlier unscoped search.
  const { memory, expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?tab=workbench&host=drawer#panel`);
  await screen.findByRole('button', { name: '进行审批 #41' });
  await user.click(screen.getByRole('button', { name: '下一页' }));
  await screen.findByRole('button', { name: '进行审批 #42' });
  expect(screen.getByText('第 2 页')).toBeVisible();
  await user.click(screen.getByRole('combobox', { name: /切换工作流，当前：发布流程/ }));
  await user.click(await screen.findByRole('button', { name: /审计流程/ }));
  await waitFor(() => expect(controller.search.mock.calls.at(-1)?.[0].workflowId).toBe(b.id));
  expect(screen.queryByRole('button', { name: '进行审批 #42' })).not.toBeInTheDocument();
  await act(async () => { finishB({ ...page, items: [{ ...row, workflowId: b.id, workflowTitle: b.title, cardId: 71 }] }); });
  await screen.findByRole('button', { name: '进行审批 #71' });
  expect(screen.getByText('第 1 页')).toBeVisible();
  expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
  expect(screen.getByRole('tab', { name: '工作台', selected: true })).toBeVisible();
  expect(controller.search.mock.calls.map(([{ workflowId, cursor }]) => [workflowId, cursor])).toEqual([
    [a.id, undefined], [a.id, next], [b.id, undefined],
  ]);
  expect(new URLSearchParams(memory.location.search).get('workflowId')).toBe(b.id);
  expectOuterUnchanged();
});

describe('legacy approval links without a workflow', () => {
  const legacyUrl = `${TASK_ESCORT_PATH}?view=workbench&tab=workbench&approvalId=41&host=a&host=b#panel`;
  const second = workflows[1];
  const secondDetail = { ...detail, workflowId: second.id };
  function pending<T>() {
    let finish!: (value: T) => void;
    const promise = new Promise<T>((resolve) => {
      finish = resolve;
    });
    return { promise, finish };
  }

  it.each([legacyUrl, `${TASK_ESCORT_PATH}?approvalId=41`])(
    'replaces %s with the authorized second workflow before showing the card',
    async (url) => {
      const directory = pending<typeof workflows>();
      const identity = pending<ApprovalPrincipal>();
      const locate = pending<ApprovalDetail>();
      const scoped = pending<ApprovalDetail>();
      jest.mocked(readTaskEscortWorkflows).mockReturnValueOnce(directory.promise);
      controller.principal.mockReturnValueOnce(identity.promise);
      controller.detail.mockReturnValueOnce(locate.promise).mockReturnValueOnce(scoped.promise);
      controller.search.mockResolvedValue({ ...page, items: [] });
      const { memory, expectOuterUnchanged } = mountWorkbench(url);
      const previous = memory.location;
      expect(controller.principal).not.toHaveBeenCalled();
      await act(async () => {
        directory.finish(workflows);
      });
      expect(controller.principal).toHaveBeenCalledTimes(1);
      expect(controller.detail).not.toHaveBeenCalled();
      await act(async () => {
        identity.finish(principal);
      });
      expect(controller.detail).toHaveBeenCalledTimes(1);
      expect(controller.search).not.toHaveBeenCalled();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(memory.location).toBe(previous);

      await act(async () => {
        locate.finish({ ...secondDetail, message: 'lookup-only private message' });
      });
      await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(2));
      expect(memory.action).toBe('REPLACE');
      expect(memory.index).toBe(0);
      const params = new URLSearchParams(memory.location.search);
      expect(params.get('workflowId')).toBe(second.id);
      expect(params.get('approvalId')).toBe('41');
      expect(params.getAll('host')).toEqual(new URLSearchParams(previous.search).getAll('host'));
      expect(memory.location.hash).toBe(previous.hash);
      expect(controller.search.mock.calls.map(([request]) => request.workflowId)).toEqual([second.id]);
      expect(screen.queryByText('lookup-only private message')).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
      await act(async () => {
        scoped.finish(secondDetail);
      });
      expect(await within(screen.getByRole('dialog')).findByText(secondDetail.comment!)).toBeVisible();
      expect(controller.resolve).not.toHaveBeenCalled();
      expectOuterUnchanged();
    },
  );

  it.each(workflows)('discards late lookup when the user explicitly chooses $title', async (selected) => {
    const user = userEvent.setup();
    const locate = pending<ApprovalDetail>();
    controller.detail.mockReturnValueOnce(locate.promise);
    controller.search.mockResolvedValue({ ...page, items: [] });
    const { memory, expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?approvalId=41`);
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole('combobox', { name: /切换工作流/ }));
    await user.click(screen.getByRole('button', { name: new RegExp(selected.title) }));
    const chosen = memory.location;
    await act(async () => {
      locate.finish(secondDetail);
    });
    expect(memory.location).toBe(chosen);
    expect(new URLSearchParams(chosen.search).get('workflowId')).toBe(selected.id);
    expect(new URLSearchParams(chosen.search).has('approvalId')).toBe(false);
    expect(screen.getByRole('tab', { name: '工作台', selected: true })).toBeVisible();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(controller.search.mock.calls.map(([request]) => request.workflowId)).toEqual([selected.id]);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
    expectOuterUnchanged();
  });

  it.each(['directory refresh', 'identity change'])(
    'discards unconfirmed ownership across a parent %s',
    async (change) => {
      const directory = pending<typeof workflows>();
      const locate = pending<ApprovalDetail>();
      const scopePort = jest.requireMock<typeof import('@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope')>(
        '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope',
      );
      const scope = jest.spyOn(scopePort, 'useTaskEscortWorkspaceScope');
      jest.mocked(readTaskEscortWorkflows).mockResolvedValueOnce(workflows).mockReturnValueOnce(directory.promise);
      controller.detail.mockReturnValueOnce(locate.promise).mockResolvedValue(secondDetail);
      const memory = createMemoryHistory({ initialEntries: [legacyUrl] });
      const entry = memory.location;
      const tree = () => (
        <TaskEscortNavigationProvider history={memory}>
          <TaskEscortPage />
        </TaskEscortNavigationProvider>
      );
      const mounted = render(tree());
      await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(1));
      const retired = controller.detail.mock.calls[0][1];
      if (change === 'directory refresh') {
        await userEvent.setup().click(screen.getByRole('button', { name: '刷新数据' }));
      } else {
        scope.mockReturnValue({
          key: 'other-session:97',
          spaceId: '97',
          ready: true,
          loading: false,
          userId: '000456',
          error: undefined,
          retry: jest.fn(),
        });
        controller.principal.mockResolvedValue({ userId: '000456', isAdmin: false });
        mounted.rerender(tree());
      }
      await waitFor(() => expect(readTaskEscortWorkflows).toHaveBeenCalledTimes(2));
      expect(retired?.aborted).toBe(true);
      await act(async () => {
        locate.finish(secondDetail);
      });
      expect(memory.location).toBe(entry);
      expect(controller.detail).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      // The renewed directory no longer contains B. Even a fresh, authorized detail cannot restore it.
      await act(async () => {
        directory.finish([workflows[0]]);
      });
      expect(await screen.findByRole('alert')).toHaveTextContent('审批链接不可用');
      expect(memory.location).toBe(entry);
      expect(screen.queryByText(secondDetail.comment!)).not.toBeInTheDocument();
      expect(controller.search).not.toHaveBeenCalled();
      expect(controller.resolve).not.toHaveBeenCalled();
    },
  );

  it.each(['', 'abc', '0', '9007199254740992'])(
    'keeps invalid unscoped id "%s" out of the default list',
    async (id) => {
      const user = userEvent.setup();
      const { memory, expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?approvalId=${id}`);
      const entry = memory.location;
      expect(await screen.findByRole('alert')).toHaveTextContent('审批链接中的 ID 无效');
      expect(memory.location).toBe(entry);
      expect(controller.principal).not.toHaveBeenCalled();
      expect(controller.detail).not.toHaveBeenCalled();
      expect(controller.search).not.toHaveBeenCalled();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: '关闭详情' }));
      await screen.findByRole('button', { name: '进行审批 #41' });
      expect(new URLSearchParams(memory.location.search).has('approvalId')).toBe(false);
      expect(controller.search.mock.calls.map(([params]) => params.workflowId)).toEqual([workflows[0].id]);
      expect(controller.resolve).not.toHaveBeenCalled();
      expectOuterUnchanged();
    },
  );

  it('abandons the legacy lookup when the user visits runs and returns to the workbench', async () => {
    const user = userEvent.setup();
    const locate = pending<ApprovalDetail>();
    controller.detail.mockReturnValueOnce(locate.promise);
    controller.search.mockResolvedValue({ ...page, items: [{ ...row, cardId: 52 }] });
    const { memory, expectOuterUnchanged } = mountWorkbench(`${TASK_ESCORT_PATH}?approvalId=41`);
    await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(1));
    expect(controller.search).not.toHaveBeenCalled();

    await user.click(screen.getByRole('tab', { name: '运行概览' }));
    const overview = new URLSearchParams(memory.location.search);
    expect(overview.get('view')).toBe('runs');
    expect(overview.get('workflowId')).toBe(workflows[0].id);
    expect(overview.has('approvalId')).toBe(false);

    await user.click(screen.getByRole('tab', { name: '工作台' }));
    await screen.findByRole('button', { name: '进行审批 #52' });
    const listEntry = memory.location;
    expect(new URLSearchParams(listEntry.search).has('approvalId')).toBe(false);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await act(async () => {
      locate.finish(secondDetail);
    });
    expect(memory.location).toBe(listEntry);
    expect(screen.getByRole('button', { name: '进行审批 #52' })).toBeVisible();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(controller.search.mock.calls.map(([request]) => request.workflowId)).toEqual([workflows[0].id]);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
    expectOuterUnchanged();
  });

  it('preserves explicitly scoped approval history across the same tab round trip', async () => {
    const user = userEvent.setup();
    const directory = pending<typeof workflows>();
    jest.mocked(readTaskEscortWorkflows).mockReturnValueOnce(directory.promise);
    const { memory, expectOuterUnchanged } = mountWorkbench(`${embeddedUrl.split('#')[0]}&approvalId=41#panel`);
    await user.click(screen.getByRole('tab', { name: '运行概览' }));
    const overview = new URLSearchParams(memory.location.search);
    expect(overview.get('view')).toBe('runs');
    expect(overview.get('approvalId')).toBe('41');
    expect(overview.get('workflowId')).toBe(workflows[0].id);
    await user.click(screen.getByRole('tab', { name: '工作台' }));
    await act(async () => {
      directory.finish(workflows);
    });
    expect(await within(await screen.findByRole('dialog')).findByText(detail.comment!)).toBeVisible();
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.resolve).not.toHaveBeenCalled();
    expectOuterUnchanged();
  });

  it('honors a conflicting explicit workflow without redirecting to the discovered owner', async () => {
    controller.detail.mockResolvedValue(secondDetail);
    const { memory, expectOuterUnchanged } = mountWorkbench(
      `${TASK_ESCORT_PATH}?tab=workbench&workflowId=${workflows[0].id}&approvalId=41`,
    );
    const explicit = memory.location;
    expect(await screen.findByText('该审批不属于当前工作流。')).toBeVisible();
    expect(memory.location).toBe(explicit);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(controller.search.mock.calls.map(([request]) => request.workflowId)).toEqual([workflows[0].id]);
    expect(screen.queryByText(secondDetail.comment!)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(controller.resolve).not.toHaveBeenCalled();
    expectOuterUnchanged();
  });

  it('retires a stalled lookup; only explicit retry can reopen it', async () => {
    jest.useFakeTimers();
    try {
      const locate = pending<ApprovalDetail>();
      controller.detail.mockReturnValueOnce(locate.promise).mockResolvedValue(secondDetail);
      controller.search.mockResolvedValue({ ...page, items: [] });
      const { memory, expectOuterUnchanged } = mountWorkbench(legacyUrl);
      const original = memory.location;
      await waitFor(() => expect(controller.detail).toHaveBeenCalledTimes(1));
      await act(async () => {
        jest.advanceTimersByTime(20_000);
      });
      expect(screen.getByRole('alert')).toHaveTextContent('读取超时');
      expect(controller.detail.mock.calls[0][1]?.aborted).toBe(true);
      await act(async () => {
        locate.finish(secondDetail);
      });
      expect(memory.location).toBe(original);
      expect(controller.search).not.toHaveBeenCalled();
      expect(controller.detail).toHaveBeenCalledTimes(1);
      const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
      await user.click(screen.getByRole('button', { name: '重新读取详情' }));
      expect(await within(await screen.findByRole('dialog')).findByText(secondDetail.comment!)).toBeVisible();
      expect(memory.action).toBe('REPLACE');
      expect(new URLSearchParams(memory.location.search).get('workflowId')).toBe(second.id);
      expect(controller.resolve).not.toHaveBeenCalled();
      expectOuterUnchanged();
    } finally {
      jest.useRealTimers();
    }
  });

  it.each(['not listed', 'permission denied', 'unreachable', 'identity mismatch'])(
    'does not replace, expose data or automatically retry for %s',
    async (failure) => {
      if (failure === 'not listed')
        controller.detail.mockResolvedValue({ ...detail, workflowId: 'undisclosed-workflow' });
      if (failure === 'permission denied')
        controller.detail.mockRejectedValue(Object.assign(new Error('无权查看该审批'), { status: 403 }));
      if (failure === 'unreachable') controller.detail.mockRejectedValue(new Error('网络不可用'));
      if (failure === 'identity mismatch')
        controller.principal.mockResolvedValue({ ...principal, userId: 'other-user' });
      const { memory, expectOuterUnchanged } = mountWorkbench(legacyUrl);
      const original = memory.location;
      expect(await screen.findByRole('alert')).toBeVisible();
      expect(screen.queryByText(detail.message!)).not.toBeInTheDocument();
      expect(screen.queryByText('undisclosed-workflow')).not.toBeInTheDocument();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(memory.location).toBe(original);
      expect(controller.detail).toHaveBeenCalledTimes(failure === 'identity mismatch' ? 0 : 1);
      expect(controller.search).not.toHaveBeenCalled();
      expect(controller.resolve).not.toHaveBeenCalled();
      expectOuterUnchanged();
    },
  );
});
