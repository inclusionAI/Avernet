import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import {
  callbackCompensationCapabilities as capabilities,
  callbackCompensationDeferred as deferred,
  callbackCompensationPreview as basePreview,
} from './fixtures';

// Exercise the actual entry, hooks, parser, native transport and dialog; only HTTP is simulated.
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => ({ actorId: 'admin', scopeKey: 'flow', generation: 1 }),
}));
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({ getClientUser: () => ({ userId: 'display-user' }) }));
const base = `/api/workflows/${encodeURIComponent(capabilities.workflowId)}/callback-compensations`;
const preview = {
  ...basePreview,
  items: [0, 1, 2].map((i) => ({ ...basePreview.items[0], itemId: `fingerprint-${i}`, flowId: `run-${i}`,
    runStatus: i === 0 ? 'failed' : 'cancelled', notifyEvent: i === 0 ? 'workflow_failed' : 'workflow_cancelled' })),
  summary: { eligible: 3, delivered: 0, review: 0, ineligible: 0 },
};
let page: unknown;
let execute: (body: Record<string, string>) => Response | Promise<Response>;
const http = vi.fn<typeof fetch>();
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), {
  status, headers: { 'Content-Type': 'application/json' },
});
const result = (index: number, state = 'received', auditPending = false) => ({
  itemId: `fingerprint-${index}`, flowId: `run-${index}`, state, auditPending,
  ...(state === 'received' ? { httpStatus: 204 } : {}),
});
const posts = (suffix: string) => http.mock.calls.filter(([url, init]) => url === `${base}/${suffix}` && init?.method === 'POST');
const step = () => screen.getByRole('list', { name: '补偿步骤' }).querySelector('[aria-current="step"]');
async function click(name: string) { await act(async () => { fireEvent.click(screen.getByRole('button', { name })); }); }
async function open() { await click('终态回调补偿'); return screen.getByRole('dialog'); }
async function ready() {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await screen.findByRole('button', { name: '终态回调补偿' });
  const dialog = await open();
  await click('生成预览');
  return dialog;
}
async function confirm() {
  fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' }));
  await click('下一步：确认补偿');
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '  核实终态记录缺失后补发通知消息  ' } });
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  expect(screen.getByRole('button', { name: '确认执行补偿' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
}
beforeEach(() => {
  page = preview;
  execute = (body) => response({ itemId: body.itemId, flowId: body.flowId, state: 'received', auditPending: false, httpStatus: 204 });
  http.mockReset();
  http.mockImplementation(async (url, init) => {
    if (url === `${base}/capabilities`) return response(capabilities);
    if (url === `${base}/preview`) return response(page);
    if (url === `${base}/execute`) return execute(JSON.parse(init?.body as string));
    throw new Error(`Obsolete or unexpected endpoint: ${url}`);
  });
  vi.stubGlobal('fetch', http);
  sessionStorage.clear(); localStorage.clear();
});
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

it('keeps all four steps in one dialog and executes selected preview fingerprints sequentially with live progress', async () => {
  const one = deferred<Response>(), two = deferred<Response>(), three = deferred<Response>();
  execute = (body) => body.itemId === 'fingerprint-0' ? one.promise : body.itemId === 'fingerprint-1' ? two.promise : three.promise;
  const dialog = await ready();
  expect(step()).toHaveTextContent('数据预览');
  expect(screen.getByText(/当前批次 3 条记录，不是范围总数/)).toBeInTheDocument();
  expect(screen.getByText(/当前范围的预览已到末批/)).toHaveTextContent('以现有回调日志重新判断，仅补偿缺少终态回调日志的运行');
  await confirm();
  const send = screen.getByRole('button', { name: '确认执行补偿' });
  act(() => { fireEvent.click(send); fireEvent.click(send); });
  expect(step()).toHaveTextContent('补偿进度');
  expect(posts('execute')).toHaveLength(1);
  expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '0');
  expect(screen.getByRole('row', { name: /run-0/ })).toHaveTextContent('发送中');
  expect(screen.getByRole('row', { name: /run-1/ })).toHaveTextContent('等待发送');
  await act(async () => one.resolve(response({ ...result(0), runStatus: 'failed', notifyEvent: 'workflow_failed' })));
  expect(posts('execute')).toHaveLength(2);
  expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '33');
  const failedRun = screen.getByRole('row', { name: /run-0/ });
  expect(failedRun).toHaveTextContent('运行失败（failed）');
  expect(failedRun).toHaveTextContent('HTTP 已接收');
  expect(failedRun).not.toHaveTextContent('发送失败');
  await act(async () => two.resolve(response(result(1))));
  expect(posts('execute')).toHaveLength(3);
  expect(screen.getByRole('progressbar', { name: '补偿处理进度' })).toHaveAttribute('aria-valuenow', '66');
  await act(async () => three.resolve(response(result(2))));
  expect(step()).toHaveTextContent('最终结果');
  expect(screen.getByRole('heading', { name: '全部通知已获 HTTP 接收' })).toBeInTheDocument();
  expect(screen.getByRole('dialog')).toBe(dialog);
  const finalResult = screen.getByRole('region', { name: '补偿最终结果' });
  expect(finalResult).toHaveTextContent('HTTP 已接收不代表业务成功');
  expect(finalResult).toHaveTextContent('时间范围仅补偿缺少终态回调日志的运行');
  expect(finalResult).toHaveTextContent('任何 workflow_succeeded、workflow_failed 或 workflow_cancelled 记录均阻止时间范围补偿');
  expect(finalResult).not.toHaveTextContent('重新预览并确认后仍可再次发送');
  for (const [index, [, init]] of posts('execute').entries()) expect(JSON.parse(init?.body as string)).toEqual({
    configId: 'cfg', itemId: `fingerprint-${index}`, flowId: `run-${index}`, reason: '核实终态记录缺失后补发通知消息',
  });
  await click('完成，返回运行概览');
  await open();
  expect(step()).toHaveTextContent('最终结果');
  expect(posts('execute')).toHaveLength(3);
  expect(sessionStorage.length).toBe(0); expect(localStorage.length).toBe(0);
});

