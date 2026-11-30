import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationService } from '../../../api/callback-compensation';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationDeferred as deferred,
  callbackCompensationPreview as preview,
} from './fixtures';
const identity = vi.hoisted(() => ({ actorId: 'admin', scopeKey: 'main', generation: 1 }));
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({ useCallbackCompensationIdentity: () => identity }));
vi.mock('../../../api/callback-compensation', () => ({
  callbackCompensationService: { capabilities: vi.fn(), preview: vi.fn(), execute: vi.fn() },
}));
const service = vi.mocked(callbackCompensationService);
async function open() {
  await act(async () => {});
  fireEvent.click(screen.getByRole('button', { name: '终态回调补偿' }));
}
async function click(name: string) { await act(async () => { fireEvent.click(screen.getByRole('button', { name })); }); }
async function confirm() {
  await click('生成预览');
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-eligible' }));
  await click('下一步：确认补偿');
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '人工核实后只补发通知消息' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
}
beforeEach(() => {
  vi.resetAllMocks(); identity.generation++; identity.actorId = 'admin';
  service.capabilities.mockImplementation(async (workflowId) => ({ ...capabilities, workflowId }));
  service.preview.mockResolvedValue(preview);
  service.execute.mockResolvedValue({ itemId: 'eligible', flowId: 'run-eligible', state: 'received', auditPending: false, httpStatus: 204 });
});
afterEach(() => vi.useRealTimers());

