/** @jest-environment jsdom */
import { WorkflowWaitCard } from '@/components/WorkflowWaitCards';
import type { HumanWaitCard } from '@/domain/workflowWaitCards';
import { getWorkflowApproval, resolveWorkflowApproval } from '@/services/backendApi/workflowWaitCards';
import type { PanelContentProps } from '@tc-chat/ui/es/SidePanelContent';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { TextEncoder } from 'util';

jest.mock('@/services/backendApi/workflowWaitCards', () => ({
  getWorkflowApproval: jest.fn(),
  resolveWorkflowApproval: jest.fn(),
}));
jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({ getHumanIdentity: () => ({ status: 'available', value: { userId: 'reviewer-1' } }) }),
}));
jest.mock('@tc-chat/ui/es/MarkdownRender', () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <div>{content}</div>,
}));

const approval = {
  version: 1,
  kind: 'approval',
  flowId: 'flow-1',
  nodeId: 'review',
  title: '审核结果',
  approvalCardId: 42,
};
const human: HumanWaitCard = {
  version: 1,
  kind: 'human',
  flowId: 'flow-1',
  nodeId: 'human',
  title: '核对产物',
  markdown: '请核对真实产物',
  sessionKey: 'session-1',
  waitId: 'wait-1',
  fields: [{ name: 'count', label: '数量', type: 'number', required: true }],
  actions: [
    { action: 'confirm', label: '确认产物' },
    { action: 'reject', label: '驳回产物', inputKeys: [], validateInputs: false },
  ],
  copy: { notePlaceholder: '补充此次意见' },
};
const detail = {
  id: 42,
  flowId: 'flow-1',
  nodeId: 'review',
  workflowId: 'workflow-1',
  workflowTitle: '动态流程',
  approvalType: 'CUSTOM',
  message: '请检查',
  cardFields: [{ label: '产物', value: 'report.csv' }],
  approverIds: ['reviewer-1', 'reviewer-2'],
  approverNames: ['一号', '二号'],
  approvalPolicy: 'all',
  approvedBy: [],
  rejectedBy: [],
  status: 'pending',
  deliveryMode: 'card-web',
  createdAt: 100,
  resolvedAt: null,
  isApprover: false,
  display: { confirmLabel: '核准', rejectLabel: '退回修改', notePlaceholder: '请填写审批意见' },
};
const getApproval = jest.mocked(getWorkflowApproval);
const resolveApproval = jest.mocked(resolveWorkflowApproval);
function panel(content: unknown): PanelContentProps {
  return {
    params: { content: JSON.stringify(content) },
    payload: {},
    onAction: jest.fn(),
    onInteraction: jest.fn(),
    tab: { id: 'inline-card', title: '工作流', type: 'workflowWait.WaitCard' },
  };
}

beforeAll(() => {
  Object.assign(globalThis, { TextEncoder });
  HTMLElement.prototype.scrollIntoView = jest.fn();
});
beforeEach(() => {
  jest.clearAllMocks();
  getApproval.mockResolvedValue(detail as never);
});
afterEach(() => {
  jest.useRealTimers();
  delete (window as unknown as Record<string, unknown>).aixBridge;
});

it('只解析 params.content 正式协议，畸形数据不触发 API/动作', () => {
  render(<WorkflowWaitCard {...panel({ mode: 'approval', id: 42 })} />);
  expect(screen.getByRole('alert').textContent).toMatch(/卡片/);
  expect(getApproval).not.toHaveBeenCalled();
});

it.each([{ id: 43 }, { flowId: 'other-flow' }, { nodeId: 'other-node' }])(
  '审批身份必须完全匹配 %p，失配不显示操作',
  async (mismatch) => {
    getApproval.mockResolvedValue({ ...detail, ...mismatch } as never);
    render(<WorkflowWaitCard {...panel(approval)} />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/不匹配/);
    expect(screen.queryByRole('button', { name: '核准' })).toBeNull();
  },
);

it('展示真实字段/动态文案，Cookie提交只带动作和备注，忽略 isApprover=false 展示hint', async () => {
  resolveApproval.mockResolvedValue({
    ok: true,
    status: 'pending',
    approvedBy: ['reviewer-1'],
    rejectedBy: [],
  } as never);
  getApproval
    .mockResolvedValueOnce(detail as never)
    .mockResolvedValue({ ...detail, approvedBy: ['reviewer-1'] } as never);
  render(<WorkflowWaitCard {...panel(approval)} />);
  expect(await screen.findByText('report.csv')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('审批意见（选填）'), { target: { value: '同意本次内容' } });
  fireEvent.click(screen.getByRole('button', { name: '核准' }));
  await waitFor(() => expect(resolveApproval).toHaveBeenCalledWith(42, { action: 'approve', comment: '同意本次内容' }));
  expect(await screen.findByText(/会签.*待审批|待审批.*会签/)).toBeTruthy();
  expect(screen.queryByText('已通过')).toBeNull();
});

