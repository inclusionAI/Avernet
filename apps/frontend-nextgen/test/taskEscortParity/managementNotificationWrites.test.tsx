/** @jest-environment jsdom */
import type { ManagementNotification as Notification } from '@/domain/taskEscortParity/managementTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { ManagementNotification } from '@/pages/TaskEscort/parity/management/ManagementNotifications';
import { managementService } from '@/services/taskEscortParity/managementService';
import { ManagementWriteError, managementWrites } from '@/services/taskEscortParity/managementWrites';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Radix Select uses browser pointer/focus APIs that jsdom does not implement.
window.PointerEvent ??= MouseEvent as typeof PointerEvent;
HTMLElement.prototype.hasPointerCapture ??= () => false;
HTMLElement.prototype.setPointerCapture ??= () => undefined;
HTMLElement.prototype.releasePointerCapture ??= () => undefined;
HTMLElement.prototype.scrollIntoView ??= () => undefined;

jest.mock('@/services/taskEscortParity/managementService', () => ({ managementService: { notification: jest.fn() } }));
jest.mock('@/services/backendApi/harnessFlow/managementWriteController', () => ({ managementWriteRequest: jest.fn() }));
jest.mock('@/services/taskEscortParity/managementWrites', () => ({
  ...jest.requireActual('@/services/taskEscortParity/managementWrites'),
  managementWrites: { saveNotification: jest.fn(), deleteNotification: jest.fn() },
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
const config: Notification = {
  workflowId: 'wf',
  robotCode: 'old-robot',
  hasSecret: true,
  onFailureUsers: [{ userId: 'old-user', name: 'Old User' }],
  onFailureGroups: [{ openConversationId: 'old-group', name: null }],
  onFailureMessageTitle: 'Default title',
  onFailureMessageIncludeRunLink: true,
  notifyOn: ['node_failed', 'node_rejected'],
  eventOptions: {
    node_failed: { includeRunLink: false, maxOutputFields: 0 },
    provider_event: { title: 'provider title' },
  },
};
const signal = expect.any(AbortSignal);
const change = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const save = () => click('保存通知配置');
async function selectOption(trigger: HTMLElement, name: string) {
  const user = userEvent.setup();
  await user.click(trigger);
  await user.click(await screen.findByRole('option', { name }));
}
async function edit() {
  fireEvent.click(await screen.findByRole('button', { name: '编辑通知配置' }));
}
async function create() {
  fireEvent.click(await screen.findByRole('button', { name: '配置通知' }));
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
  reads.notification.mockResolvedValue(config);
  writes.saveNotification.mockResolvedValue(undefined);
  writes.deleteNotification.mockResolvedValue(undefined);
});
afterEach(() => jest.restoreAllMocks());

it('creates a robot, recipients and event-message options with an explicit new secret, then refreshes', async () => {
  reads.notification.mockResolvedValueOnce(null).mockResolvedValueOnce({ ...config, robotCode: 'new-robot' });
  render(<ManagementNotification context={context} />);
  await create();
  expect(screen.getByLabelText('appSecret')).toHaveAttribute('type', 'password');
  expect(screen.getByLabelText('appSecret')).toHaveValue('');
  change('robotCode', ' new-robot ');
  save();
  expect(writes.saveNotification).not.toHaveBeenCalled();
  change('appSecret', 'new-test-value');
  click('添加通知人');
  click('添加通知群');
  save();
  expect(writes.saveNotification).not.toHaveBeenCalled();
  change('userId 1', ' new-user ');
  change('姓名 1（可选）', ' Alice ');
  change('openConversationId 1', ' new-group ');
  change('群名 1（可选）', ' Team ');
  fireEvent.click(screen.getByRole('checkbox', { name: '工作流取消' }));
  fireEvent.click(screen.getByRole('checkbox', { name: '工作流失败' }));
  const failed = within(screen.getByRole('region', { name: '节点失败消息配置' }));
  fireEvent.change(failed.getByLabelText('自定义标题'), { target: { value: 'Node issue' } });
  await selectOption(failed.getByRole('combobox', { name: '包含运行链接' }), '否');
  await selectOption(failed.getByRole('combobox', { name: '包含节点输出' }), '是');
  fireEvent.change(failed.getByLabelText('最大输出字段数'), { target: { value: '0' } });
  fireEvent.change(failed.getByLabelText('字段值长度上限'), { target: { value: '80' } });
  const succeeded = within(screen.getByRole('region', { name: '工作流成功消息配置' }));
  await selectOption(succeeded.getByRole('combobox', { name: '包含最终总结输出' }), '是');
  change('默认失败通知标题', ' failure ');
  fireEvent.click(screen.getByRole('checkbox', { name: '默认失败通知包含运行链接' }));
  save();
  expect(writes.saveNotification).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      robotCode: 'new-robot',
      appSecret: 'new-test-value',
      onFailureUsers: [{ userId: 'new-user', name: 'Alice' }],
      onFailureGroups: [{ openConversationId: 'new-group', name: 'Team' }],
      onFailureMessageTitle: 'failure',
      onFailureMessageIncludeRunLink: false,
      notifyOn: ['node_failed', 'workflow_succeeded', 'workflow_cancelled'],
      eventOptions: {
        node_failed: {
          title: 'Node issue',
          includeRunLink: false,
          includeNodeOutput: true,
          maxOutputFields: 0,
          maxOutputValueLen: 80,
        },
        workflow_succeeded: { includeFinalOutput: true },
      },
    },
    signal,
  );
  expect(await screen.findByText('通知配置已保存')).toBeVisible();
  expect(await screen.findByText('new-robot')).toBeVisible();
  expect(screen.getByLabelText('appSecret')).toHaveValue('');
  expect(reads.notification).toHaveBeenCalledTimes(2);
});

