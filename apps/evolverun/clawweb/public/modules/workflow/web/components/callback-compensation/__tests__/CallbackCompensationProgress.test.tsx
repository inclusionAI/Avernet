import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { callbackCompensationBatchResolved } from '../../../models/callbackCompensation';
import type { CallbackCompensationBatch, CallbackCompensationItemState } from '../../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../../hooks/callback-compensation/useCallbackCompensation';
import { CallbackCompensationBatch as Progress } from '../CallbackCompensationBatch';
import { CallbackCompensationResult } from '../CallbackCompensationResult';

function batch(states: CallbackCompensationItemState[], status: CallbackCompensationBatch['status'] = 'running'): CallbackCompensationBatch {
  return {
    batchId: 'batch-progress', workflowId: 'workflow', environment: 'test', status,
    counts: { received: 999 },
    items: states.map((state, index) => ({
      itemId: `item-${index}`, flowId: `run-${index}`, state, auditPending: false,
    })),
  };
}

function mockState(snapshot: CallbackCompensationBatch | null): CallbackCompensationState {
  const resolved = callbackCompensationBatchResolved(snapshot);
  return {
    open: true, setOpen: vi.fn(),
    range: { from: '2026-11-28T10:00', to: '2026-11-29T10:00' },
    configId: 'config', runIds: '', mode: 'time', updateRange: vi.fn(),
    preview: null, previewRange: null, selected: [], confirming: false,
    reason: '', acknowledged: false, setReason: vi.fn(), setAcknowledged: vi.fn(),
    receiptAcknowledged: false, setReceiptAcknowledged: vi.fn(), selectAll: vi.fn(),
    pending: null, busy: null, error: '', expired: false, executionReady: true,
    canExecute: false, canStartNew: resolved, startNew: vi.fn(),
    generatePreview: vi.fn(), execute: vi.fn(), select: vi.fn(), modifyRange: vi.fn(),
    confirm: vi.fn(), back: vi.fn(),
    batch: {
      storageKey: 'test-batch-pointer', batchId: 'batch-progress', batch: snapshot,
      busy: null, error: '', storageWarning: '', accept: vi.fn(), resetResolved: vi.fn(),
      canStartNew: resolved, refresh: vi.fn(), stop: vi.fn(),
      canStop: !!snapshot && ['queued', 'running'].includes(snapshot.status) && snapshot.items.some((item) => item.state === 'queued'),
    },
  };
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(() => { throw new Error('No network is allowed in component tests'); }));
});
afterEach(() => {
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});