it('同一提交防重，失败保留表单并允许重试，不能显示已通过', async () => {
  let rejectRequest!: (reason: Error) => void;
  resolveApproval.mockImplementationOnce(
    () =>
      new Promise((_resolve, reject) => {
        rejectRequest = reject;
      }),
  );
  render(<WorkflowWaitCard {...panel(approval)} />);
  const button = await screen.findByRole('button', { name: '核准' });
  fireEvent.click(button);
  fireEvent.click(button);
  expect(resolveApproval).toHaveBeenCalledTimes(1);
  await act(async () => rejectRequest(new Error('权限已变更')));
  expect((await screen.findByRole('alert')).textContent).toContain('权限已变更');
  expect((button as HTMLButtonElement).disabled).toBe(false);
  expect(screen.queryByText('已通过')).toBeNull();
});

it('复杂 sections 不伪造表单，提供真实详情入口', async () => {
  getApproval.mockResolvedValue({ ...detail, sections: [{ id: 'assets', title: '资产选择', fields: [] }] } as never);
  render(<WorkflowWaitCard {...panel(approval)} />);
  expect(await screen.findByText('查看审批详情')).toBeTruthy();
  expect(screen.queryByRole('button', { name: '核准' })).toBeNull();
});

it('轮询真实状态、终态停止；卸载取消未完成请求', async () => {
  jest.useFakeTimers();
  getApproval.mockResolvedValueOnce(detail as never).mockResolvedValue({ ...detail, status: 'expired' } as never);
  const view = render(<WorkflowWaitCard {...panel(approval)} />);
  await act(async () => {
    await Promise.resolve();
  });
  await act(async () => {
    jest.advanceTimersByTime(5000);
  });
  expect(screen.getByText('已过期')).toBeTruthy();
  const calls = getApproval.mock.calls.length;
  await act(async () => {
    jest.advanceTimersByTime(20000);
  });
  expect(getApproval).toHaveBeenCalledTimes(calls);
  view.unmount();
  expect(getApproval.mock.calls[0][1]?.aborted).toBe(true);
});

it('human 动态必填确认校验，驳回跳过确认字段；只准备命令并明确仍待发送', async () => {
  const insert = jest.fn();
  Object.assign(window, { aixBridge: { getInputRef: () => ({ getValue: () => '', insert }) } });
  render(<WorkflowWaitCard {...panel(human)} />);
  expect(screen.getByText('请核对真实产物')).toBeTruthy();
  expect(screen.getByPlaceholderText('补充此次意见')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '确认产物' }));
  expect((await screen.findByRole('alert')).textContent).toContain('数量');
  fireEvent.click(screen.getByRole('button', { name: '驳回产物' }));
  expect(await screen.findByText(/待发送，不代表已确认/)).toBeTruthy();
  expect(insert).toHaveBeenCalledTimes(1);
  const command = insert.mock.calls[0][0] as string;
  expect(JSON.parse(Buffer.from(command.slice('/workflow respond '.length), 'base64url').toString()).action).toBe(
    'reject',
  );
  expect(screen.queryByText('已完成')).toBeNull();
});

it('human 不覆盖已有草稿，复制不可用时展示手动命令与目标会话', async () => {
  const insert = jest.fn();
  Object.assign(window, { aixBridge: { getInputRef: () => ({ getValue: () => '已有草稿', insert }) } });
  render(<WorkflowWaitCard {...panel(human)} />);
  fireEvent.click(screen.getByRole('button', { name: '驳回产物' }));
  expect(await screen.findByLabelText('待发送命令')).toBeTruthy();
  expect(insert).not.toHaveBeenCalled();
  expect(screen.getByText(/session-1/)).toBeTruthy();
});

it('直接读取 SDK params.content 对象，不使用 payload/data 等旁路字段', async () => {
  const props = panel(approval);
  props.params.content = approval;
  props.params.data = { ...approval, approvalCardId: 999 };
  render(<WorkflowWaitCard {...props} />);
  await screen.findByText('report.csv');
  expect(getApproval.mock.calls[0][0]).toBe(42);
});

