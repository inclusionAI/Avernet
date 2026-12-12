import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { CallbackCompensation } from '../CallbackCompensation';
import { callbackCompensationCapabilities as capabilities, callbackCompensationPreview as basePreview } from './fixtures';
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => ({ actorId: 'security-admin', scopeKey: 'security', generation: 1 }),
}));
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({ getClientUser: () => ({ userId: 'display-user' }) }));
const base = `/api/workflows/${encodeURIComponent(capabilities.workflowId)}/callback-compensations`;
const preview = { ...basePreview, items: [basePreview.items[0], { ...basePreview.items[0], itemId: 'second', flowId: 'run-second' }] };
const diagnostics = {
  ORIGIN_NOT_ALLOWED: '当前页面来源未加入服务端允许列表，请联系管理员核对补偿服务来源配置后重试。',
  CSRF_REJECTED: 'CSRF 请求验证未通过，请联系管理员核对补偿请求安全配置后重试。',
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
let rejection: { stage: 'capabilities' | 'preview' | 'execute'; status: number; code?: unknown } | null;
const http = vi.fn<typeof fetch>();
const posts = (stage: string) => http.mock.calls.filter(([url, init]) => url === `${base}/${stage}` && init?.method === 'POST');
async function click(name: string) { await act(async () => { fireEvent.click(screen.getByRole('button', { name })); }); }
async function open() {
  render(<CallbackCompensation workflowId={capabilities.workflowId} />);
  fireEvent.click(await screen.findByRole('button', { name: '终态回调补偿' }));
  return screen.getByRole('dialog');
}
async function confirm() {
  await click('生成预览');
  fireEvent.click(screen.getByRole('checkbox', { name: '全选可补偿记录' }));
  await click('下一步：确认补偿');
  fireEvent.change(screen.getByRole('textbox', { name: '补偿原因' }), { target: { value: '核实终态记录后只补发通知消息' } });
  for (const checkbox of screen.getAllByRole('checkbox')) fireEvent.click(checkbox);
}
beforeEach(() => {
  rejection = null; http.mockReset();
  http.mockImplementation(async (url, init) => {
    if (rejection && url === `${base}/${rejection.stage}`) return json({ code: rejection.code, message: 'private-token' }, rejection.status);
    if (url === `${base}/capabilities`) return json(capabilities);
    if (url === `${base}/preview`) return json(preview);
    if (url === `${base}/execute`) { const input = JSON.parse(init?.body as string); return json({ itemId: input.itemId, flowId: input.flowId, state: 'received', auditPending: false, httpStatus: 204 }); }
    throw new Error('Unexpected/obsolete endpoint');
  });
  vi.stubGlobal('fetch', http);
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

for (const mode of ['time', 'ids'] as const) it.each(Object.keys(diagnostics) as (keyof typeof diagnostics)[])(
  `retains SAME dialog and ${mode} scope after preview %s 403; only explicit read retry is allowed`, async (code) => {
    const dialog = await open();
    if (mode === 'ids') {
      await click('按运行 ID');
      fireEvent.change(screen.getByRole('textbox', { name: '运行 IDs（可选）' }), { target: { value: 'r1,r2' } });
    } else {
      fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-11-27T10:30' } });
      fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-11-28T12:45' } });
    }
    rejection = { stage: 'preview', status: 403, code };
    await click('生成预览');
    expect(screen.getByRole('dialog')).toBe(dialog);
    expect(screen.getByRole('alert')).toHaveTextContent(diagnostics[code]);
    expect(document.body.textContent).not.toContain('private-token');
    const original = JSON.parse(posts('preview')[0][1]?.body as string);
    if (mode === 'ids') expect(original).toEqual({ configId: 'cfg', flowIds: ['r1', 'r2'] });
    vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(posts('preview')).toHaveLength(1); expect(posts('execute')).toHaveLength(0);
    rejection = null; await click('生成预览');
    expect(JSON.parse(posts('preview')[1][1]?.body as string)).toEqual(original);
    expect(screen.getByRole('dialog')).toBe(dialog);
  },
);
it.each(Object.keys(diagnostics) as (keyof typeof diagnostics)[])(
  'retains SAME dialog after execute %s, halts later sends and exposes no mutation retry', async (code) => {
    const dialog = await open(); await confirm();
    rejection = { stage: 'execute', status: 403, code }; await click('确认执行补偿');
    expect(screen.getByRole('dialog')).toBe(dialog);
    expect(screen.getByRole('alert')).toHaveTextContent(diagnostics[code]);
    expect(screen.queryByText(/补偿权限已失效/)).not.toBeInTheDocument();
    expect(screen.getByRole('row', { name: /run-eligible/ })).toHaveTextContent('发送失败');
    expect(screen.getByRole('row', { name: /run-second/ })).toHaveTextContent('已跳过');
    expect(screen.queryByRole('button', { name: /重试|重发/ })).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('private-token');
    vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(posts('execute')).toHaveLength(1);
    await click('完成，返回运行概览'); await click('终态回调补偿');
    expect(screen.getByRole('region', { name: '补偿最终结果' })).toBeInTheDocument();
    expect(posts('execute')).toHaveLength(1);
  },
);
for (const stage of ['preview', 'execute'] as const) it.each([
  { status: 401, code: 'ORIGIN_NOT_ALLOWED' },
  { status: 401, code: 'CSRF_REJECTED' },
  { status: 403, code: 'COMPENSATION_ADMIN_REQUIRED' },
  { status: 403, code: 'UNKNOWN_CODE' },
  { status: 403 },
  { status: 403, code: ['ORIGIN_NOT_ALLOWED'] },
  { status: 403, code: 'ORIGIN_NOT_ALLOWED ' },
])(`clears sensitive views and stops future sends on ${stage} identity denial: %j`, async (failure) => {
  await open();
  if (stage === 'execute') await confirm();
  rejection = { stage, ...failure };
  await click(stage === 'preview' ? '生成预览' : '确认执行补偿');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('补偿权限已失效');
  for (const sensitive of ['run-eligible', 'run-second', '通知接收者', 'receiver.example', 'private-token'])
    expect(document.body.textContent).not.toContain(sensitive);
  vi.useFakeTimers(); await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
  expect(posts('execute')).toHaveLength(stage === 'execute' ? 1 : 0);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it.each(Object.keys(diagnostics) as (keyof typeof diagnostics)[])(
  'keeps SAME existing dialog and pauses execution on capability GET %s without revoking identity', async (code) => {
    const interval = vi.spyOn(window, 'setInterval');
    try {
      const dialog = await open();
      await click('生成预览');
      const poll = interval.mock.calls.find(([, delay]) => delay === 5000)![0] as () => void;
      rejection = { stage: 'capabilities', status: 403, code };
      await act(async () => { poll(); });
      expect(screen.getByRole('dialog')).toBe(dialog);
      expect(screen.getByText(diagnostics[code])).toBeInTheDocument();
      expect(screen.getByRole('checkbox', { name: '选择 run-eligible' })).toBeDisabled();
      expect(screen.queryByText(/补偿权限已失效/)).not.toBeInTheDocument();
      expect(document.body.textContent).not.toContain('private-token');
      rejection = null;
      await act(async () => { poll(); });
      expect(screen.getByRole('dialog')).toBe(dialog);
      expect(screen.getByRole('checkbox', { name: '选择 run-eligible' })).toBeEnabled();
      expect(posts('execute')).toHaveLength(0);
    } finally { interval.mockRestore(); }
  },
);
