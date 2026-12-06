/** @jest-environment jsdom */
import { TaskEscortNavigationProvider } from '@/contexts/TaskEscortNavigationContext';
import type { ApprovalDetail, ApprovalItem, ApprovalPage, ApprovalPrincipal } from '@/domain/approvalWorkbench';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import type { ApprovalScope } from '@/hooks/approvalWorkbench';
import { ApprovalWorkbench } from '@/pages/TaskEscort/ApprovalWorkbench';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import '@testing-library/jest-dom';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { history } from '@umijs/max';
import { createMemoryHistory } from 'history';

// Deliberately no useLocation: embedded UI must subscribe to its provider history.
jest.mock('@umijs/max', () => ({ history: require('history').createMemoryHistory() }));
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
const scope: ApprovalScope = { key: 'embedded-approval-session', ready: true, userId: principal.userId };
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
const embeddedUrl = `${TASK_ESCORT_PATH}?view=workbench&tab=workbench&host=drawer&workflowId=other#panel`;
let originalWindowUrl: string;
let originalWindowState: unknown;

beforeEach(() => {
  jest.resetAllMocks();
  originalWindowUrl = window.location.href;
  originalWindowState = window.history.state;
  history.replace(chatUrl);
  controller.principal.mockResolvedValue(principal);
  controller.search.mockResolvedValue(page);
  controller.detail.mockResolvedValue(detail);
});

afterEach(() => {
  cleanup();
  jest.restoreAllMocks();
  window.history.replaceState(originalWindowState, '', originalWindowUrl);
});

function mountWorkbench() {
  const memory = createMemoryHistory({ initialEntries: [embeddedUrl] });
  const outerLocation = history.location;
  // Read the real memory-history index, without pretending Umi's public type exposes it.
  const outerIndex: unknown = Reflect.get(history, 'index');
  const push = jest.spyOn(history, 'push');
  const replace = jest.spyOn(history, 'replace');
  render(
    <TaskEscortNavigationProvider history={memory}>
      <ApprovalWorkbench scope={scope} />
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
    { role: 'approver', personalStatus: 'pending', limit: 20 },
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
    workflowId: 'other',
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
  ]);
  expect(copied.hash).toBe('');
  expect(memory.location).toBe(initialLocation);
  expect(memory.index).toBe(initialIndex);
  expect(`${window.location.pathname}${window.location.search}${window.location.hash}`).toBe(chatUrl);
  expect(controller.detail).not.toHaveBeenCalled();
  expect(controller.resolve).not.toHaveBeenCalled();
  expectOuterUnchanged();
});