it('human 下拉选项保留 false 和 0，备注与数值按协议编码，不自动发送', async () => {
  const insert = jest.fn();
  const submit = jest.fn();
  Object.assign(window, { aixBridge: { getInputRef: () => ({ getValue: () => '', insert }), submit } });
  const data: HumanWaitCard = {
    ...human,
    fields: [
      { name: 'count', label: '数量', type: 'number', required: true },
      { name: 'accepted', label: '是否接受', type: 'boolean', required: true },
      { name: 'level', label: '级别', type: 'number', options: [0, 1], required: true },
    ],
  };
  render(<WorkflowWaitCard {...panel(data)} />);
  fireEvent.change(screen.getByRole('spinbutton', { name: '数量' }), { target: { value: '0' } });
  fireEvent.keyDown(screen.getByRole('combobox', { name: '是否接受' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('option', { name: '否' }));
  fireEvent.keyDown(screen.getByRole('combobox', { name: '级别' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('option', { name: '0' }));
  fireEvent.change(screen.getByLabelText('备注（选填）'), { target: { value: '核对😀' } });
  fireEvent.click(screen.getByRole('button', { name: '确认产物' }));
  await screen.findByText(/待发送，不代表已确认/);
  const response = JSON.parse(
    Buffer.from(insert.mock.calls[0][0].slice('/workflow respond '.length), 'base64url').toString(),
  );
  expect(response.input).toEqual({ count: 0, accepted: false, level: 0 });
  expect(response.note).toBe('核对😀');
  expect(submit).not.toHaveBeenCalled();
});

it('审批失败后真正重试成功，并只使用后端返回终态', async () => {
  resolveApproval.mockRejectedValueOnce(new Error('临时失败')).mockResolvedValueOnce({
    ok: true,
    action: 'reject',
    status: 'rejected',
    approvedBy: [],
    rejectedBy: ['reviewer-1'],
    comment: '重试意见',
  });
  render(<WorkflowWaitCard {...panel(approval)} />);
  fireEvent.click(await screen.findByRole('button', { name: '退回修改' }));
  await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: '退回修改' }));
  expect(await screen.findByText('已驳回')).toBeTruthy();
  expect(resolveApproval).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('button', { name: '退回修改' })).toBeNull();
});

it('轮询转入终态时清除旧的会签待审批提示', async () => {
  jest.useFakeTimers();
  resolveApproval.mockResolvedValue({
    ok: true,
    action: 'approve',
    status: 'pending',
    approvedBy: ['reviewer-1'],
    rejectedBy: [],
    comment: null,
  });
  getApproval.mockResolvedValueOnce(detail as never).mockResolvedValue({ ...detail, status: 'approved' } as never);
  render(<WorkflowWaitCard {...panel(approval)} />);
  await act(async () => {
    await Promise.resolve();
  });
  fireEvent.click(screen.getByRole('button', { name: '核准' }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.getByText(/会签尚未完成/)).toBeTruthy();
  await act(async () => {
    jest.advanceTimersByTime(5000);
  });
  expect(screen.getByText('已通过')).toBeTruthy();
  expect(screen.queryByText(/会签尚未完成/)).toBeNull();
});

it('晚到的旧轮询不能覆盖更新的审批提交终态', async () => {
  jest.useFakeTimers();
  let resolvePoll!: () => void;
  getApproval.mockResolvedValueOnce(detail as never).mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolvePoll = () => resolve(detail as never);
      }),
  );
  resolveApproval.mockResolvedValue({
    ok: true,
    action: 'approve',
    status: 'approved',
    approvedBy: ['reviewer-1'],
    rejectedBy: [],
    comment: null,
  });
  render(<WorkflowWaitCard {...panel(approval)} />);
  await act(async () => {
    await Promise.resolve();
  });
  await act(async () => {
    jest.advanceTimersByTime(5000);
  });
  fireEvent.click(screen.getByRole('button', { name: '核准' }));
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.getByText('已通过')).toBeTruthy();
  await act(async () => {
    resolvePoll();
  });
  expect(screen.getByText('已通过')).toBeTruthy();
  expect(screen.queryByRole('button', { name: '核准' })).toBeNull();
});

it('复杂审批详情同时显示 expected/actual 的 caption 和真实值，不用 caption 替代内容', async () => {
  getApproval.mockResolvedValue({
    ...detail,
    sections: [
      {
        id: 'assets',
        title: '资产选择',
        fields: [
          {
            id: 'table',
            label: '数据表',
            expectedLabel: 'AI推荐',
            expected: 'recommended.table',
            actualLabel: '当前值',
            actual: 'current.table',
          },
        ],
      },
    ],
  } as never);
  render(<WorkflowWaitCard {...panel(approval)} />);
  const summary = await screen.findByText('查看审批详情');
  fireEvent.click(summary);
  expect(summary.closest('details')?.open).toBe(true);
  expect(screen.getByText('AI推荐')).toBeTruthy();
  expect(screen.getByText('recommended.table')).toBeTruthy();
  expect(screen.getByText('当前值')).toBeTruthy();
  expect(screen.getByText('current.table')).toBeTruthy();
});
