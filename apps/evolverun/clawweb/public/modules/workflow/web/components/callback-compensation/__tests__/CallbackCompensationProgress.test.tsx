import { expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { callbackCompensationBatchResolved } from '../../../models/callbackCompensation';
import type { CallbackCompensationBatch, CallbackCompensationItemState } from '../../../models/callbackCompensationTypes';
import type { CallbackCompensationState } from '../../../hooks/callback-compensation/useCallbackCompensation';
import { CallbackCompensationBatch as Progress } from '../CallbackCompensationBatch';
import { CallbackCompensationResult } from '../CallbackCompensationResult';
function batch(states: CallbackCompensationItemState[], status: CallbackCompensationBatch['status'] = 'running'): CallbackCompensationBatch {
  return { batchId: 'preview-local-display', workflowId: 'workflow', environment: 'test', status,
    counts: { received: 999 }, items: states.map((state, i) => ({ itemId: `i-${i}`, flowId: `run-${i}`, state, auditPending: false })) };
}
function state(snapshot: CallbackCompensationBatch): CallbackCompensationState {
  const resolved = callbackCompensationBatchResolved(snapshot);
  return {
    open: true, setOpen: vi.fn(), range: { from: '2026-11-28T10:00', to: '2026-11-29T10:00' },
    configId: 'cfg', runIds: '', mode: 'time', updateRange: vi.fn(), preview: null, previewRange: null,
    selected: [], confirming: false, reason: '', acknowledged: false, setReason: vi.fn(), setAcknowledged: vi.fn(),
    receiptAcknowledged: false, setReceiptAcknowledged: vi.fn(), selectAll: vi.fn(), busy: null, error: '',
    expired: false, executionReady: true, canPreview: true, canExecute: false, canStartNew: resolved && !snapshot.items.some((item) => item.auditPending),
    startNew: vi.fn(), generatePreview: vi.fn(), nextPreview: vi.fn(), execute: vi.fn(), select: vi.fn(),
    modifyRange: vi.fn(), confirm: vi.fn(), back: vi.fn(), batch: {
      batch: snapshot, error: '', execute: vi.fn(), resetResolved: vi.fn(), canStartNew: resolved,
      stop: vi.fn(), canStop: snapshot.items.some((item) => item.state === 'queued'),
    },
  };
}
it('renders actual item progress and separate audit information, not misleading aggregate counts', () => {
  const value = batch(['queued', 'sending', 'received', 'failed', 'unknown', 'skipped']);
  value.items[2].auditPending = true; value.items[2].httpStatus = 202;
  value.items[4].reason = 'private-token';
  render(<Progress state={state(value)} />);
  expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '66');
  expect(screen.getByRole('progressbar', { name: '结果审计进度' })).toHaveAttribute('aria-valuenow', '50');
  expect(screen.getByRole('row', { name: /run-1/ })).toHaveTextContent('发送中');
  expect(screen.getByRole('row', { name: /run-2/ })).toHaveTextContent('审计待落库');
  expect(document.body.textContent).not.toContain('999');
  expect(document.body.textContent).not.toContain('private-token');
  expect(screen.queryByRole('button', { name: /刷新批次|重试|重发/ })).not.toBeInTheDocument();
});
it('keeps stopped in-flight execution on progress without treating skipped items as success', () => {
  const value = batch(['sending', 'skipped'], 'stopped');
  render(<CallbackCompensationResult state={state(value)} />);
  expect(screen.getByRole('region', { name: '补偿执行进度' })).toBeInTheDocument();
  expect(screen.queryByRole('region', { name: '补偿最终结果' })).not.toBeInTheDocument();
});
it('shows final received/unknown/auditPending results without inventing background audit repair or all-success', () => {
  const value = batch(['received', 'unknown', 'skipped'], 'completed');
  value.items[0].auditPending = true;
  render(<CallbackCompensationResult state={state(value)} />);
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeDisabled();
  const details = screen.getByRole('region', { name: '补偿逐项明细' });
  expect(within(details).getByRole('row', { name: /run-1/ })).toHaveTextContent('结果未知（不可重发）');
  expect(screen.getByText(/审计待落库请人工核实/)).toBeInTheDocument();
});
it('uses qualified HTTP receipt wording only for nonempty received and audit-settled local execution', () => {
  render(<CallbackCompensationResult state={state(batch(['received', 'received'], 'completed'))} />);
  expect(screen.getByRole('heading', { name: '全部通知已获 HTTP 接收' })).toBeInTheDocument();
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toHaveTextContent('HTTP 已接收不代表业务成功');
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeEnabled();
  expect(screen.getByRole('row', { name: /run-0/ })).not.toHaveTextContent('workflow_succeeded');
});
it('never turns empty completed local execution into delivery success', () => {
  render(<CallbackCompensationResult state={state(batch([], 'completed'))} />);
  expect(screen.getByRole('heading', { name: '本页执行已结束，未返回投递项' })).toBeInTheDocument();
  expect(screen.queryByText('全部通知已获 HTTP 接收')).not.toBeInTheDocument();
});
