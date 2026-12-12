/** @jest-environment jsdom */
import type {
  ApprovalDetail,
  ApprovalItem,
  ApprovalPage,
  ApprovalPrincipal,
  ApprovalResolveResult,
  ApprovalRole,
  ApprovalSection,
} from '@/domain/approvalWorkbench';
import type { ApprovalScope } from '@/hooks/approvalWorkbench';
import { ApprovalWorkbench } from '@/pages/TaskEscort/ApprovalWorkbench';
import { approvalWorkbenchController } from '@/services/backendApi/approval/approvalWorkbenchController';
import '@testing-library/jest-dom';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { history } from '@umijs/max';

// Only the I/O boundary is mocked: page, drawer, hooks, store and section contracts are real.
jest.mock('@/services/backendApi/approval/approvalWorkbenchController', () => ({
  approvalWorkbenchController: {
    principal: jest.fn(),
    search: jest.fn(),
    detail: jest.fn(),
    resolve: jest.fn(),
  },
}));

jest.mock('@umijs/max', () => {
  const router = require('history').createMemoryHistory();
  const React = require('react');
  return {
    history: router,
    useLocation: () => React.useSyncExternalStore(
      (notify: () => void) => router.listen(notify),
      () => router.location,
      () => router.location,
    ),
  };
});

const controller = jest.mocked(approvalWorkbenchController);
const principal: ApprovalPrincipal = { userId: '000123', isAdmin: false };
const scope: ApprovalScope = { key: 'approval-page-session', workflowId: 'release-workflow', ready: true, userId: principal.userId };
const resolution: ApprovalResolveResult = {
  ok: true, action: 'approve', status: 'approved', approvedBy: [principal.userId], rejectedBy: [],
};
const sections: ApprovalSection[] = [{
  id: 'release-checks',
  title: '发布核验',
  fields: [{
    id: 'replicas',
    label: '副本数',
    expected: '3',
    actual: '2',
    actions: [
      { key: 'accept', label: '采用预期', type: 'primary' },
      { key: 'keep', label: '保持现状' },
    ],
    customizable: true,
  }],
}];

function item(cardId = 41, patch: Partial<ApprovalItem> = {}): ApprovalItem {
  return {
    cardId,
    flowId: `run-${cardId}`,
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
    approvalUrl: `/approval/${cardId}`,
    ...patch,
  };
}

function page(
  items: ApprovalItem[] = [item()],
  nextCursor: string | null = null,
  role: ApprovalRole = 'approver',
): ApprovalPage {
  return { role, items, nextCursor, page: { returned: items.length, hasMore: nextCursor !== null, nextCursor } };
}

