/** @jest-environment jsdom */
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { ManagementFacades, ManagementPermissions } from '@/pages/TaskEscort/parity/management/ManagementPermissions';
import { managementService } from '@/services/taskEscortParity/managementService';
import { ManagementWriteError, managementWrites } from '@/services/taskEscortParity/managementWrites';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/managementService', () => ({
  managementService: { permissions: jest.fn(), facades: jest.fn() },
}));
jest.mock('@/services/taskEscortParity/managementWrites', () => ({
  ...jest.requireActual('@/services/taskEscortParity/managementWrites'),
  managementWrites: {
    upsertPermission: jest.fn(),
    removePermission: jest.fn(),
    bindFacade: jest.fn(),
    updateFacade: jest.fn(),
    unbindFacade: jest.fn(),
  },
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
const permission = { id: 7, botOwnerId: 'owner-a', botId: null, canView: true, canExecute: false, canEdit: false };
const facade = { command: '/run', remark: 'Run workflow', workflowId: 'wf', packId: 'pack-a' };
const signal = expect.any(AbortSignal);

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

async function openAddPermission() {
  await screen.findByText('暂无 Bot 权限');
  fireEvent.click(screen.getByRole('button', { name: '添加权限' }));
  return within(screen.getByRole('form', { name: '添加权限' }));
}

async function openBindFacade() {
  await screen.findByText('暂无命令绑定');
  fireEvent.click(screen.getByRole('button', { name: '绑定命令' }));
  return within(screen.getByRole('form', { name: '绑定命令' }));
}

beforeEach(() => {
  jest.resetAllMocks();
  reads.permissions.mockResolvedValue([]);
  reads.facades.mockResolvedValue([]);
});
afterEach(() => jest.restoreAllMocks());

it.each([
  ['  ', null],
  [' bot-9 ', 'bot-9'],
] as const)(
  'saves the targeted grant for Bot field %j, using explicit scoped identity and refreshing the list',
  async (value, botId) => {
    const savedPermission = { ...permission, botId, canExecute: false, canEdit: true };
    const request = deferred();
    writes.upsertPermission.mockReturnValue(request.promise);
    reads.permissions.mockResolvedValueOnce([]).mockResolvedValueOnce([savedPermission]);
    render(<ManagementPermissions context={context} />);
    const form = await openAddPermission();
    const save = form.getByRole('button', { name: '保存权限' });
    fireEvent.change(form.getByRole('textbox', { name: 'Owner ID' }), { target: { value: '  ' } });
    expect(save).toBeDisabled();
    fireEvent.change(form.getByRole('textbox', { name: 'Owner ID' }), { target: { value: ' owner-a ' } });
    fireEvent.change(form.getByRole('textbox', { name: 'Bot ID' }), { target: { value } });
    fireEvent.click(form.getByRole('checkbox', { name: '执行' }));
    fireEvent.click(form.getByRole('checkbox', { name: '编辑' }));
    fireEvent.click(save);
    expect(writes.upsertPermission).toHaveBeenCalledWith(
      'wf',
      'actor',
      {
        botOwnerId: 'owner-a',
        botId,
        canView: true,
        canExecute: false,
        canEdit: true,
      },
      signal,
    );
    expect(save).toBeDisabled();
    expect(form.getByRole('textbox', { name: 'Owner ID' })).toBeDisabled();
    expect(form.getByRole('button', { name: '取消' })).toBeDisabled();
    fireEvent.submit(screen.getByRole('form', { name: '添加权限' }));
    expect(writes.upsertPermission).toHaveBeenCalledTimes(1);
    expect(reads.permissions).toHaveBeenCalledTimes(1);
    await act(async () => request.resolve());
    expect(await screen.findByText(botId ?? 'owner 级')).toBeInTheDocument();
    expect(screen.queryByRole('form', { name: '添加权限' })).not.toBeInTheDocument();
    expect(screen.getByText('权限已保存')).toHaveAttribute('role', 'status');
    expect(reads.permissions).toHaveBeenCalledTimes(2);
    expect(reads.permissions).toHaveBeenLastCalledWith('wf', 'actor', signal);
  },
);

it('requires deliberate wildcard confirmation and resets it when the target changes', async () => {
  writes.upsertPermission.mockResolvedValue(undefined);
  render(<ManagementPermissions context={context} />);
  const form = await openAddPermission();
  const save = form.getByRole('button', { name: '保存权限' });
  fireEvent.change(form.getByRole('textbox', { name: 'Owner ID' }), { target: { value: ' * ' } });
  expect(save).toBeDisabled();
  fireEvent.click(form.getByRole('checkbox', { name: /确认使用通配权限.*所有人.*owner 级/ }));
  expect(save).toBeEnabled();
  fireEvent.change(form.getByRole('textbox', { name: 'Bot ID' }), { target: { value: '*' } });
  expect(save).toBeDisabled();
  fireEvent.submit(screen.getByRole('form', { name: '添加权限' }));
  expect(writes.upsertPermission).not.toHaveBeenCalled();
  fireEvent.click(form.getByRole('checkbox', { name: /确认使用通配权限.*所有人.*所有 bot/ }));
  fireEvent.click(save);
  expect(writes.upsertPermission).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      botOwnerId: '*',
      botId: '*',
      canView: true,
      canExecute: true,
      canEdit: false,
    },
    signal,
  );
  await screen.findByText('权限已保存');
});

it('does not silently overwrite an existing grant when saving the same target', async () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  reads.permissions.mockResolvedValue([permission]);
  render(<ManagementPermissions context={context} />);
  await screen.findByText('owner-a');
  fireEvent.click(screen.getByRole('button', { name: '添加权限' }));
  fireEvent.change(screen.getByRole('textbox', { name: 'Owner ID' }), { target: { value: 'owner-a' } });
  fireEvent.click(screen.getByRole('button', { name: '保存权限' }));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('覆盖 Owner「owner-a」与 Bot「owner 级」'));
  expect(writes.upsertPermission).not.toHaveBeenCalled();
});