describe('callback compensation execution progress', () => {
  it('shows actual terminal/item and separate audit progress, with a complete accessible detail table', () => {
    const snapshot = batch(['queued', 'sending', 'received', 'failed', 'unknown', 'skipped']);
    snapshot.items[2] = { ...snapshot.items[2], httpStatus: 202, auditPending: true };
    snapshot.items[4] = { ...snapshot.items[4], httpStatus: 503, reason: 'test-token' };
    snapshot.items[5].reason = 'ADMIN_STOP';
    render(<Progress state={mockState(snapshot)} />);

    const delivery = screen.getByRole('progressbar', { name: '补偿处理进度' });
    expect(delivery).toHaveAttribute('aria-valuemin', '0');
    expect(delivery).toHaveAttribute('aria-valuemax', '100');
    expect(delivery).toHaveAttribute('aria-valuenow', '66');
    expect(delivery).toHaveAttribute('aria-valuetext', expect.stringContaining('4 / 6'));
    const audit = screen.getByRole('progressbar', { name: '结果审计进度' });
    expect(audit).toHaveAttribute('aria-valuenow', '50');
    expect(audit).toHaveAttribute('aria-valuetext', expect.stringContaining('待补审计 1 项'));
    expect(screen.queryByText('999')).not.toBeInTheDocument();
    const details = screen.getByRole('region', { name: '补偿逐项明细' });
    expect(details).toHaveAttribute('tabindex', '0');
    const table = within(details).getByRole('table');
    expect(within(table).getAllByRole('columnheader')).toHaveLength(6);
    const labels = ['等待发送', '发送中', 'HTTP 已接收', '发送失败', '结果未知（不可重发）', '已跳过'];
    labels.forEach((label, index) => {
      const row = within(table).getByRole('row', { name: new RegExp(`run-${index}`) });
      expect(within(row).getByText(label)).toBeInTheDocument();
      expect(within(row).getByRole('rowheader', { name: `run-${index}` })).toBeInTheDocument();
    });
    expect(within(table).getByText('202')).toBeInTheDocument();
    expect(within(table).getByText('503')).toBeInTheDocument();
    expect(within(table).getByText('审计待落库')).toBeInTheDocument();
    expect(within(table).getByText('管理员已停止尚未发送的通知')).toBeInTheDocument();
    expect(within(table).getByText('服务端尚未确认安全投递条件')).toBeInTheDocument();
    expect(screen.queryByText('test-token')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
    expect(screen.queryByRole('region', { name: '补偿最终结果' })).not.toBeInTheDocument();
  });

  it('never advances for sending, and waits for pending audit even at 100% delivery', () => {
    const snapshot = batch(['queued']);
    const view = render(<Progress state={mockState(snapshot)} />);
    expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '0');
    snapshot.items[0].state = 'sending';
    view.rerender(<Progress state={mockState(snapshot)} />);
    expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '0');
    snapshot.status = 'completed';
    snapshot.items[0] = { ...snapshot.items[0], state: 'received', auditPending: true };
    view.rerender(<CallbackCompensationResult state={mockState(snapshot)} />);
    expect(screen.getByRole('region', { name: '补偿执行进度' })).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '100');
    expect(screen.getByRole('progressbar', { name: '结果审计进度' })).toHaveAttribute('aria-valuenow', '0');
    expect(screen.getByText('审计待落库')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
  });

  it('stays on progress until the server resolves the batch, even with all receipts and no pending audits', () => {
    const state = mockState(batch(['received'], 'running'));
    render(<CallbackCompensationResult state={state} />);
    expect(screen.getByRole('region', { name: '补偿执行进度' })).toBeInTheDocument();
    expect(screen.getByText('逐项结果已返回，等待服务端确认批次结束。')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
    expect(state.startNew).not.toHaveBeenCalled();
  });

  it('can stop queued work during a refresh, but locks stop and refresh during stop', () => {
    const state = mockState(batch(['queued', 'sending']));
    state.batch.busy = 'read';
    const view = render(<Progress state={state} />);
    expect(screen.getByRole('button', { name: '刷新批次' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '停止未发送项' }));
    expect(state.batch.stop).toHaveBeenCalledTimes(1);
    state.batch.busy = 'stop';
    view.rerender(<Progress state={state} />);
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '刷新批次' })).toBeDisabled();
  });

  it('does not offer stop for sending-only batches, even if a stale canStop flag is true', () => {
    const state = mockState(batch(['sending']));
    state.batch.canStop = true;
    render(<Progress state={state} />);
    fireEvent.click(screen.getByRole('button', { name: '停止未发送项' }));
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    expect(state.batch.stop).not.toHaveBeenCalled();
  });

  it('shows recovery and safe read/storage errors without manufacturing progress or success', () => {
    const state = mockState(null);
    const view = render(<Progress state={state} />);
    expect(screen.getByText('正在验证并恢复同一批次…')).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
    state.batch.error = '批次暂时无法读取，请重试同一批次；不会创建新批次。';
    state.batch.storageWarning = '本标签页无法保存批次 ID。';
    view.rerender(<Progress state={state} />);
    expect(screen.getByRole('alert')).toHaveTextContent('重试同一批次');
    expect(screen.getByText(state.batch.storageWarning)).toBeInTheDocument();
    expect(screen.queryByText('正在验证并恢复同一批次…')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '刷新批次' }));
    expect(state.batch.refresh).toHaveBeenCalledTimes(1);
    expect(state.execute).not.toHaveBeenCalled();
  });
});

