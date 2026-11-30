import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import type {
  CallbackCompensationNotifyEvent,
  CallbackCompensationPreview,
} from '../../../models/callbackCompensationTypes';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationPreview as historicalPreview,
} from './fixtures';

const identity = vi.hoisted(() => ({ actorId: 'terminal-admin', scopeKey: 'terminal-test', generation: 1 }));
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => identity,
}));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), execute: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
const terminalMetadata: { runStatus: string; notifyEvent: CallbackCompensationNotifyEvent }[] = [
  { runStatus: 'succeeded', notifyEvent: 'workflow_succeeded' },
  { runStatus: 'completed', notifyEvent: 'workflow_succeeded' },
  { runStatus: 'failed', notifyEvent: 'workflow_failed' },
  { runStatus: 'cancelled', notifyEvent: 'workflow_cancelled' },
  { runStatus: 'canceled', notifyEvent: 'workflow_cancelled' },
  { runStatus: 'aborted', notifyEvent: 'workflow_cancelled' },
];
const terminalItems = terminalMetadata.map((metadata) => ({
  ...historicalPreview.items[0], ...metadata, itemId: metadata.runStatus, flowId: `run-${metadata.runStatus}`,
}));
const preview: CallbackCompensationPreview = {
  ...historicalPreview,
  items: [
    ...terminalItems,
    { ...terminalItems[2], itemId: 'recorded', flowId: 'run-recorded', status: 'delivered', reasons: ['CALLBACK_LOG_EXISTS'] },
    { ...terminalItems[3], itemId: 'unsubscribed', flowId: 'run-unsubscribed', status: 'eligible', reasons: ['NO_TERMINAL_CALLBACK_LOG'] },
    { ...historicalPreview.items[3], runStatus: 'running' },
  ],
  summary: { eligible: 7, delivered: 1, ineligible: 1, review: 0 },
};
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  identity.scopeKey = `terminal-test-${++identity.generation}`;
  service.capabilities.mockResolvedValue(capabilities);
  service.preview.mockResolvedValue(preview);
  service.execute.mockImplementation(async (_scope, input) => ({
    itemId: input.itemId, flowId: input.flowId, state: 'received', auditPending: false,
    ...terminalMetadata.find((item) => item.runStatus === input.itemId), httpStatus: 204,
  }));
});
async function scan() {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  fireEvent.click(await screen.findByRole('button', { name: '终态回调补偿' }));
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  await screen.findByRole('region', { name: '补偿预览明细' });
}

it.each(['failed', 'cancelled'])('permits a server-eligible %s run without a workflow-success prerequisite', async (runStatus) => {
  const item = terminalItems.find((row) => row.runStatus === runStatus)!;
  service.preview.mockResolvedValue({ ...preview, items: [item], summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 } });
  await scan();
  const row = screen.getByRole('row', { name: new RegExp(item.flowId) });
  expect(within(row).getByText(item.notifyEvent)).toBeInTheDocument();
  expect(within(row).getByRole('checkbox')).toBeEnabled();
  fireEvent.click(within(row).getByRole('checkbox'));
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeEnabled();
  expect(service.execute).not.toHaveBeenCalled();
});

it('selects a mixed terminal preview and keeps workflow failure/cancellation separate from live HTTP progress and results', async () => {
  await scan();
  for (const item of terminalItems) {
    const row = screen.getByRole('row', { name: new RegExp(`选择 ${item.flowId} `) });
    expect(row).toHaveTextContent(`（${item.runStatus}）`);
    expect(within(row).getByText(item.notifyEvent)).toBeInTheDocument();
    expect(within(row).getByRole('checkbox')).toBeEnabled();
  }
  for (const id of ['recorded', 'ineligible'])
    expect(screen.getByRole('checkbox', { name: `选择 run-${id}` })).toBeDisabled();
  expect(screen.getByRole('checkbox', { name: '选择 run-unsubscribed' })).toBeEnabled();
  expect(screen.queryByText('配置未订阅该运行对应的终态事件')).not.toBeInTheDocument();
  expect(screen.getByText('运行尚未进入终态')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' }));
  expect(screen.getByText('已选择 7 项')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认补偿' }));
  expect(screen.getByRole('heading', { name: '确认补发终态通知' })).toBeInTheDocument();
  expect(screen.getByText(/仅补偿已处于终态且没有/)).toBeInTheDocument();
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  expect(screen.getAllByText(/缺少回调日志.*重复通知/)).toHaveLength(1);
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '核实各终态运行缺失回调记录后补发通知' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  fireEvent.click(screen.getByRole('button', { name: '确认执行补偿' }));
  await screen.findByRole('heading', { name: '全部通知已获 HTTP 接收' });
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toHaveTextContent('不改变工作流自身的成功、失败或取消状态');
  for (const item of terminalItems) {
    const row = screen.getByRole('row', { name: new RegExp(`${item.flowId} `) });
    expect(row).toHaveTextContent(`（${item.runStatus}）`);
    expect(within(row).getByText(item.notifyEvent)).toBeInTheDocument();
    expect(within(row).getByText('HTTP 已接收')).toBeInTheDocument();
  }
  expect(service.execute.mock.calls.map((call) => call[1].itemId)).toEqual([...terminalItems.map((item) => item.itemId), 'unsubscribed']);
});

it('shows historical preview metadata as unavailable rather than deriving an event from eligibility or payload', async () => {
  service.preview.mockResolvedValue({
    ...historicalPreview,
    items: [{ ...historicalPreview.items[0], payload: { redacted: true, status: 'failed' } }],
  });
  await scan();
  const row = screen.getByRole('row', { name: /run-eligible/ });
  expect(within(row).getAllByText('服务端未提供')).toHaveLength(2);
  expect(row).not.toHaveTextContent('workflow_succeeded');
  expect(row).not.toHaveTextContent('workflow_failed');
  expect(within(row).getByRole('checkbox')).toBeEnabled();
});