it('confirms permission removal and sends both the row ID and original owner/Bot identity', async () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  reads.permissions.mockResolvedValueOnce([permission]).mockResolvedValueOnce([]);
  writes.removePermission.mockResolvedValue(undefined);
  render(<ManagementPermissions context={context} />);
  await screen.findByText('owner-a');
  const remove = screen.getByRole('button', { name: '删除权限' });
  fireEvent.click(remove);
  expect(writes.removePermission).not.toHaveBeenCalled();
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Owner「owner-a」与 Bot「owner 级」'));
  fireEvent.click(remove);
  expect(writes.removePermission).toHaveBeenCalledWith(
    'wf',
    'actor',
    {
      id: 7,
      botOwnerId: 'owner-a',
      botId: null,
    },
    signal,
  );
  expect(await screen.findByText('暂无 Bot 权限')).toBeInTheDocument();
  expect(screen.queryByText('owner-a')).not.toBeInTheDocument();
});

it('binds a trimmed command and optional remark, then reads the actual returned row', async () => {
  reads.facades.mockResolvedValueOnce([]).mockResolvedValueOnce([facade]);
  writes.bindFacade.mockResolvedValue(undefined);
  render(<ManagementFacades context={context} />);
  const form = await openBindFacade();
  const bind = form.getByRole('button', { name: '确认绑定' });
  expect(bind).toBeDisabled();
  fireEvent.change(form.getByRole('textbox', { name: '命令' }), { target: { value: ' /run ' } });
  fireEvent.change(form.getByRole('textbox', { name: '备注' }), { target: { value: ' Run workflow ' } });
  fireEvent.click(bind);
  expect(writes.bindFacade).toHaveBeenCalledWith('wf', 'actor', { command: '/run', remark: 'Run workflow' }, signal);
  await screen.findByText('pack-a');
  expect(screen.getByText('Run workflow')).toBeInTheDocument();
  expect(screen.queryByRole('form', { name: '绑定命令' })).not.toBeInTheDocument();
  expect(reads.facades).toHaveBeenCalledTimes(2);
  expect(reads.facades).toHaveBeenLastCalledWith('wf', 'actor', signal);
});

