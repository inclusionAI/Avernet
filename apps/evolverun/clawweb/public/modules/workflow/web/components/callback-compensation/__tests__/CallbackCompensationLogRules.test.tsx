import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import type { CallbackCompensationBatch } from '../../../models/callbackCompensationTypes';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationPreview as preview,
} from './fixtures';

const identity = vi.hoisted(() => ({ actorId: 'log-rule-admin', scopeKey: 'log-rules', generation: 1 }));
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => identity,
}));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), create: vi.fn(), batch: vi.fn(), stop: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
// Current capabilities do not supply a receiver identity or any receiver-idempotency proof.
const receiver = {
  configId: capabilities.configs[0].configId,
  name: capabilities.configs[0].name,
  targetOrigin: capabilities.configs[0].targetOrigin,
};
const completed: CallbackCompensationBatch = {
  batchId: 'log-rules-batch', workflowId: capabilities.workflowId, environment: capabilities.environment,
  status: 'completed', counts: { received: 1 },
  items: [{ itemId: 'eligible', flowId: 'run-eligible', state: 'received', httpStatus: 204, auditPending: false }],
};
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  identity.scopeKey = `log-rules-${++identity.generation}`;
  service.capabilities.mockResolvedValue({ ...capabilities, configs: [receiver] });
  service.preview.mockResolvedValue({ ...preview, receiver });
  service.create.mockResolvedValue(completed);
  service.batch.mockResolvedValue(completed);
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
  expect(screen.getByRole('button', { name: '确认创建补偿批次' })).toBeEnabled();
}

it('describes terminal runs and any terminal-event log match, with one nonblocking duplicate-risk hint', async () => {
  const dialog = await open();
  for (const field of ['flow_runs', 'succeeded', 'failed', 'cancelled', 'canceled', 'aborted', 'completed', 'http_callback_logs', 'workflow_id', 'flow_id', 'workflow_succeeded', 'workflow_failed', 'workflow_cancelled'])
    expect(dialog).toHaveTextContent(field);
  expect(dialog).toHaveTextContent(/status.*config_id.*回调地址/);
  expect(within(dialog).getAllByText(/日志.*重复/)).toHaveLength(1);
  expect(dialog).not.toHaveTextContent(/幂等|manifest|evidence|密钥/i);
  expect(dialog).toHaveTextContent('所选配置必须订阅该运行实际对应的终态事件');
  expect(dialog).toHaveTextContent('开始和节点事件不影响资格');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '生成预览' })).toBeEnabled();
  expect(service.preview).not.toHaveBeenCalled();
  expect(service.create).not.toHaveBeenCalled();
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
  fireEvent.click(screen.getByRole('button', { name: '确认创建补偿批次' }));
  expect(await screen.findByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  expect(screen.getByText('HTTP 已接收')).toBeInTheDocument(); // Actual HTTP outcome remains distinct.
  expect(service.create).toHaveBeenCalledTimes(1);
  expect(service.create.mock.calls[0][1]).toEqual({
    previewId: 'preview', itemIds: ['eligible'], reason: '成功运行缺失日志后补发通知', requestKey: expect.any(String),
  });
});

it('explains a newly recorded terminal-event skip and uses logs, not permanent delivery reservations, for a new preview', async () => {
  const skipped: CallbackCompensationBatch = {
    ...completed, counts: { skipped: 1 },
    items: [{ ...completed.items[0], state: 'skipped', reason: 'CALLBACK_LOG_EXISTS', httpStatus: undefined }],
  };
  service.create.mockResolvedValue(skipped);
  service.batch.mockResolvedValue(skipped);
  await scan();
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-eligible' }));
  await confirmSelected();
  fireEvent.click(screen.getByRole('button', { name: '确认创建补偿批次' }));
  const result = await screen.findByRole('region', { name: '补偿最终结果' });
  expect(result).toHaveTextContent('workflow_succeeded');
  expect(result).toHaveTextContent(/回调记录|回调日志/);
  expect(result).not.toHaveTextContent(/投递预留|不会重新获得投递资格/);
  expect(screen.getByText('该运行已有终态回调记录')).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '批次已结束，通知已跳过' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '新建补偿' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: /重发|重新发送/ })).not.toBeInTheDocument();
  expect(service.preview).toHaveBeenCalledTimes(1);
  expect(service.create).toHaveBeenCalledTimes(1);
});