function detail(id = 41, patch: Partial<ApprovalDetail> = {}): ApprovalDetail {
  const row = item(id);
  return {
    id,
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
    ...patch,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

async function openDetail(user: ReturnType<typeof userEvent.setup>, canAct = true) {
  await user.click(await screen.findByRole('button', { name: `${canAct ? '进行审批' : '查看详情'} #41` }));
  const drawer = await screen.findByRole('dialog');
  await within(drawer).findByRole('heading', { name: '人员与审批策略' });
  expect(controller.detail).toHaveBeenCalledWith(41, expect.any(AbortSignal));
  expect(new URLSearchParams(history.location.search).get('approvalId')).toBe('41');
  expect(new URLSearchParams(history.location.search).get('view')).toBe('workbench');
  expect(new URLSearchParams(history.location.search).get('workflowId')).toBe(scope.workflowId);
  return within(drawer);
}

beforeEach(() => {
  jest.resetAllMocks();
  history.replace(`/task-escort?view=workbench&tab=workbench&workflowId=${scope.workflowId}`);
  controller.principal.mockResolvedValue(principal);
  controller.search.mockResolvedValue(page());
  controller.detail.mockImplementation(async (id) => detail(id));
  controller.resolve.mockResolvedValue(resolution);
});

describe('approval workbench page through real hooks', () => {
  it('starts in the selected workflow, applies literal keyword drafts only on 查询, and keeps the workflow on reset', async () => {
    const user = userEvent.setup();
    render(<ApprovalWorkbench scope={scope} />);
    await screen.findByRole('button', { name: '进行审批 #41' });

    expect(controller.principal).toHaveBeenCalledWith(expect.any(AbortSignal));
    expect(controller.search).toHaveBeenCalledTimes(1);
    expect(controller.search).toHaveBeenLastCalledWith(
      { role: 'approver', personalStatus: 'pending', workflowId: scope.workflowId, limit: 20 }, expect.any(AbortSignal),
    );
    expect(screen.getByRole('button', { name: '待审批', pressed: true })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '审批人是我', pressed: true })).toBeInTheDocument();
    expect(screen.queryByText(/全局审批/)).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: '管理员查询' })).not.toBeInTheDocument();

    const keyword = screen.getByRole('textbox', { name: '输入关键字' });
    const rawKeyword = '  deploy  ';
    await user.type(keyword, rawKeyword);
    expect(controller.search).toHaveBeenCalledTimes(1);
    expect(keyword).toHaveValue(rawKeyword);

    await user.click(screen.getByRole('button', { name: /^查询$/ }));
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(2));
    expect(controller.search).toHaveBeenLastCalledWith(expect.objectContaining({
      role: 'approver', personalStatus: 'pending', workflowId: 'release-workflow', inputKeyword: rawKeyword,
    }), expect.any(AbortSignal));

    // Whitespace-only is still a nonempty literal substring, not an omitted filter.
    await user.clear(keyword);
    await user.type(keyword, '   ');
    expect(controller.search).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole('button', { name: /^查询$/ }));
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(3));
    expect(controller.search.mock.calls[2][0].inputKeyword).toBe('   ');

    await user.clear(keyword);
    expect(controller.search).toHaveBeenCalledTimes(3);
    await user.click(screen.getByRole('button', { name: /^查询$/ }));
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(4));
    expect(controller.search.mock.calls[3][0].inputKeyword).toBeUndefined();

    await user.type(keyword, 'restart');
    await user.click(screen.getByRole('button', { name: /^查询$/ }));
    await waitFor(() => expect(controller.search.mock.calls.at(-1)?.[0].inputKeyword).toBe('restart'));
    await user.click(screen.getByRole('button', { name: '重置' }));
    await waitFor(() => expect(controller.search).toHaveBeenCalledTimes(6));
    expect(keyword).toHaveValue('');
    expect(controller.search.mock.calls.at(-1)?.[0].inputKeyword).toBeUndefined();
    for (const [params] of controller.search.mock.calls) expect(params.workflowId).toBe(scope.workflowId);
  });

  it('uses nextCursor for a short page and returns through the previous cursor chain', async () => {
    const user = userEvent.setup();
    controller.search
      .mockResolvedValueOnce(page([item()], 'cursor-after-41'))
      .mockResolvedValueOnce(page([item(42)]))
      .mockResolvedValueOnce(page([item()], 'cursor-after-41'));
    render(<ApprovalWorkbench scope={scope} />);

    await screen.findByRole('button', { name: '进行审批 #41' });
    expect(screen.getByText('本页 1 条')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '每页审批条数' })).toHaveTextContent('20 条');
    expect(screen.getByRole('button', { name: '上一页' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '下一页' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: '下一页' }));

    await screen.findByRole('button', { name: '进行审批 #42' });
    expect(controller.search).toHaveBeenNthCalledWith(2, {
      role: 'approver', personalStatus: 'pending', workflowId: scope.workflowId, limit: 20, cursor: 'cursor-after-41',
    }, expect.any(AbortSignal));
    expect(screen.getByText('第 2 页')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '上一页' })).toBeEnabled();

    await user.click(screen.getByRole('button', { name: '上一页' }));
    await screen.findByRole('button', { name: '进行审批 #41' });
    expect(controller.search.mock.calls[2][0].cursor).toBeUndefined();
    expect(controller.search.mock.calls[2][0].workflowId).toBe(scope.workflowId);
    expect(screen.getByText('第 1 页')).toBeInTheDocument();
  });

  it.each([
    { label: '通知接收者', role: 'notifier' as const, isAdmin: false },
    { label: '管理员通知查询', role: 'notifier' as const, isAdmin: true },
    { label: '管理员审批查询', role: 'approver' as const, isAdmin: true },
  ])('keeps $label read-only when the server returns canAct=false', async ({ role, isAdmin }) => {
    const user = userEvent.setup();
    controller.principal.mockResolvedValue({ ...principal, isAdmin });
    controller.search.mockImplementation(async (params) => page([
      item(41, { canAct: false, actionability: 'none', personalStatus: null }),
    ], null, params.role));
    controller.detail.mockResolvedValue(detail(41, { canAct: false, sections }));
    render(<ApprovalWorkbench scope={scope} />);
    await screen.findByRole('button', { name: '查看详情 #41' });

    expect(screen.queryAllByText('管理员')).toHaveLength(isAdmin ? 1 : 0);
    expect(screen.queryAllByRole('checkbox', { name: '管理员查询' })).toHaveLength(isAdmin ? 1 : 0);
    if (isAdmin) await user.click(screen.getByRole('checkbox', { name: '管理员查询' }));
    await waitFor(() => expect(controller.search.mock.calls.at(-1)?.[0].scope).toBe(isAdmin ? 'all' : undefined));
    if (role === 'notifier') await user.click(screen.getByRole('button', { name: '通知人是我' }));
    await waitFor(() => expect(controller.search).toHaveBeenLastCalledWith(
      expect.objectContaining({ role, workflowId: scope.workflowId, ...(isAdmin ? { scope: 'all' } : {}) }), expect.any(AbortSignal),
    ));
    for (const [params] of controller.search.mock.calls) expect(params.workflowId).toBe(scope.workflowId);
    expect(screen.queryByRole('button', { name: /进行审批/ })).not.toBeInTheDocument();

    const drawer = await openDetail(user, false);
    expect(drawer.getByText('服务发布')).toBeInTheDocument();
    expect(drawer.getByText('任一驳回即终止，全部同意通过')).toBeInTheDocument();
    expect(drawer.getByRole('heading', { name: '卡片意见（最后非空意见）' })).toBeInTheDocument();
    expect(drawer.getByText('请在发布窗口内处理')).toBeInTheDocument();
    expect(drawer.getByText(/当前审批为只读/)).toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '自定义' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('textbox', { name: '本次审批意见（可选）' })).not.toBeInTheDocument();
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it.each([
    { read: 'list', message: '审批请求来源不可信', origin: true },
    { read: 'list', message: '仅管理员可以查询所有人的审批', origin: false },
    { read: 'detail', message: '审批请求来源不可信', origin: true },
    { read: 'detail', message: '无权查看该审批', origin: false },
  ])('distinguishes the reason for a $read 403: $message', async ({ read, message, origin }) => {
    const user = userEvent.setup();
    const rejection = Object.assign(new Error(message), { status: 403, data: { message } });
    if (read === 'list') controller.search.mockRejectedValue(rejection);
    else controller.detail.mockRejectedValue(rejection);
    render(<ApprovalWorkbench scope={scope} />);
    if (read === 'detail') await user.click(await screen.findByRole('button', { name: '进行审批 #41' }));
    const alert = await screen.findByRole('alert');
    const expected = origin ? /来源/ : /无权|权限不足/;
    const unexpected = origin ? /无权|权限不足/ : /来源/;
    expect(alert).toHaveTextContent(expected);
    expect(alert).not.toHaveTextContent(unexpected);
    expect(screen.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('does not show or act on a deep-linked card belonging to another workflow', async () => {
    history.replace(`/task-escort?tab=workbench&workflowId=${scope.workflowId}&approvalId=99`);
    controller.detail.mockResolvedValue(detail(99, { workflowId: 'audit-workflow', message: '其他流程的审批内容', canAct: true }));
    render(<ApprovalWorkbench scope={scope} />);
    const drawer = within(await screen.findByRole('dialog'));
    expect(await drawer.findByRole('alert')).toHaveTextContent(/工作流/);
    expect(drawer.queryByText('其他流程的审批内容')).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('validates structured choices and preserves custom values and comment after a failed write', async () => {
    const user = userEvent.setup();
    controller.detail.mockResolvedValue(detail(41, { sections }));
    controller.resolve.mockRejectedValue(Object.assign(new Error('审批写入被拒绝，请修改后重试'), { status: 422 }));
    render(<ApprovalWorkbench scope={scope} />);
    const drawer = await openDetail(user);
    const approve = drawer.getByRole('button', { name: '确认执行' });
    expect(approve).toBeEnabled();

    await user.click(approve);
    expect(await drawer.findByRole('alert')).toHaveTextContent('请选择处理意见');
    await user.click(drawer.getByRole('button', { name: '驳回' }));
    expect(drawer.getByRole('alert')).toHaveTextContent('请选择处理意见');
    expect(controller.resolve).not.toHaveBeenCalled();

    await user.click(drawer.getByRole('button', { name: '自定义' }));
    await user.click(approve);
    expect(drawer.getByRole('alert')).toHaveTextContent('请填写自定义内容');
    expect(controller.resolve).not.toHaveBeenCalled();
    const custom = drawer.getByRole('textbox', { name: '发布核验：副本数自定义内容' });
    const comment = drawer.getByRole('textbox', { name: '本次审批意见（可选）' });
    const customValue = '  5 个实例\n保留部署容量  ';
    const commentValue = '  同意按变更窗口发布\n请观察告警  ';
    await user.type(custom, customValue);
    await user.type(comment, commentValue);
    await user.click(approve);

    expect(await drawer.findByRole('alert')).toHaveTextContent('审批写入被拒绝，请修改后重试');
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(controller.resolve).toHaveBeenCalledWith(41, {
      action: 'approve',
      comment: commentValue,
      detail: {
        'release-checks': {
          replicas: {
            action: 'customize', actionLabel: 'customize', value: customValue, expected: '3', actual: '2',
          },
        },
      },
    }, expect.any(AbortSignal));
    expect(custom).toHaveValue(customValue);
    expect(comment).toHaveValue(commentValue);
    expect(drawer.getByRole('button', { name: '自定义', pressed: true })).toBeInTheDocument();
    expect(approve).toBeEnabled();
    expect(controller.search).toHaveBeenCalledTimes(1);
    expect(controller.detail).toHaveBeenCalledTimes(1);
    expect(drawer.queryByText(/已提交/)).not.toBeInTheDocument();
  });

  it('fails closed on malformed section fields instead of rendering unknown data', async () => {
    const user = userEvent.setup();
    // Model a legacy controller bypassing validation; the real drawer must still validate at runtime.
    const malformed = [{ id: 'release-checks', title: '发布核验', fields: { replicas: 'invalid' } }];
    controller.detail.mockResolvedValue(detail(41, { sections: malformed as unknown as ApprovalSection[] }));
    render(<ApprovalWorkbench scope={scope} />);
    const drawer = await openDetail(user);
    expect(drawer.getByRole('alert')).toHaveTextContent(/sections.*fields/);
    expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
    expect(controller.resolve).not.toHaveBeenCalled();
  });

  it('refreshes after an all-policy partial success and shows that other approvers are still pending', async () => {
    const user = userEvent.setup();
    const people = { approverIds: [principal.userId, '000456'], approverNames: ['发布审批人', '复核审批人'] };
    controller.detail
      .mockResolvedValueOnce(detail(41, people))
      .mockResolvedValue(detail(41, {
        ...people, approvedBy: [principal.userId], canAct: false, comment: '发布窗口已核对',
      }));
    controller.search.mockResolvedValueOnce(page()).mockResolvedValue(page([
      item(41, { personalStatus: 'approved', canAct: false, actionability: 'none' }),
    ]));
    controller.resolve.mockResolvedValue({ ...resolution, status: 'pending' });
    render(<ApprovalWorkbench scope={scope} />);
    const drawer = await openDetail(user);
    await user.type(drawer.getByRole('textbox', { name: '本次审批意见（可选）' }), '发布窗口已核对');
    await user.click(drawer.getByRole('button', { name: '确认执行' }));

    expect(await drawer.findByText('已提交，等待其他审批人')).toHaveAttribute('role', 'status');
    expect(controller.resolve).toHaveBeenCalledTimes(1);
    expect(controller.resolve).toHaveBeenCalledWith(41, {
      action: 'approve', comment: '发布窗口已核对',
    }, expect.any(AbortSignal));
    expect(controller.detail).toHaveBeenCalledTimes(2);
    expect(controller.search).toHaveBeenCalledTimes(2);
    expect(controller.search.mock.calls[1][0].cursor).toBeUndefined();
    expect(controller.search.mock.calls[1][0].workflowId).toBe(scope.workflowId);
    expect(drawer.getByText('复核审批人')).toBeInTheDocument();
    expect(drawer.getByText('发布窗口已核对')).toBeInTheDocument();
    expect(drawer.getByText('任一驳回即终止，全部同意通过')).toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
    expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
  });

  it.each(['detail', 'list'] as const)(
    'reports a successful write with %s refresh failure without allowing a duplicate submission',
    async (failedRead) => {
      const user = userEvent.setup();
      const write = deferred<ApprovalResolveResult>();
      const approved = detail(41, {
        status: 'approved', taskStatus: 'approved', canAct: false, approvedBy: [principal.userId],
      });
      controller.detail.mockResolvedValueOnce(detail()).mockResolvedValue(approved);
      controller.search.mockResolvedValueOnce(page()).mockResolvedValue(page([]));
      if (failedRead === 'detail') controller.detail.mockRejectedValueOnce(new Error('详情刷新暂不可用'));
      else controller.search.mockRejectedValueOnce(new Error('列表刷新暂不可用'));
      controller.resolve.mockReturnValue(write.promise);
      render(<ApprovalWorkbench scope={scope} />);
      const drawer = await openDetail(user);
      const approve = drawer.getByRole('button', { name: '确认执行' });
      await user.click(approve);
      expect(approve).toBeDisabled();
      expect(drawer.getByRole('button', { name: '驳回' })).toBeDisabled();
      await user.dblClick(approve);
      expect(controller.resolve).toHaveBeenCalledTimes(1);

      await act(async () => { write.resolve(resolution); });
      expect(await drawer.findByText('已提交，刷新失败')).toHaveAttribute('role', 'status');
      expect(controller.detail).toHaveBeenCalledTimes(2);
      expect(controller.search).toHaveBeenCalledTimes(2);
      expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
      expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
      expect(drawer.queryByText('审批结果未确认，请重新读取状态后再操作。')).not.toBeInTheDocument();
      expect(drawer.queryByText('审批提交失败，请保留意见并刷新确认状态。')).not.toBeInTheDocument();
      expect(drawer.queryAllByText('详情刷新暂不可用')).toHaveLength(failedRead === 'detail' ? 1 : 0);
      expect(drawer.queryAllByText(/不会自动重复提交/)).toHaveLength(failedRead === 'detail' ? 1 : 0);

      // Explicit reconciliation is a read, never a retry of the already successful write.
      await user.click(drawer.getByRole('button', { name: '重新读取状态' }));
      await drawer.findByRole('heading', { name: '人员与审批策略' });
      expect(controller.detail).toHaveBeenCalledTimes(3);
      expect(drawer.queryByRole('button', { name: '确认执行' })).not.toBeInTheDocument();
      expect(drawer.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
      expect(drawer.getByText('已提交，刷新失败')).toHaveAttribute('role', 'status');
      expect(controller.resolve).toHaveBeenCalledTimes(1);
    },
  );
});
