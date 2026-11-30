import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import type { CallbackCompensationExecutionResult } from '../../../models/callbackCompensationTypes';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationPreview as preview,
} from './fixtures';

const identity = vi.hoisted(() => ({ actorId: 'log-rule-admin', scopeKey: 'log-rules', generation: 1 }));
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => identity,
}));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), execute: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
// Current capabilities do not supply a receiver identity or any receiver-idempotency proof.
const receiver = {
  configId: capabilities.configs[0].configId,
  name: capabilities.configs[0].name,
  targetOrigin: capabilities.configs[0].targetOrigin,
};
const completed: CallbackCompensationExecutionResult = {
  itemId: 'eligible', flowId: 'run-eligible', state: 'received', httpStatus: 204, auditPending: false,
};
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  identity.scopeKey = `log-rules-${++identity.generation}`;
  service.capabilities.mockResolvedValue({ ...capabilities, configs: [receiver] });
  service.preview.mockResolvedValue({ ...preview, receiver });
  service.execute.mockResolvedValue(completed);
});
async function open() {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  fireEvent.click(await screen.findByRole('button', { name: '终态回调补偿' }));
  return screen.getByRole('dialog');
}
async function scan() {
  const dialog = await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  await screen.findByText('run-eligible');
  return dialog;
}
async function confirmSelected() {
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认补偿' }));
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '成功运行缺失日志后补发通知' } });
  // Preserve the original two acknowledgements; missing logs add no new blocking step.
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  expect(screen.getByRole('button', { name: '确认执行补偿' })).toBeEnabled();
}

it('describes terminal runs and any terminal-event log match, with one nonblocking duplicate-risk hint', async () => {
  const dialog = await open();
  for (const field of ['flow_runs', 'succeeded', 'failed', 'cancelled', 'canceled', 'aborted', 'completed', 'http_callback_logs', 'workflow_id', 'flow_id', 'workflow_succeeded', 'workflow_failed', 'workflow_cancelled'])
    expect(dialog).toHaveTextContent(field);
  expect(dialog).toHaveTextContent(/status.*config_id.*回调地址/);
  expect(within(dialog).getAllByText(/日志.*重复/)).toHaveLength(1);
  expect(dialog).not.toHaveTextContent(/幂等|manifest|evidence|密钥/i);
  expect(dialog).toHaveTextContent('手动补偿不受 notify_on 订阅限制');
  expect(dialog).toHaveTextContent('试运行不允许补偿');
  expect(dialog).toHaveTextContent('配置启用、有效性与安全地址校验仍保留');
  expect(dialog).toHaveTextContent('按结束时间仅补偿缺少终态回调日志');
  expect(dialog).toHaveTextContent('按运行 ID 则允许已有终态回调记录的运行显式重发');
  expect(dialog).toHaveTextContent('每次发送结果按次追加到现有 http_callback_logs，不覆盖历史记录');
  expect(dialog).toHaveTextContent('日志落库失败即停止后续发送，不会自动重试');
  expect(dialog).toHaveTextContent('开始和节点事件不影响资格');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '生成预览' })).toBeEnabled();
  expect(service.preview).not.toHaveBeenCalled();
  expect(service.execute).not.toHaveBeenCalled();
});

it('labels delivered as existing callback logs in every preview view and selects only missing-log eligible runs', async () => {
  const dialog = await scan();
  expect(screen.getAllByText('已有回调记录')).toHaveLength(3); // Summary, filter and row badge.
  expect(screen.getByRole('columnheader', { name: '服务端判断原因' })).toBeInTheDocument();
  const recorded = screen.getByRole('row', { name: /run-delivered/ });
  expect(within(recorded).getByText('已有回调记录')).toBeInTheDocument();
  expect(within(recorded).getByText('该运行已有终态回调记录')).toBeInTheDocument();
  expect(within(recorded).getByRole('checkbox')).toBeDisabled();
  expect(screen.getByText('未找到该运行的终态回调记录，可补偿')).toBeInTheDocument();
  expect(screen.getByText(/已有回调记录、需核实或不符合条件的项不可补发/)).toBeInTheDocument();
  expect(dialog).not.toHaveTextContent(/已投递|已接收|幂等/);
  fireEvent.click(screen.getByRole('button', { name: '已有回调记录' }));
  expect(screen.getByRole('button', { name: '已有回调记录' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByText('run-delivered')).toBeInTheDocument();
  expect(screen.queryByText('run-eligible')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '全部' }));
  fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' }));
  expect(screen.getByRole('checkbox', { name: '选择 run-eligible' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: '选择 run-delivered' })).not.toBeChecked();
  await confirmSelected();
  fireEvent.click(screen.getByRole('button', { name: '确认执行补偿' }));
  expect(await screen.findByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  expect(screen.getByText('HTTP 已接收')).toBeInTheDocument(); // Actual HTTP outcome remains distinct.
  expect(service.execute).toHaveBeenCalledTimes(1);
  expect(service.execute.mock.calls[0][1]).toEqual({
    configId: 'cfg', flowId: 'run-eligible', itemId: 'eligible', reason: '成功运行缺失日志后补发通知',
  });
});

it('explains a newly recorded terminal-event skip and uses logs, not permanent delivery reservations, for a new preview', async () => {
  const skipped: CallbackCompensationExecutionResult = {
    ...completed, state: 'skipped', reason: 'CALLBACK_LOG_EXISTS', httpStatus: undefined,
  };
  service.execute.mockResolvedValue(skipped);
  await scan();
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-eligible' }));
  await confirmSelected();
  fireEvent.click(screen.getByRole('button', { name: '确认执行补偿' }));
  const result = await screen.findByRole('region', { name: '补偿最终结果' });
  expect(result).toHaveTextContent('workflow_succeeded');
  expect(result).toHaveTextContent(/回调记录|回调日志/);
  expect(result).not.toHaveTextContent(/投递预留|不会重新获得投递资格/);
  expect(screen.getByText('该运行已有终态回调记录')).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '本页执行已结束，通知已跳过' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: /重发|重新发送/ })).not.toBeInTheDocument();
  expect(service.preview).toHaveBeenCalledTimes(1);
  expect(service.execute).toHaveBeenCalledTimes(1);
});