describe('callback compensation final result', () => {
  it('shows success only for nonempty all-received, audit-resolved, completed batches; new compensation is explicit and state-gated', () => {
    const snapshot = batch(['received', 'received'], 'completed');
    snapshot.items[0].httpStatus = 202;
    const state = mockState(snapshot);
    state.canStartNew = false;
    state.batch.canStop = true;
    const view = render(<CallbackCompensationResult state={state} />);
    expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '全部通知已获 HTTP 接收' })).toBeInTheDocument();
    expect(screen.getByText(/2 \/ 2 项均已记录 HTTP 2xx/)).toBeInTheDocument();
    expect(screen.getByText(/HTTP 已接收不代表业务成功/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '新建补偿' }));
    expect(state.startNew).not.toHaveBeenCalled();
    expect(state.execute).not.toHaveBeenCalled();
    state.canStartNew = true;
    view.rerender(<CallbackCompensationResult state={state} />);
    expect(state.startNew).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '新建补偿' }));
    expect(state.startNew).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: '刷新批次' }));
    expect(state.batch.refresh).toHaveBeenCalledTimes(1);
    expect(state.generatePreview).not.toHaveBeenCalled();
    expect(state.execute).not.toHaveBeenCalled();
  });

  it('shows mixed results without a success claim or resend controls, preserving details and safe explanations', () => {
    const state = mockState(batch(['received', 'failed', 'unknown', 'skipped'], 'completed'));
    render(<CallbackCompensationResult state={state} />);
    expect(screen.getByRole('heading', { name: '批次已结束，部分结果需核实' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
    expect(screen.getByText('HTTP 已接收')).toBeInTheDocument();
    expect(screen.getByText('结果未知（不可重发）')).toBeInTheDocument();
    expect(screen.getByText(/HTTP 提交前发生本地失败/)).toBeInTheDocument();
    expect(screen.getByText(/请求可能已送达/)).toBeInTheDocument();
    expect(screen.getByText(/不会自动重发任何结果项/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /重试|重发|重新发送/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    expect(state.startNew).not.toHaveBeenCalled();
    expect(state.execute).not.toHaveBeenCalled();
  });

  it.each([
    ['failed', '批次已结束，本次投递失败'],
    ['unknown', '批次已结束，投递结果未知'],
    ['skipped', '批次已结束，通知已跳过'],
  ] as const)('does not claim success for an all-%s batch', (itemState, title) => {
    render(<CallbackCompensationResult state={mockState(batch([itemState], 'completed'))} />);
    expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: /重试|重发|重新发送/ })).not.toBeInTheDocument();
  });

  it.each(['received', 'skipped'] as const)('keeps a stopped all-%s batch distinct from full success', (itemState) => {
    render(<CallbackCompensationResult state={mockState(batch([itemState], 'stopped'))} />);
    expect(screen.getByText('已停止')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '补偿批次已停止' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
  });

  it('continues showing progress for stopped batches with in-flight work or pending audit', () => {
    const snapshot = batch(['sending', 'received'], 'stopped');
    snapshot.items[1].auditPending = true;
    const state = mockState(snapshot);
    render(<CallbackCompensationResult state={state} />);
    expect(screen.getByText('已停止')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '补偿执行进度' })).toBeInTheDocument();
    expect(screen.getByText('审计待落库')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '补偿最终结果' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '新建补偿' })).toBeDisabled();
  });

  it('does not turn an empty completed batch into full success', () => {
    render(<CallbackCompensationResult state={mockState(batch([], 'completed'))} />);
    expect(screen.getByRole('heading', { name: '批次已结束，未返回投递项' })).toBeInTheDocument();
    expect(screen.getByText('服务端未返回投递项，不能据此确认补偿成功。')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
  });
});


it('never infers missing historical workflow metadata from failed delivery or a completed batch', () => {
  const snapshot = batch(['failed', 'received'], 'completed');
  render(<CallbackCompensationResult state={mockState(snapshot)} />);
  for (let index = 0; index < snapshot.items.length; index++) {
    const row = screen.getByRole('row', { name: new RegExp(`run-${index}`) });
    expect(within(row).getAllByText('服务端未提供')).toHaveLength(2);
    expect(row).not.toHaveTextContent(/workflow_succeeded|workflow_failed|workflow_cancelled|运行失败|运行已完成/);
  }
  expect(screen.getByRole('heading', { name: '批次已结束，部分结果需核实' })).toBeInTheDocument();
});
