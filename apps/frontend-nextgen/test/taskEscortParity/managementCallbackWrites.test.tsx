/** @jest-environment jsdom */
import type { ManagementCallback } from '@/domain/taskEscortParity/managementTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { ManagementCallbacks } from '@/pages/TaskEscort/parity/management/ManagementNotifications';
import { managementService } from '@/services/taskEscortParity/managementService';
import { ManagementWriteError, managementWrites } from '@/services/taskEscortParity/managementWrites';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/managementService', () => ({ managementService: { callbacks: jest.fn() } }));
jest.mock('@/services/backendApi/harnessFlow/managementWriteController', () => ({ managementWriteRequest: jest.fn() }));
jest.mock('@/services/taskEscortParity/managementWrites', () => ({
  ...jest.requireActual('@/services/taskEscortParity/managementWrites'),
  managementWrites: { createCallback: jest.fn(), updateCallback: jest.fn(), deleteCallback: jest.fn() },
}));
const reads = jest.mocked(managementService);
const writes = jest.mocked(managementWrites);
const context: TaskEscortParityContext = {
  scopeKey: 'space:actor',
  ready: true,
  userId: 'actor',
  workflowId: 'wf',
  workflow: null,
  query: {},
  navigate: jest.fn(),
  refreshWorkflows: jest.fn(),
};
const config: ManagementCallback = {
  configId: 'cb-1',
  workflowId: 'wf',
  name: 'Existing callback',
  url: 'https://example.test/hook?signature=%5B%E5%B7%B2%E9%9A%90%E8%97%8F%5D',
  hasSecret: true,
  enabled: true,
  notifyOn: ['workflow_failed'],
  timeoutMs: 5000,
  maxRetries: 2,
  retryDelayMs: 1000,
  includeNodeOutput: false,
  createdAtMs: 100,
  modifiedAtMs: 100,
};
const signal = expect.any(AbortSignal);
const change = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const save = () => click('保存回调');
async function edit() {
  fireEvent.click(await screen.findByRole('button', { name: '编辑回调' }));
}
async function create() {
  await screen.findByText('暂无 HTTP 回调配置');
  click('添加回调');
}
function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((yes) => {
    resolve = yes;
  });
  return { promise, resolve };
}
beforeEach(() => {
  jest.resetAllMocks();
  reads.callbacks.mockResolvedValue([config]);
  writes.createCallback.mockResolvedValue(undefined);
  writes.updateCallback.mockResolvedValue(undefined);
  writes.deleteCallback.mockResolvedValue(undefined);
});
afterEach(() => jest.restoreAllMocks());

it('creates a callback with all settings and refreshes the authoritative list without test delivery', async () => {
  reads.callbacks.mockResolvedValueOnce([]).mockResolvedValueOnce([{ ...config, name: 'New callback' }]);
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  await create();
  expect(screen.getByLabelText('回调签名密钥')).toHaveAttribute('type', 'password');
  expect(screen.getByLabelText('回调签名密钥')).toHaveValue('');
  change('名称', ' New callback ');
  change('回调地址（URL）', 'https://example.test/new');
  change('回调签名密钥', 'new-test-value');
  fireEvent.click(screen.getByRole('checkbox', { name: '启用' }));
  fireEvent.click(screen.getByRole('checkbox', { name: '工作流取消' }));
  fireEvent.click(screen.getByRole('checkbox', { name: '工作流启动' }));
  change('超时 (ms)', '4100');
  change('最大重试次数', '0');
  change('重试间隔 (ms)', '700');
  fireEvent.click(screen.getByRole('checkbox', { name: '包含节点输出' }));
  expect(screen.queryByRole('button', { name: /测试|发送/ })).not.toBeInTheDocument();
  save();
  expect(writes.createCallback).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      name: 'New callback',
      url: 'https://example.test/new',
      secret: 'new-test-value',
      enabled: false,
      notifyOn: ['workflow_succeeded', 'workflow_failed', 'workflow_cancelled'],
      timeoutMs: 4100,
      maxRetries: 0,
      retryDelayMs: 700,
      includeNodeOutput: true,
    },
    signal,
  );
  expect(await screen.findByText('回调已创建')).toBeVisible();
  expect(await screen.findByText('New callback')).toBeVisible();
  expect(reads.callbacks).toHaveBeenCalledTimes(2);
});

it('preserves the read URL and secret when editing non-secret settings, and sends only changed fields', async () => {
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  expect(await screen.findByText('https://example.test')).toBeVisible();
  expect(document.body).not.toHaveTextContent('/hook?token');
  await edit();
  expect(screen.getByLabelText('回调地址（URL）')).toHaveValue('');
  expect(screen.getByLabelText('回调签名密钥')).toHaveValue('');
  expect(document.body).not.toHaveTextContent(config.url);
  change('名称', 'Edited callback');
  fireEvent.click(screen.getByRole('checkbox', { name: '启用' }));
  change('最大重试次数', '0');
  save();
  expect(writes.updateCallback).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      configId: 'cb-1',
      changes: { name: 'Edited callback', enabled: false, maxRetries: 0 },
    },
    signal,
  );
  expect(await screen.findByText('回调已保存')).toBeVisible();
});