it('edits only the remark, including explicitly clearing it, and confirms unbinding', async () => {
  const confirm = jest.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  reads.facades
    .mockResolvedValueOnce([facade])
    .mockResolvedValueOnce([{ ...facade, remark: '' }])
    .mockResolvedValueOnce([]);
  writes.updateFacade.mockResolvedValue(undefined);
  writes.unbindFacade.mockResolvedValue(undefined);
  render(<ManagementFacades context={context} />);
  fireEvent.click(await screen.findByRole('button', { name: '更新备注' }));
  const form = within(screen.getByRole('form', { name: '更新备注' }));
  expect(form.getByRole('textbox', { name: '命令' })).toHaveAttribute('readonly');
  const remark = form.getByRole('textbox', { name: '备注' });
  expect(remark).toHaveValue('Run workflow');
  fireEvent.change(remark, { target: { value: '' } });
  fireEvent.click(form.getByRole('button', { name: '保存备注' }));
  expect(writes.updateFacade).toHaveBeenCalledWith('wf', 'actor', { command: '/run', remark: '' }, signal);
  await waitFor(() => {
    const row = within(screen.getByRole('listitem'));
    expect(row.getByText('备注').nextElementSibling).toBeEmptyDOMElement();
    expect(row.getByRole('button', { name: '解绑命令' })).toBeEnabled();
  });
  const unbind = screen.getByRole('button', { name: '解绑命令' });
  fireEvent.click(unbind);
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining('解绑命令「/run」'));
  expect(writes.unbindFacade).not.toHaveBeenCalled();
  fireEvent.click(unbind);
  expect(writes.unbindFacade).toHaveBeenCalledWith('wf', 'actor', { command: '/run' }, signal);
  await screen.findByText('暂无命令绑定');
  expect(reads.facades).toHaveBeenCalledTimes(3);
});

it('keeps the draft on a failed write, hides raw provider errors, and supports refresh before retry', async () => {
  reads.facades.mockResolvedValueOnce([]).mockResolvedValueOnce([]).mockResolvedValueOnce([facade]);
  writes.bindFacade.mockRejectedValueOnce(new Error('upstream-only-message')).mockResolvedValueOnce(undefined);
  render(<ManagementFacades context={context} />);
  const form = await openBindFacade();
  const command = form.getByRole('textbox', { name: '命令' });
  const bind = form.getByRole('button', { name: '确认绑定' });
  fireEvent.change(command, { target: { value: '/run' } });
  fireEvent.click(bind);
  const alert = await screen.findByRole('alert');
  expect(alert).not.toBeEmptyDOMElement();
  expect(alert).not.toHaveTextContent('upstream-only-message');
  expect(command).toHaveValue('/run');
  expect(reads.facades).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('命令已绑定')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '刷新配置' }));
  expect(bind).toBeDisabled();
  await waitFor(() => expect(bind).toBeEnabled());
  expect(command).toHaveValue('/run');
  expect(reads.facades).toHaveBeenCalledTimes(2);
  expect(writes.bindFacade).toHaveBeenCalledTimes(1);
  fireEvent.click(bind);
  expect(writes.bindFacade).toHaveBeenLastCalledWith('wf', 'actor', { command: '/run' }, signal);
  await screen.findByText('命令已绑定');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('drops the previous draft and ignores a late write success after a scope change', async () => {
  const request = deferred();
  writes.bindFacade.mockReturnValue(request.promise);
  const { rerender } = render(<ManagementFacades context={context} />);
  const form = await openBindFacade();
  fireEvent.change(form.getByRole('textbox', { name: '命令' }), { target: { value: '/old' } });
  fireEvent.click(form.getByRole('button', { name: '确认绑定' }));
  const oldSignal = writes.bindFacade.mock.calls[0][3];
  expect(oldSignal.aborted).toBe(false);
  rerender(<ManagementFacades context={{ ...context, scopeKey: 'other:actor' }} />);
  expect(oldSignal.aborted).toBe(true);
  expect(screen.queryByRole('form', { name: '绑定命令' })).not.toBeInTheDocument();
  await openBindFacade();
  fireEvent.change(screen.getByRole('textbox', { name: '命令' }), { target: { value: '/new' } });
  await act(async () => request.resolve());
  expect(screen.queryByText('命令已绑定')).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '命令' })).toHaveValue('/new');
  expect(reads.facades).toHaveBeenCalledTimes(2);
});