it('only exposes the entry after real capabilities, makes no requests without selection, and safely hides denials', async () => {
  const view = render(<CallbackCompensation workflowId="" />);
  expect(service.capabilities).not.toHaveBeenCalled();
  service.capabilities.mockRejectedValue(Object.assign(new Error('private'), { status: 403 }));
  view.rerender(<CallbackCompensation workflowId="wf/a" />);
  await waitFor(() => expect(service.capabilities).toHaveBeenCalledOnce());
  expect(screen.queryByRole('button', { name: '终态回调补偿' })).not.toBeInTheDocument();
  expect(document.body.textContent).not.toContain('private');
});
it('defaults to an absolute 24h range and keeps actual preview eligibility, filters and sanitized payload', async () => {
  render(<CallbackCompensation workflowId="wf/a" />); await open();
  const from = screen.getByLabelText('开始时间') as HTMLInputElement, to = screen.getByLabelText('结束时间') as HTMLInputElement;
  expect(new Date(to.value).getTime() - new Date(from.value).getTime()).toBe(86400000);
  expect(screen.getByText(/时区：/)).toBeInTheDocument();
  await click('生成预览');
  expect(service.preview.mock.calls[0][1]).toMatchObject({ configId: 'cfg', limit: 20, from: expect.any(String), to: expect.any(String) });
  expect(screen.getByRole('checkbox', { name: '选择 run-eligible' })).toBeEnabled();
  for (const id of ['delivered', 'review', 'ineligible']) expect(screen.getByRole('checkbox', { name: `选择 run-${id}` })).toBeDisabled();
  await click('已有回调记录');
  expect(screen.queryByText('run-eligible')).not.toBeInTheDocument();
  expect(screen.getByText('run-delivered')).toBeInTheDocument();
  await click('全部');
  expect(screen.getByText(/"redacted": true/)).toBeInTheDocument();
  expect(service.execute).not.toHaveBeenCalled();
});
it('validates bounded IDs and prevents duplicate in-flight previews before the busy render', async () => {
  const pending = deferred<typeof preview>(); service.preview.mockReturnValue(pending.promise);
  render(<CallbackCompensation workflowId="wf/a" />); await open();
  await click('按运行 ID');
  const ids = screen.getByRole('textbox', { name: '运行 IDs（可选）' });
  fireEvent.change(ids, { target: { value: Array.from({ length: 101 }, (_, i) => `r${i}`).join(',') } });
  await click('生成预览');
  expect(screen.getByRole('alert')).toHaveTextContent('100'); expect(service.preview).not.toHaveBeenCalled();
  fireEvent.change(ids, { target: { value: 'r1,r2,r1' } });
  const generate = screen.getByRole('button', { name: '生成预览' });
  act(() => { fireEvent.click(generate); fireEvent.click(generate); });
  expect(service.preview).toHaveBeenCalledOnce();
  expect(service.preview.mock.calls[0][1]).toEqual({ configId: 'cfg', flowIds: ['r1', 'r2'] });
  expect(generate).toBeDisabled();
  await act(async () => pending.resolve(preview));
});
it('expires preview confirmation without sending and requires a fresh read', async () => {
  vi.useFakeTimers();
  service.preview.mockResolvedValue({ ...preview, expiresAt: new Date(Date.now() + 10000).toISOString() });
  await act(async () => { render(<CallbackCompensation workflowId="wf/a" />); }); await open(); await confirm();
  await act(async () => { await vi.advanceTimersByTimeAsync(11000); });
  expect(screen.getByRole('button', { name: '确认执行补偿' })).toBeDisabled();
  await click('确认执行补偿');
  expect(service.execute).not.toHaveBeenCalled();
});
it.each(['workflow', 'actor', 'generation', 'environment'] as const)('aborts stale execution and stops subsequent sends after %s changes', async (change) => {
  if (change === 'environment') vi.useFakeTimers();
  const pending = deferred<Awaited<ReturnType<typeof service.execute>>>(); service.execute.mockReturnValueOnce(pending.promise);
  service.preview.mockResolvedValue({ ...preview, items: [preview.items[0], { ...preview.items[0], itemId: 'second', flowId: 'run-2' }] });
  let view!: ReturnType<typeof render>;
  await act(async () => { view = render(<CallbackCompensation workflowId="wf/a" />); }); await open();
  await click('生成预览'); fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' })); await click('下一步：确认补偿');
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '人工核实后仅补发终态通知消息' } });
  for (const checkbox of screen.getAllByRole('checkbox')) fireEvent.click(checkbox);
  await click('确认执行补偿');
  const signal = service.execute.mock.calls[0][2]!;
  if (change === 'environment') {
    service.capabilities.mockResolvedValue({ ...capabilities, environment: 'PROD' });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  } else {
    if (change === 'actor') identity.actorId = 'other';
    if (change === 'generation') identity.generation++;
    view.rerender(<CallbackCompensation workflowId={change === 'workflow' ? 'other' : 'wf/a'} />);
  }
  expect(signal.aborted).toBe(true);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  await act(async () => pending.resolve({ itemId: 'eligible', flowId: 'run-eligible', state: 'received', auditPending: false }));
  expect(service.execute).toHaveBeenCalledOnce();
  expect(document.body.textContent).not.toContain('run-eligible');
});
it('fences a late capabilities read when execute denies identity and never sends the next item', async () => {
  const pending = deferred<Awaited<ReturnType<typeof service.execute>>>(); service.execute.mockReturnValue(pending.promise);
  render(<CallbackCompensation workflowId="wf/a" />); await open(); await confirm(); await click('确认执行补偿');
  const capability = deferred<typeof capabilities>(); service.capabilities.mockReturnValueOnce(capability.promise);
  vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
  await act(async () => pending.reject(Object.assign(new Error('private'), { status: 403, data: { code: 'COMPENSATION_ADMIN_REQUIRED' } })));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  await act(async () => capability.resolve(capabilities));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('补偿权限已失效');
});

it('stops subsequent sends when capability execution is paused while the current POST is in flight', async () => {
  const interval = vi.spyOn(window, 'setInterval');
  try {
    const pending = deferred<Awaited<ReturnType<typeof service.execute>>>(); service.execute.mockReturnValueOnce(pending.promise);
    service.preview.mockResolvedValue({ ...preview, items: [preview.items[0], { ...preview.items[0], itemId: 'second', flowId: 'run-2' }] });
    render(<CallbackCompensation workflowId="wf/a" />); await open(); await click('生成预览');
    fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' })); await click('下一步：确认补偿');
    fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '人工核实后只补发终态通知消息' } });
    for (const checkbox of screen.getAllByRole('checkbox')) fireEvent.click(checkbox);
    await click('确认执行补偿');
    service.capabilities.mockResolvedValue({ ...capabilities, executionEnabled: false, blockedReasons: ['EXECUTION_DISABLED'] });
    await act(async () => { (interval.mock.calls.find(([, delay]) => delay === 5000)![0] as () => void)(); });
    await act(async () => pending.resolve({ itemId: 'eligible', flowId: 'run-eligible', state: 'received', auditPending: false }));
    expect(service.execute).toHaveBeenCalledOnce();
    expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  } finally { interval.mockRestore(); }
});