it('rejects read and masked values, and only sends a new explicitly entered URL and signing secret', async () => {
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  change('回调地址（URL）', '/not-absolute');
  save();
  expect(screen.getByRole('alert')).toHaveTextContent('HTTP(S)');
  expect(writes.updateCallback).not.toHaveBeenCalled();
  change('回调地址（URL）', config.url);
  save();
  expect(screen.getByRole('alert')).toHaveTextContent('不能使用读取地址或掩码');
  change('回调地址（URL）', 'https://example.test/other?signature=%5B%E5%B7%B2%E9%9A%90%E8%97%8F%5D');
  save();
  expect(writes.updateCallback).not.toHaveBeenCalled();
  change('回调地址（URL）', 'http://example.test/new');
  change('回调签名密钥', '****1234');
  save();
  expect(screen.getByRole('alert')).toHaveTextContent('不能使用掩码');
  expect(writes.updateCallback).not.toHaveBeenCalled();
  change('回调签名密钥', 'test');
  save();
  expect(writes.updateCallback).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      configId: 'cb-1',
      changes: { url: 'http://example.test/new', secret: 'test' },
    },
    signal,
  );
  await screen.findByText('回调已保存');
});

it.each(['', 'ftp://example.test/file', '/relative', 'https:example.test', 'https://', 'https://x:y@example.test/'])(
  'rejects invalid callback URL %j while creating',
  async (url) => {
    reads.callbacks.mockResolvedValue([]);
    render(<ManagementCallbacks allowCreateEdit context={context} />);
    await create();
    change('名称', 'New callback');
    change('回调地址（URL）', url);
    save();
    expect(screen.getByRole('alert')).toHaveTextContent('HTTP(S)');
    expect(writes.createCallback).not.toHaveBeenCalled();
  },
);

it('requires nonempty event selection and valid numeric settings; preserves zero retry and omits optional secret', async () => {
  reads.callbacks.mockResolvedValue([]);
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  await create();
  change('名称', 'New callback');
  change('回调地址（URL）', 'https://example.test/new');
  for (const event of ['工作流启动', '工作流成功', '工作流失败'])
    fireEvent.click(screen.getByRole('checkbox', { name: event }));
  save();
  expect(writes.createCallback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('checkbox', { name: '节点失败' }));
  change('最大重试次数', '11');
  save();
  expect(writes.createCallback).not.toHaveBeenCalled();
  change('最大重试次数', '0');
  change('超时 (ms)', '');
  save();
  expect(writes.createCallback).not.toHaveBeenCalled();
  change('超时 (ms)', '5000');
  change('重试间隔 (ms)', '99');
  save();
  expect(writes.createCallback).not.toHaveBeenCalled();
  change('重试间隔 (ms)', '100');
  save();
  expect(writes.createCallback).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      name: 'New callback',
      url: 'https://example.test/new',
      enabled: true,
      notifyOn: ['node_failed'],
      timeoutMs: 5000,
      maxRetries: 0,
      retryDelayMs: 100,
      includeNodeOutput: false,
    },
    signal,
  );
  await screen.findByText('回调已创建');
});

it('in default mode confirms deletes of the exact selected callback in this workflow and refreshes', async () => {
  const other = { ...config, configId: 'cb-2', name: 'Other callback' };
  reads.callbacks.mockResolvedValueOnce([config, other]).mockResolvedValueOnce([config]);
  const confirm = jest.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<ManagementCallbacks context={context} />);
  const card = (await screen.findByText('Other callback')).closest('li')!;
  expect(screen.getByText(/暂不支持新增或编辑 HTTP 回调/)).toBeVisible();
  expect(screen.queryByRole('button', { name: /添加回调|编辑回调|保存回调/ })).not.toBeInTheDocument();
  expect(screen.queryByRole('form')).not.toBeInTheDocument();
  expect(within(card).getByText('https://example.test')).toBeVisible();
  expect(card).not.toHaveTextContent('/hook?token');
  const remove = within(card).getByRole('button', { name: '删除回调' });
  fireEvent.click(remove);
  expect(writes.deleteCallback).not.toHaveBeenCalled();
  fireEvent.click(remove);
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Other callback'));
  expect(writes.deleteCallback).toHaveBeenCalledWith('wf', 'actor', { configId: 'cb-2' }, signal);
  expect(writes.createCallback).not.toHaveBeenCalled();
  expect(writes.updateCallback).not.toHaveBeenCalled();
  await screen.findByText('回调已删除');
  await waitFor(() => expect(screen.queryByText('Other callback')).not.toBeInTheDocument());
});