it('labels the reason optional but still requires each security acknowledgement before sending without it', async () => {
  await ready();
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-0' }));
  await click('下一步：确认补偿');
  expect(screen.getByText('补偿原因（可选）')).toBeInTheDocument();
  const reason = screen.getByRole('textbox', { name: '补偿原因' });
  expect(reason).toHaveValue('');
  expect(reason.getAttribute('placeholder')).not.toMatch(/10|审计/);
  const send = screen.getByRole('button', { name: '确认执行补偿' });
  const notification = screen.getByRole('checkbox', { name: /只补发通知/ });
  const receipt = screen.getByRole('checkbox', { name: /我理解结果未知/ });
  expect(send).toBeDisabled();
  fireEvent.click(notification);
  expect(send).toBeDisabled();
  await click('确认执行补偿');
  fireEvent.click(notification);
  fireEvent.click(receipt);
  expect(send).toBeDisabled();
  await click('确认执行补偿');
  expect(posts('execute')).toHaveLength(0);
  fireEvent.click(notification);
  expect(send).toBeEnabled();
  await click('确认执行补偿');
  expect(posts('execute')).toHaveLength(1);
  expect(JSON.parse(posts('execute')[0][1]?.body as string)).toEqual({
    configId: 'cfg', itemId: 'fingerprint-0', flowId: 'run-0',
  });
});