it('never enables writes without explicit ready identity or while the scoped read fails', async () => {
  reads.permissions.mockRejectedValueOnce(new Error('读取失败，请重试')).mockResolvedValueOnce([]);
  const { rerender } = render(<ManagementPermissions context={{ ...context, userId: undefined }} />);
  expect(reads.permissions).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: '添加权限' })).toBeDisabled();
  rerender(<ManagementPermissions context={context} />);
  await screen.findByRole('alert');
  expect(screen.getByRole('button', { name: '添加权限' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '添加权限' })).toBeEnabled());
  expect(writes.upsertPermission).not.toHaveBeenCalled();
});

it('does not replace a currently bound command through the new-binding form', async () => {
  reads.facades.mockResolvedValue([facade]);
  render(<ManagementFacades context={context} />);
  await screen.findByText('/run');
  fireEvent.click(screen.getByRole('button', { name: '绑定命令' }));
  const form = within(screen.getByRole('form', { name: '绑定命令' }));
  fireEvent.change(form.getByRole('textbox', { name: '命令' }), { target: { value: ' /run ' } });
  expect(form.getByRole('button', { name: '确认绑定' })).toBeDisabled();
  expect(form.getByText('此命令已绑定，请更新现有绑定的备注。')).toBeInTheDocument();
  fireEvent.submit(screen.getByRole('form', { name: '绑定命令' }));
  expect(writes.bindFacade).not.toHaveBeenCalled();
});

it('does not allow another removal while a destructive write or its refresh is outstanding', async () => {
  jest.spyOn(window, 'confirm').mockReturnValue(true);
  const request = deferred();
  const next = new Promise<(typeof permission)[]>(() => {});
  reads.permissions.mockResolvedValueOnce([permission]).mockReturnValueOnce(next);
  writes.removePermission.mockReturnValue(request.promise);
  render(<ManagementPermissions context={context} />);
  await screen.findByText('owner-a');
  const remove = screen.getByRole('button', { name: '删除权限' });
  fireEvent.click(remove);
  expect(remove).toBeDisabled();
  expect(screen.getByRole('button', { name: '添加权限' })).toBeDisabled();
  fireEvent.click(remove);
  expect(writes.removePermission).toHaveBeenCalledTimes(1);
  await act(async () => request.resolve());
  expect(screen.queryByRole('button', { name: '删除权限' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '添加权限' })).toBeDisabled();
  expect(reads.permissions).toHaveBeenCalledTimes(2);
});

it('refreshes on conflict without replaying the write or discarding the draft', async () => {
  const conflict = '配置已变化或与现有记录冲突，请刷新后确认';
  reads.facades.mockResolvedValueOnce([]).mockResolvedValueOnce([facade]);
  writes.bindFacade.mockRejectedValueOnce(new ManagementWriteError(conflict, 409));
  render(<ManagementFacades context={context} />);
  const form = await openBindFacade();
  fireEvent.change(form.getByRole('textbox', { name: '命令' }), { target: { value: '/run' } });
  fireEvent.change(form.getByRole('textbox', { name: '备注' }), { target: { value: 'My draft' } });
  fireEvent.click(form.getByRole('button', { name: '确认绑定' }));
  await screen.findByText('pack-a');
  expect(screen.getByRole('alert')).toHaveTextContent(conflict);
  expect(form.getByRole('textbox', { name: '备注' })).toHaveValue('My draft');
  expect(form.getByRole('button', { name: '确认绑定' })).toBeDisabled();
  expect(reads.facades).toHaveBeenCalledTimes(2);
  expect(writes.bindFacade).toHaveBeenCalledTimes(1);
});