it('edits recipients and overrides without resending a read secret, retains unmodified events and clears selected overrides', async () => {
  render(<ManagementNotification context={context} />);
  await edit();
  expect(screen.getByLabelText('appSecret')).toHaveValue('');
  expect(screen.getByLabelText('appSecret')).toHaveAttribute('type', 'password');
  click('移除通知人 1');
  change('openConversationId 1', 'new-group');
  change('默认失败通知标题', '');
  const failed = within(screen.getByRole('region', { name: '节点失败消息配置' }));
  expect(failed.getByRole('combobox', { name: '包含运行链接' })).toHaveTextContent('否');
  expect(failed.getByLabelText('最大输出字段数')).toHaveValue(0);
  fireEvent.click(failed.getByRole('button', { name: '恢复默认' }));
  save();
  expect(writes.saveNotification).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      robotCode: 'old-robot',
      onFailureUsers: [],
      onFailureGroups: [{ openConversationId: 'new-group' }],
      onFailureMessageTitle: null,
      onFailureMessageIncludeRunLink: true,
      notifyOn: ['node_failed', 'node_rejected'],
      eventOptions: { provider_event: { title: 'provider title' } },
    },
    signal,
  );
  await screen.findByText('通知配置已保存');
});

it('retains legacy subscriptions, rejects a masked secret, and accepts deliberate secret rotation', async () => {
  reads.notification.mockResolvedValue({ ...config, notifyOn: null });
  render(<ManagementNotification context={context} />);
  await edit();
  expect(screen.getByRole('checkbox', { name: '使用服务端旧版事件策略' })).toBeChecked();
  change('appSecret', '****1234');
  save();
  expect(screen.getByRole('alert')).toHaveTextContent('不能使用掩码');
  expect(writes.saveNotification).not.toHaveBeenCalled();
  change('appSecret', 'replacement-value');
  save();
  const input = writes.saveNotification.mock.calls[0][2];
  expect(input.appSecret).toBe('replacement-value');
  expect(input).not.toHaveProperty('notifyOn');
  await screen.findByText('通知配置已保存');
});

it('does not allow deletion unless confirmed, and reloads the empty state after success', async () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  reads.notification.mockResolvedValueOnce(config).mockResolvedValueOnce(null);
  render(<ManagementNotification context={context} />);
  await screen.findByText('old-robot');
  click('删除通知配置');
  expect(writes.deleteNotification).not.toHaveBeenCalled();
  click('删除通知配置');
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(writes.deleteNotification).toHaveBeenCalledWith('wf', 'actor', signal);
  expect(await screen.findByText('尚未配置工作流通知')).toBeVisible();
});

it('blocks pending duplicates, clears a private draft on scope change and ignores the old completion', async () => {
  const request = deferred();
  writes.saveNotification.mockReturnValue(request.promise);
  reads.notification
    .mockResolvedValueOnce(config)
    .mockResolvedValueOnce({ ...config, workflowId: 'next', robotCode: 'other-robot' });
  const { rerender } = render(<ManagementNotification context={context} />);
  await edit();
  change('appSecret', 'private-draft');
  save();
  expect(screen.getByRole('button', { name: '保存通知配置' })).toBeDisabled();
  save();
  expect(writes.saveNotification).toHaveBeenCalledTimes(1);
  const sentSignal = writes.saveNotification.mock.calls[0][3];
  rerender(
    <ManagementNotification context={{ ...context, userId: 'new-actor', scopeKey: 'new-scope', workflowId: 'next' }} />,
  );
  expect(sentSignal.aborted).toBe(true);
  expect(await screen.findByText('other-robot')).toBeVisible();
  await act(async () => request.resolve());
  expect(screen.queryByText('通知配置已保存')).not.toBeInTheDocument();
  expect(reads.notification).toHaveBeenCalledTimes(2);
  await edit();
  expect(screen.getByLabelText('appSecret')).toHaveValue('');
});