it('accepts whitespace and short reasons, blocks over 500 UTF-16 units, and submits the trimmed maximum', async () => {
  await ready(); await confirm();
  const reason = screen.getByRole('textbox', { name: '补偿原因' });
  const send = screen.getByRole('button', { name: '确认执行补偿' });
  fireEvent.change(reason, { target: { value: ' \t\n ' } });
  expect(send).toBeEnabled();
  fireEvent.change(reason, { target: { value: ' 短 ' } });
  expect(send).toBeEnabled();
  const maximum = '😀'.repeat(250);
  fireEvent.change(reason, { target: { value: `${maximum}a` } });
  expect(send).toBeDisabled();
  await click('确认执行补偿');
  expect(posts('execute')).toHaveLength(0);
  fireEvent.change(reason, { target: { value: ` ${maximum}\n` } });
  expect(send).toBeEnabled();
  expect(screen.getByText(/500 \/ 500/)).toBeInTheDocument();
  await click('确认执行补偿');
  expect(posts('execute')).toHaveLength(3);
  expect(JSON.parse(posts('execute')[0][1]?.body as string).reason).toBe(maximum);
});

it('stops only subsequent items locally and waits for the in-flight POST without issuing a stop request', async () => {
  const pending = deferred<Response>(); execute = () => pending.promise;
  await ready(); await confirm(); await click('确认执行补偿');
  const signal = posts('execute')[0][1]?.signal;
  await click('停止未发送项');
  expect(signal?.aborted).toBe(false);
  expect(step()).toHaveTextContent('补偿进度');
  expect(screen.getByRole('row', { name: /run-1/ })).toHaveTextContent('已跳过');
  expect(screen.getByRole('row', { name: /run-2/ })).toHaveTextContent('已跳过');
  expect(screen.getByRole('button', { name: '停止未发送项' })).toBeDisabled();
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeDisabled();
  await act(async () => pending.resolve(response(result(0, 'unknown'))));
  expect(step()).toHaveTextContent('最终结果');
  expect(screen.getByRole('heading', { name: '本页补偿已停止' })).toBeInTheDocument();
  expect(posts('execute')).toHaveLength(1);
  expect(http.mock.calls.every(([url]) => ['/capabilities', '/preview', '/execute'].some((suffix) => url === base + suffix))).toBe(true);
});

it.each(['network', 'protocol'] as const)('marks an ambiguous %s POST unknown, stops next sends and never offers replay', async (failure) => {
  execute = () => failure === 'network' ? Promise.reject(new Error('private-token')) : response({ ...result(0), itemId: 'wrong-scope-fingerprint' });
  await ready(); await confirm(); await click('确认执行补偿');
  expect(step()).toHaveTextContent('最终结果');
  expect(screen.getByRole('row', { name: /run-0/ })).toHaveTextContent('结果未知');
  expect(screen.getByRole('row', { name: /run-1/ })).toHaveTextContent('已跳过');
  expect(screen.getByRole('alert')).toHaveTextContent('不会重试');
  expect(document.body.textContent).not.toContain('private-token');
  expect(screen.queryByRole('button', { name: /重试|重发|刷新批次/ })).not.toBeInTheDocument();
  vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
  expect(posts('execute')).toHaveLength(1);
  await click('完成，返回运行概览'); await open();
  expect(posts('execute')).toHaveLength(1);
});

