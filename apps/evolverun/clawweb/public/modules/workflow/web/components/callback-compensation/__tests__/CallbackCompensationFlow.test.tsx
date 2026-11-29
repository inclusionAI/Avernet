import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import type { CallbackCompensationBatch } from '../../../models/callbackCompensationTypes';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationDeferred as deferred,
  callbackCompensationPreview as preview,
} from './fixtures';

const identity = vi.hoisted(() => ({ actorId: 'flow-admin', scopeKey: 'flow-test', generation: 1 }));
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => identity,
}));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), create: vi.fn(), batch: vi.fn(), stop: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
const selectedPreview = {
  ...preview,
  items: [...preview.items, { ...preview.items[0], itemId: 'eligible-2', flowId: 'run-2' },
    { ...preview.items[0], itemId: 'eligible-3', flowId: 'run-3' }],
  summary: { ...preview.summary, eligible: 3 },
};
function batch(states: CallbackCompensationBatch['items'][number]['state'][], auditPending = false): CallbackCompensationBatch {
  return {
    batchId: 'flow-batch', workflowId: capabilities.workflowId, environment: capabilities.environment,
    status: states.includes('queued') || states.includes('sending') ? 'running' : 'completed',
    counts: {}, // Progress must be derived from the actual per-item results, not an optimistic counter.
    items: states.map((state, index) => ({
      itemId: `item-${index}`, flowId: `run-${index}`, state, auditPending,
      ...(state === 'received' ? { httpStatus: 204 } : {}),
    })),
  };
}
function currentStep() {
  return screen.getByRole('list', { name: '补偿步骤' }).querySelector('[aria-current="step"]')!;
}
async function open() {
  fireEvent.click(await screen.findByRole('button', { name: '成功回调补偿' }));
  return screen.getByRole('dialog');
}
async function confirm() {
  await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  fireEvent.click(await screen.findByRole('checkbox', { name: '全选可补偿记录' }));
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认补偿' }));
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '核实完成记录后补发成功通知' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
}
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  identity.scopeKey = `flow-test-${++identity.generation}`;
  service.capabilities.mockResolvedValue(capabilities);
  service.preview.mockResolvedValue(selectedPreview);
  service.create.mockResolvedValue(batch(['queued', 'queued', 'queued']));
  service.batch.mockResolvedValue(batch(['queued', 'queued', 'queued']));
});

it('keeps the same dialog through preview loading, failure/retry and the corresponding data view', async () => {
  const read = deferred<typeof preview>();
  service.preview.mockReturnValueOnce(read.promise);
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  const dialog = await open();
  expect(currentStep()).toHaveTextContent('选择范围');
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  expect(screen.getByRole('status')).toHaveTextContent('正在生成所选范围的数据预览');
  expect(screen.getByRole('button', { name: '生成预览' })).toBeDisabled();
  expect(screen.getByRole('dialog')).toBe(dialog);
  await act(async () => read.reject(new Error('raw private server failure')));
  expect(screen.getByRole('alert')).toHaveTextContent('预览暂时不可用');
  expect(screen.queryByText(/raw private/)).not.toBeInTheDocument();
  expect(screen.getByRole('dialog')).toBe(dialog);
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  expect(await screen.findByText('run-2')).toBeInTheDocument();
  expect(currentStep()).toHaveTextContent('数据预览');
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(screen.getByText(/共 6 条记录/)).toBeInTheDocument();
  expect(service.create).not.toHaveBeenCalled();
});

it('selects only eligible records and requires both acknowledgements before starting', async () => {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  const selectAll = await screen.findByRole('checkbox', { name: '全选可补偿记录' });
  expect(selectAll).not.toBeChecked();
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-eligible' }));
  expect((selectAll as HTMLInputElement).indeterminate).toBe(true);
  fireEvent.click(selectAll);
  expect(screen.getByRole('checkbox', { name: '选择 run-2' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: '选择 run-delivered' })).not.toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认补偿' }));
  expect(currentStep()).toHaveTextContent('数据预览');
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '核实完成记录后补发成功通知' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  expect(screen.getByRole('button', { name: '确认创建补偿批次' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  expect(screen.getByRole('button', { name: '确认创建补偿批次' })).toBeEnabled();
});

it('shows real processed progress, waits for audit repair and then enters a separate HTTP-success result', async () => {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await confirm();
  const dialog = screen.getByRole('dialog');
  const created = deferred<CallbackCompensationBatch>();
  service.create.mockReturnValueOnce(created.promise);
  fireEvent.click(screen.getByRole('button', { name: '确认创建补偿批次' }));
  expect(currentStep()).toHaveTextContent('补偿进度');
  expect(screen.getByText('正在创建补偿批次…')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '使用同一请求重试' })).toBeDisabled();
  await act(async () => created.resolve(batch(['received', 'sending', 'queued'])));
  const progress = screen.getByRole('progressbar', { name: '补偿处理进度' });
  expect(progress).toHaveAttribute('aria-valuenow', '33');
  expect(screen.getByRole('dialog')).toBe(dialog);
  service.batch.mockResolvedValueOnce(batch(['received', 'received', 'received'], true));
  fireEvent.click(screen.getByRole('button', { name: '刷新批次' }));
  await waitFor(() => expect(progress).toHaveAttribute('aria-valuenow', '100'));
  expect(currentStep()).toHaveTextContent('补偿进度');
  expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
  service.batch.mockResolvedValueOnce(batch(['received', 'received', 'received']));
  fireEvent.click(screen.getByRole('button', { name: '刷新批次' }));
  await waitFor(() => expect(currentStep()).toHaveTextContent('最终结果'));
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(screen.getByRole('button', { name: '完成，返回运行概览' })).toBeEnabled();
  expect(service.create).toHaveBeenCalledTimes(1);
  expect(service.create.mock.calls[0][1].itemIds).toEqual(['eligible', 'eligible-2', 'eligible-3']);
  fireEvent.click(screen.getByRole('button', { name: '完成，返回运行概览' }));
  await open();
  expect(currentStep()).toHaveTextContent('最终结果');
  expect(service.create).toHaveBeenCalledTimes(1);
});

it('keeps an empty preview visible without enabling compensation', async () => {
  service.preview.mockResolvedValue({ ...preview, items: [], summary: { eligible: 0, delivered: 0, review: 0, ineligible: 0 } });
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await open();
  fireEvent.click(screen.getByRole('button', { name: '生成预览' }));
  expect(await screen.findByText('所选范围没有预览项')).toBeInTheDocument();
  expect(currentStep()).toHaveTextContent('数据预览');
  expect(within(screen.getByRole('dialog')).getByRole('button', { name: '下一步：确认补偿' })).toBeDisabled();
  expect(service.create).not.toHaveBeenCalled();
});