it('shows retryable failure in place, and refreshes/discards the stale editor on conflict', async () => {
  writes.saveNotification
    .mockRejectedValueOnce(new ManagementWriteError('保存失败', 400))
    .mockRejectedValueOnce(new ManagementWriteError('配置已变化', 409));
  render(<ManagementNotification context={context} />);
  await edit();
  change('robotCode', 'modified-robot');
  save();
  expect(await screen.findByText('保存失败')).toBeVisible();
  expect(screen.getByLabelText('robotCode')).toHaveValue('modified-robot');
  save();
  expect(await screen.findByText('配置已变化')).toBeVisible();
  expect(await screen.findByText('old-robot')).toBeVisible();
  expect(reads.notification).toHaveBeenCalledTimes(2);
});

it.each([{ userId: undefined }, { scopeKey: '' }, { workflowId: ' ' }, { ready: false }, { userId: ' actor ' }])(
  'requires resolved scope and identity: %j',
  async (overrides) => {
    render(<ManagementNotification context={{ ...context, ...overrides }} />);
    expect(await screen.findByText('请选择工作流并确认登录身份')).toBeVisible();
    expect(reads.notification).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '配置通知' })).not.toBeInTheDocument();
    expect(writes.saveNotification).not.toHaveBeenCalled();
  },
);

it('does not offer writes after a failed read or mismatched workflow response', async () => {
  reads.notification
    .mockRejectedValueOnce(new Error('read failed'))
    .mockResolvedValueOnce({ ...config, workflowId: 'foreign' });
  render(<ManagementNotification context={context} />);
  expect(await screen.findByText('read failed')).toBeVisible();
  expect(screen.queryByRole('button', { name: '配置通知' })).not.toBeInTheDocument();
  click('重试读取');
  expect(await screen.findByText('通知配置与当前工作流不匹配')).toBeVisible();
  expect(screen.queryByRole('button', { name: '编辑通知配置' })).not.toBeInTheDocument();
  expect(writes.saveNotification).not.toHaveBeenCalled();
});

it('keeps an explicit empty event list distinct from the legacy setting without promising silence', async () => {
  reads.notification.mockResolvedValue({ ...config, notifyOn: [] });
  render(<ManagementNotification context={context} />);
  await edit();
  expect(screen.getByRole('checkbox', { name: '使用服务端旧版事件策略' })).not.toBeChecked();
  expect(screen.getByText(/仍可能发送默认失败通知/)).toBeVisible();
  save();
  expect(writes.saveNotification.mock.calls[0][2]).toHaveProperty('notifyOn', []);
  await screen.findByText('通知配置已保存');
});

it.each([
  ['includeRunLink', '包含运行链接'],
  ['includeNodeOutput', '包含节点输出'],
  ['includeFinalOutput', '包含最终总结输出'],
] as const)(
  'selects true, false and inherited defaults for %s without changing other overrides',
  async (key, label) => {
    render(<ManagementNotification context={context} />);
    await edit();
    const failed = within(screen.getByRole('region', { name: '节点失败消息配置' }));
    const trigger = failed.getByRole('combobox', { name: label });
    expect(trigger.tagName).toBe('BUTTON');
    expect(trigger).toHaveTextContent(key === 'includeRunLink' ? '否' : '默认');
    await selectOption(trigger, '是');
    expect(trigger).toHaveTextContent('是');
    await selectOption(trigger, '否');
    expect(trigger).toHaveTextContent('否');
    await selectOption(trigger, '默认');
    expect(trigger).toHaveTextContent('默认');
    expect(writes.saveNotification).not.toHaveBeenCalled();
    save();
    const expected = { ...config.eventOptions.node_failed };
    delete expected[key];
    expect(writes.saveNotification.mock.calls[0][2].eventOptions).toEqual({
      ...config.eventOptions,
      node_failed: expected,
    });
    await screen.findByText('通知配置已保存');
  },
);

it('supports keyboard selection and removes an empty event override when returning to default', async () => {
  reads.notification.mockResolvedValue({
    ...config,
    eventOptions: { node_failed: { includeRunLink: true }, provider_event: config.eventOptions.provider_event },
  });
  const user = userEvent.setup();
  render(<ManagementNotification context={context} />);
  await edit();
  const failed = within(screen.getByRole('region', { name: '节点失败消息配置' }));
  const trigger = failed.getByRole('combobox', { name: '包含运行链接' });
  expect(trigger).toHaveTextContent('是');
  trigger.focus();
  await user.keyboard('[ArrowDown]');
  await screen.findByRole('listbox');
  await user.keyboard('[End][Enter]');
  expect(trigger).toHaveTextContent('否');
  expect(trigger).toHaveFocus();
  await user.keyboard('[Space]');
  await screen.findByRole('listbox');
  await user.keyboard('[Home][Enter]');
  expect(trigger).toHaveTextContent('默认');
  expect(trigger).toHaveFocus();
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  expect(writes.saveNotification).not.toHaveBeenCalled();
  save();
  expect(writes.saveNotification.mock.calls[0][2].eventOptions).toEqual({
    provider_event: config.eventOptions.provider_event,
  });
  await screen.findByText('通知配置已保存');
});