it('shows final results with auditPending instead of polling indefinitely or claiming all delivered', async () => {
  execute = (body) => response({ itemId: body.itemId, flowId: body.flowId, state: 'received', httpStatus: 200, auditPending: true });
  await ready(); await confirm(); await click('确认执行补偿');
  expect(step()).toHaveTextContent('最终结果');
  expect(screen.queryByRole('heading', { name: '全部通知已获 HTTP 接收' })).not.toBeInTheDocument();
  expect(screen.getAllByText('审计待落库')).toHaveLength(1);
  expect(screen.getByText(/不自动修复或重发/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeDisabled();
  vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
  expect(posts('execute')).toHaveLength(1);
});

it('pages in the same dialog using the SAME range + cursor, clearing selection and preserving input for another preview', async () => {
  page = { ...basePreview, nextCursor: 'server-cursor-page-2' };
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await screen.findByRole('button', { name: '终态回调补偿' });
  const dialog = await open();
  const from = '2026-11-27T10:30', to = '2026-11-28T12:45';
  fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: from } });
  fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: to } });
  await click('生成预览');
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-eligible' }));
  expect(screen.getByText('已选择 1 项')).toBeInTheDocument();
  const original = JSON.parse(posts('preview')[0][1]?.body as string);
  page = { ...basePreview, items: [{ ...basePreview.items[0], itemId: 'next-fingerprint', flowId: 'next-run' }],
    summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 } };
  await click('下一批');
  expect(screen.getByRole('dialog')).toBe(dialog);
  expect(JSON.parse(posts('preview')[1][1]?.body as string)).toEqual({ ...original, cursor: 'server-cursor-page-2' });
  expect(screen.queryByText('run-eligible')).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: '选择 next-run' })).not.toBeChecked();
  expect(screen.getByText('已选择 0 项')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '下一批' })).not.toBeInTheDocument();
  expect(posts('execute')).toHaveLength(0);
  await confirm(); await click('确认执行补偿');
  expect(JSON.parse(posts('execute')[0][1]?.body as string).itemId).toBe('next-fingerprint');
  await click('同一范围重新预览');
  expect(screen.getByLabelText('开始时间')).toHaveValue(from);
  expect(screen.getByLabelText('结束时间')).toHaveValue(to);
  expect(posts('preview')).toHaveLength(2); // Explicit generation still required.
  page = { ...basePreview, items: [], summary: { eligible: 0, delivered: 0, review: 0, ineligible: 0 } };
  await click('生成预览');
  expect(JSON.parse(posts('preview')[2][1]?.body as string)).toEqual(original); // Cursor resets after execution.
  expect(screen.getByText('所选范围没有预览项')).toBeInTheDocument();
  expect(posts('execute')).toHaveLength(1);
});

it('remount/refresh never restores a job or replays an ambiguous POST, even with a stale storage pointer', async () => {
  execute = () => Promise.reject(new Error('ambiguous'));
  const view = render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await screen.findByRole('button', { name: '终态回调补偿' }); await open(); await click('生成预览');
  await confirm(); await click('确认执行补偿');
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  view.unmount();
  sessionStorage.setItem('callback-compensation:batch:legacy', 'obsolete-server-batch');
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await screen.findByRole('button', { name: '终态回调补偿' }); await open();
  expect(step()).toHaveTextContent('选择范围');
  expect(posts('execute')).toHaveLength(1);
  expect(posts('preview')).toHaveLength(1);
  expect(screen.getByText(/刷新或离开页面后须重新预览/)).toBeInTheDocument();
});