it('aborts a pending write and resets draft on scope change, without double submission or stale success', async () => {
  const request = deferred();
  writes.updateCallback.mockReturnValue(request.promise);
  reads.callbacks
    .mockResolvedValueOnce([config])
    .mockResolvedValueOnce([{ ...config, workflowId: 'next', name: 'Other workflow callback' }]);
  const { rerender } = render(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  change('回调签名密钥', 'private-draft');
  save();
  save();
  expect(writes.updateCallback).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('button', { name: '保存回调' })).toBeDisabled();
  const sentSignal = writes.updateCallback.mock.calls[0][3];
  rerender(
    <ManagementCallbacks allowCreateEdit context={{ ...context, workflowId: 'next', scopeKey: 'next-space' }} />,
  );
  expect(sentSignal.aborted).toBe(true);
  expect(await screen.findByText('Other workflow callback')).toBeVisible();
  await act(async () => request.resolve());
  expect(screen.queryByText('回调已保存')).not.toBeInTheDocument();
  expect(reads.callbacks).toHaveBeenCalledTimes(2);
  await edit();
  expect(screen.getByLabelText('回调签名密钥')).toHaveValue('');
});

it('reports failure and preserves edits, refreshing and discarding stale changes on conflict', async () => {
  writes.updateCallback
    .mockRejectedValueOnce(new ManagementWriteError('保存失败', 400))
    .mockRejectedValueOnce(new ManagementWriteError('配置已变化', 409));
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  change('名称', 'Changed name');
  save();
  expect(await screen.findByText('保存失败')).toBeVisible();
  expect(screen.getByLabelText('名称')).toHaveValue('Changed name');
  save();
  expect(await screen.findByText('配置已变化')).toBeVisible();
  expect(await screen.findByText('Existing callback')).toBeVisible();
  expect(reads.callbacks).toHaveBeenCalledTimes(2);
});

it.each([{ userId: undefined }, { scopeKey: '' }, { workflowId: '' }, { ready: false }, { workflowId: '..' }])(
  'prevents writes with unresolved context %j',
  async (overrides) => {
    render(<ManagementCallbacks allowCreateEdit context={{ ...context, ...overrides }} />);
    expect(await screen.findByText('请选择工作流并确认登录身份')).toBeVisible();
    expect(screen.getByRole('button', { name: '添加回调' })).toBeDisabled();
    expect(reads.callbacks).not.toHaveBeenCalled();
    expect(writes.createCallback).not.toHaveBeenCalled();
  },
);

it('blocks creation after failed reads and refuses a callback from a different workflow', async () => {
  reads.callbacks
    .mockRejectedValueOnce(new Error('read failed'))
    .mockResolvedValueOnce([{ ...config, workflowId: 'foreign' }]);
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  expect(await screen.findByText('read failed')).toBeVisible();
  expect(screen.getByRole('button', { name: '添加回调' })).toBeDisabled();
  click('重试读取');
  expect(await screen.findByText('回调配置与当前工作流不匹配')).toBeVisible();
  expect(screen.getByRole('button', { name: '添加回调' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: '编辑回调' })).not.toBeInTheDocument();
  expect(writes.updateCallback).not.toHaveBeenCalled();
});

it('does not send the projected read URL or submit a no-op edit', async () => {
  const projected = 'https://example.test';
  reads.callbacks.mockResolvedValue([{ ...config, url: projected }]);
  render(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  change('回调地址（URL）', `${projected}/`);
  save();
  expect(screen.getByRole('alert')).toHaveTextContent('不能使用读取地址或掩码');
  change('回调地址（URL）', '');
  save();
  expect(screen.getByRole('button', { name: '编辑回调' })).toBeVisible();
  expect(writes.updateCallback).not.toHaveBeenCalled();
});

it('explains the restriction and offers no write controls when the default list is empty', async () => {
  reads.callbacks.mockResolvedValue([]);
  render(<ManagementCallbacks context={context} />);
  expect(await screen.findByText('暂无 HTTP 回调配置')).toBeVisible();
  expect(screen.getByText(/出站目标和发送内容的安全限制/)).toBeVisible();
  expect(screen.queryByRole('button', { name: /添加回调|编辑回调|删除回调|保存回调/ })).not.toBeInTheDocument();
  expect(writes.createCallback).not.toHaveBeenCalled();
  expect(writes.updateCallback).not.toHaveBeenCalled();
});

it('discards the private editor draft when the explicit opt-in is withdrawn', async () => {
  const { rerender } = render(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  change('回调签名密钥', 'private-draft');
  rerender(<ManagementCallbacks context={context} />);
  expect(await screen.findByText('Existing callback')).toBeVisible();
  expect(screen.queryByRole('form')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '删除回调' })).toBeEnabled();
  expect(writes.updateCallback).not.toHaveBeenCalled();
  rerender(<ManagementCallbacks allowCreateEdit context={context} />);
  await edit();
  expect(screen.getByLabelText('回调签名密钥')).toHaveValue('');
});