it.each(['page', 'range'])('resends explicit ID callbacks in %s mode with true and no stale time bounds or policy overrides', async (mode) => {
  page = { ...preview, items: preview.items.slice(0, 2).map(item => ({ ...item, reasons: ['EXPLICIT_RUN_RESEND'] })),
    summary: { eligible: 2, delivered: 0, review: 0, ineligible: 0 } };
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  await screen.findByRole('button', { name: '终态回调补偿' }); await open();
  await click('按运行 ID');
  expect(screen.getByText(/适用于 HTTP 已接收但下游未落库/)).toHaveTextContent('可能产生重复通知');
  fireEvent.change(screen.getByRole('textbox', { name: '运行 IDs（可选）' }), { target: { value: 'run-0,run-1,run-0' } });
  await click('生成预览');
  const input = { configId: 'cfg', flowIds: ['run-0', 'run-1'] };
  expect(JSON.parse(posts('preview')[0][1]?.body as string)).toEqual(input);
  expect(screen.getAllByText('按运行 ID 显式重发终态回调（不受已有终态回调记录限制）')).toHaveLength(2);
  const previewFooter = screen.getByText(/当前范围的预览已到末批/);
  expect(previewFooter).toHaveTextContent('不受已有终态回调记录限制');
  expect(previewFooter).toHaveTextContent('重新预览并确认后仍可再次发送，可能产生重复通知');
  expect(previewFooter).toHaveTextContent('每次重发结果按次追加到现有 http_callback_logs，不覆盖历史记录');
  expect(previewFooter).not.toHaveTextContent('以现有回调日志重新判断');
  if (mode === 'range') fireEvent.click(screen.getByRole('radio', { name: '整个所选范围（自动分批）' }));
  else fireEvent.click(screen.getByRole('checkbox', { name: '选择 run-0' }));
  await click('下一步：确认补偿');
  expect(screen.getByText(/适用于 HTTP 已接收但下游未落库/)).toHaveTextContent('不受已有终态回调记录限制');
  expect(screen.queryByText(/仅补偿已处于终态且没有/)).not.toBeInTheDocument();
  expect(screen.getByText(/每次发送结果按次追加/)).toHaveTextContent('不覆盖历史记录');
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  expect(posts('execute')).toHaveLength(0);
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  expect(screen.getByRole('button', { name: '确认执行补偿' })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  await click('确认执行补偿');
  expect(posts('execute')).toHaveLength(mode === 'range' ? 2 : 1);
  for (const [index, [, init]] of posts('execute').entries()) expect(JSON.parse(init?.body as string)).toEqual({
    configId: 'cfg', itemId: `fingerprint-${index}`, flowId: `run-${index}`, resend: true,
  });
  expect(posts('preview')).toHaveLength(mode === 'range' ? 2 : 1);
  for (const [, init] of posts('preview')) expect(JSON.parse(init?.body as string)).toEqual(input);
  const finalResult = screen.getByRole('region', { name: '补偿最终结果' });
  expect(finalResult).toHaveTextContent('按运行 ID 显式重发不受已有终态回调记录限制');
  expect(finalResult).toHaveTextContent('重新预览并确认后仍可再次发送，可能产生重复通知');
  expect(finalResult).toHaveTextContent('每次重发结果按次追加到现有 http_callback_logs，不覆盖历史记录');
  expect(finalResult).not.toHaveTextContent('匹配回调日志判断资格');
  expect(finalResult).not.toHaveTextContent('记录均阻止');
});
it.each(['CALLBACK_LOG_EXISTS', 'ITEM_SNAPSHOT_DRIFT'])(
  'treats a structured 409 %s as pre-HTTP skipped with no audit pending, not possible delivery', async (code) => {
    execute = () => response({ code, message: 'private-token' }, 409);
    await ready(); await confirm(); await click('确认执行补偿');
    expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
    expect(screen.getByRole('row', { name: /run-0/ })).toHaveTextContent('已跳过');
    expect(screen.getByRole('row', { name: /run-0/ })).not.toHaveTextContent('审计待落库');
    expect(screen.queryByText('结果未知（不可重发）')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).not.toHaveTextContent('可能已发送');
    expect(document.body.textContent).not.toContain('private-token');
    expect(posts('execute')).toHaveLength(1);
  },
);
it('treats structured audit failure as unknown audit pending and blocks a new send without polling repair', async () => {
  execute = () => response({ code: 'COMPENSATION_AUDIT_FAILED', message: 'private-sql' }, 503);
  await ready(); await confirm(); await click('确认执行补偿');
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
  expect(screen.getByRole('row', { name: /run-0/ })).toHaveTextContent('结果未知');
  expect(screen.getByRole('row', { name: /run-0/ })).toHaveTextContent('审计待落库');
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeDisabled();
  expect(screen.getByRole('alert')).toHaveTextContent('补偿审计未确认落库');
  expect(posts('execute')).toHaveLength(1);
});

it('runs the explicitly authorized whole range through native preview/execute paths after one confirmation, including an empty eligible page', async () => {
  const first = { ...basePreview, items: [{ ...preview.items[0], itemId: 'range-first', flowId: 'range-run-first' }],
    summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 }, nextCursor: 'range-middle' };
  const middle = { ...basePreview, items: [basePreview.items[1]],
    summary: { eligible: 0, delivered: 1, review: 0, ineligible: 0 }, nextCursor: 'range-last' };
  const last = { ...basePreview, items: [{ ...preview.items[1], itemId: 'range-last', flowId: 'range-run-last' }],
    summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 } };
  const scanning = deferred<Response>(), sending = deferred<Response>();
  let rangeStarted = false;
  http.mockImplementation(async (url, init) => {
    if (url === `${base}/capabilities`) return response(capabilities);
    const body = JSON.parse(init?.body as string);
    if (url === `${base}/preview`) {
      if (body.cursor === 'range-middle') return rangeStarted ? scanning.promise : response(middle);
      if (body.cursor === 'range-last') return response(last);
      return response(first);
    }
    if (url === `${base}/execute`) {
      if (body.itemId === 'range-last') return sending.promise;
      return response({ itemId: body.itemId, flowId: body.flowId, state: 'received', auditPending: false, httpStatus: 204 });
    }
    throw new Error(`Unexpected compensation endpoint: ${url}`);
  });
  await ready();
  expect(screen.getByRole('radio', { name: '仅当前页（手选记录）' })).toBeChecked();
  expect(screen.getByRole('radio', { name: '整个所选范围（自动分批）' })).not.toBeChecked();
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeDisabled();
  fireEvent.click(screen.getByRole('radio', { name: '整个所选范围（自动分批）' }));
  expect(screen.getByRole('checkbox', { name: '选择 range-run-first' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: '选择 range-run-first' })).toBeDisabled();
  expect(screen.getByRole('checkbox', { name: '全选可补偿记录' })).toBeChecked();
  expect(posts('execute')).toHaveLength(0);
  fireEvent.click(screen.getByRole('radio', { name: '仅当前页（手选记录）' }));
  expect(screen.getByRole('checkbox', { name: '选择 range-run-first' })).toBeEnabled();
  // Starting on page two must not narrow the subsequent whole-range authorization.
  await click('下一批');
  fireEvent.click(screen.getByRole('radio', { name: '整个所选范围（自动分批）' }));
  expect(screen.getByRole('checkbox', { name: '全选可补偿记录' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '下一批' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeEnabled();
  expect(posts('execute')).toHaveLength(0);
  await click('下一步：确认补偿');
  expect(screen.getByRole('region', { name: '二次确认摘要' })).toHaveTextContent('整个所选范围（自动分批）');
  expect(screen.getByText(/本次确认授权整个所选范围/)).toHaveTextContent('后续各批无需再次手动确认');
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  rangeStarted = true;
  await click('确认执行补偿'); // The only execution confirmation for all three pages.
  expect(step()).toHaveTextContent('补偿进度');
  expect(posts('execute')).toHaveLength(1);
  expect(screen.getByRole('region', { name: '执行范围与批次' })).toHaveTextContent('范围总数未知');
  expect(screen.queryByRole('region', { name: '补偿最终结果' })).not.toBeInTheDocument();
  expect(screen.queryByRole('heading', { name: /全部通知已获 HTTP 接收/ })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '确认执行补偿' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '停止后续发送' })).toBeEnabled();
  await act(async () => scanning.resolve(response(middle)));
  expect(posts('execute')).toHaveLength(2);
  expect(screen.getByRole('region', { name: '执行范围与批次' })).toHaveTextContent('当前第 3 批');
  expect(screen.getByRole('region', { name: '执行范围与批次' })).toHaveTextContent('当前批已处理 0 / 1 项');
  // End of scanning is not end of sending.
  expect(screen.queryByRole('region', { name: '补偿最终结果' })).not.toBeInTheDocument();
  await act(async () => sending.resolve(response({ itemId: 'range-last', flowId: 'range-run-last',
    state: 'received', auditPending: false, httpStatus: 204 })));
  expect(step()).toHaveTextContent('最终结果');
  expect(screen.getByRole('heading', { name: '范围补偿已完成，全部通知已获 HTTP 接收' })).toBeInTheDocument();
  expect(screen.getByRole('region', { name: '补偿最终结果' })).toHaveTextContent('记录均阻止时间范围补偿');
  expect(screen.getByRole('region', { name: '补偿最终结果' })).not.toHaveTextContent('重新预览并确认后仍可再次发送');
  expect(screen.getByRole('region', { name: '执行范围与批次' })).toHaveTextContent('累计处理 2 项 / 已发现 2 项');
  expect(screen.getByRole('button', { name: '同一范围重新预览' })).toBeEnabled();
  const inputs = posts('preview').map(([, init]) => JSON.parse(init?.body as string));
  expect(inputs).toHaveLength(5);
  expect(inputs[1]).toEqual({ ...inputs[0], cursor: 'range-middle' });
  expect(inputs[2]).toEqual(inputs[0]); // Restart at the original range, not the page-two cursor.
  expect(inputs[3]).toEqual(inputs[1]);
  expect(inputs[4]).toEqual({ ...inputs[0], cursor: 'range-last' });
  expect(posts('execute').map(([, init]) => JSON.parse(init?.body as string).itemId)).toEqual(['range-first', 'range-last']);
  for (const [, init] of posts('execute')) expect(JSON.parse(init?.body as string)).not.toHaveProperty('resend');
  expect(http.mock.calls.every(([url]) => ['/capabilities', '/preview', '/execute'].some((suffix) => url === base + suffix))).toBe(true);
  expect(screen.queryByRole('button', { name: /DEMO|演示|模拟/i })).not.toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/DEMO|演示|模拟场景/i);
});


it('authorizes the whole range from an empty final preview page and rescans the root to send earlier eligible runs', async () => {
  const first = { ...basePreview, items: [basePreview.items[0]],
    summary: { eligible: 1, delivered: 0, review: 0, ineligible: 0 }, nextCursor: 'empty-final-page' };
  const last = { ...basePreview, items: [], summary: { eligible: 0, delivered: 0, review: 0, ineligible: 0 } };
  http.mockImplementation(async (url, init) => {
    if (url === `${base}/capabilities`) return response(capabilities);
    const body = JSON.parse(init?.body as string);
    if (url === `${base}/preview`) return response(body.cursor === 'empty-final-page' ? last : first);
    if (url === `${base}/execute`) return execute(body);
    throw new Error(`Unexpected compensation endpoint: ${url}`);
  });
  await ready();
  await click('下一批');
  expect(screen.getByText('所选范围没有预览项')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '下一批' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeDisabled();
  fireEvent.click(screen.getByRole('radio', { name: '整个所选范围（自动分批）' }));
  expect(screen.getByRole('button', { name: '下一步：确认补偿' })).toBeEnabled();
  expect(posts('execute')).toHaveLength(0);
  await click('下一步：确认补偿');
  expect(screen.getByRole('region', { name: '二次确认摘要' })).toHaveTextContent('整个所选范围（自动分批）');
  fireEvent.click(screen.getByRole('checkbox', { name: /只补发通知/ }));
  fireEvent.click(screen.getByRole('checkbox', { name: /我理解结果未知/ }));
  expect(screen.getByRole('button', { name: '确认执行补偿' })).toBeEnabled();
  await click('确认执行补偿');
  expect(screen.getByRole('heading', { name: '范围补偿已完成，全部通知已获 HTTP 接收' })).toBeInTheDocument();
  const inputs = posts('preview').map(([, init]) => JSON.parse(init?.body as string));
  expect(inputs).toHaveLength(4);
  expect(inputs[1]).toEqual({ ...inputs[0], cursor: 'empty-final-page' });
  expect(inputs[2]).toEqual(inputs[0]);
  expect(inputs[3]).toEqual(inputs[1]);
  expect(posts('execute')).toHaveLength(1);
  expect(JSON.parse(posts('execute')[0][1]?.body as string)).toEqual({
    configId: 'cfg', itemId: 'eligible', flowId: 'run-eligible',
  });
  expect(http.mock.calls.every(([url]) => ['/capabilities', '/preview', '/execute'].some((suffix) => url === base + suffix))).toBe(true);
});
