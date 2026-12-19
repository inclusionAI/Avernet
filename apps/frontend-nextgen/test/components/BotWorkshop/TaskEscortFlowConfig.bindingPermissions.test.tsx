/** @jest-environment jsdom */

import WorkflowBindingCard from '@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowBindingCard';
import WorkflowBindingPanel from '@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowBindingPanel';
import { useTaskEscortWorkflowBindings, type WorkflowBindingState } from '@/hooks/useTaskEscortWorkflowBindings';
import { taskEscortWorkflowBindingController as controller } from '@/services/backendApi/workflows/taskEscortWorkflowBindingController';
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  allowed,
  botId,
  botOwnerId,
  nextRevision,
  releases,
  renderPanel,
  request,
  resetBindingApi,
  risk,
  riskPermissions,
  stubApi,
  workflows,
  writes,
} from './TaskEscortFlowConfig.bindingFixtures';

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

beforeEach(resetBindingApi);

test('discards an old Bot owner response and never substitutes the Space ID', async () => {
  let resolveOld!: (rows: unknown) => void;
  const old = new Promise((resolve) => {
    resolveOld = resolve;
  });
  stubApi();
  request.mockImplementationOnce(() => old);
  const onSelectWorkflow = jest.fn();
  const { rerender } = renderPanel(onSelectWorkflow);
  const signal = request.mock.calls[0]?.[1]?.signal;
  rerender(
    <WorkflowBindingPanel
      workflows={workflows}
      selectedWorkflowId={null}
      botId={`${botId}:wrong`}
      botOwnerId={botOwnerId}
      serviceMode="non-service"
      editable
      onSelectWorkflow={onSelectWorkflow}
    />,
  );
  await act(async () => {
    resolveOld([allowed]);
  });
  expect(signal?.aborted).toBe(true);
  expect(screen.getByRole('switch', { name: '启用绑定：风险处理器' })).toBeDisabled();
  expect(request.mock.calls.filter(([path]) => path === riskPermissions)).toHaveLength(1);
  expect(writes()).toEqual([]);
});

test.each([
  ['read-only Bot', false, true],
  ['member with an editable Bot', true, false],
] as const)(
  '%s can inspect the grant and history but not edit from the card, badge or dialog',
  async (_, editable, canManageBinding) => {
    stubApi({ lockedReleaseId: '101', canManageBinding });
    const selectDag = jest.fn();
    renderPanel(selectDag, 'non-service', editable);
    const card = within(screen.getByRole('group', { name: '风险处理器' }));
    expect(await card.findByRole('button', { name: /新版本/ })).toBeDisabled();
    expect(card.getByRole('switch')).toBeDisabled();
    fireEvent.click(card.getByRole('switch'));
    fireEvent.click(card.getByRole('button', { name: '查看流程：风险处理器' }));
    expect(selectDag).toHaveBeenCalledWith('risk/a');
    fireEvent.click(card.getByRole('button', { name: '发布版本：风险处理器' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/只读模式/)).toBeInTheDocument();
    expect(dialog.queryAllByText(/修改绑定需要此 Bot 的管理权限/)).toHaveLength(canManageBinding ? 0 : 1);
    expect(dialog.getByRole('list', { name: '已发布版本' })).toHaveTextContent('V8 #29 · stable');
    expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #15');
    expect(dialog.getByRole('switch')).toBeDisabled();
    expect(dialog.getByRole('combobox', { name: '版本策略' })).toBeDisabled();
    expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toBeDisabled();
    const save = dialog.getByRole('button', { name: '保存绑定' });
    expect(save).toBeDisabled();
    fireEvent.click(save);
    expect(writes()).toEqual([]);
  },
);

test('losing release access replaces an unsaved mode and release with the confirmed lock', async () => {
  const user = userEvent.setup();
  const onSave = jest.fn();
  const permission = { ...allowed, workflowId: 'risk/a', versionMode: 'lock' as const, primaryReleaseId: '101' };
  const card = (history: WorkflowBindingState['releases']) => (
    <WorkflowBindingCard
      workflow={workflows[0]}
      selected={false}
      hasExactTarget
      serviceMode="non-service"
      editable
      state={{ permission: { kind: 'ready', value: permission }, releases: history }}
      onSelect={jest.fn()}
      onSave={onSave}
    />
  );
  const view = render(card({ kind: 'ready', value: { options: releases, active: null } }));
  await user.click(screen.getByRole('button', { name: /新版本/ }));
  await user.click(screen.getByRole('option', { name: 'V8 #29 · stable' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #29');
  const mode = dialog.getByRole('combobox', { name: '版本策略' });
  mode.focus();
  await user.keyboard('{ArrowDown}{Home}{Enter}');
  await user.click(await screen.findByRole('button', { name: '确认跟随默认运行版本' }));
  expect(mode).toHaveTextContent('跟随默认运行版本');

  view.rerender(card({ kind: 'error', message: '无权访问', accessDenied: true }));
  expect(dialog.getByText(/只读模式/)).toBeInTheDocument();
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('锁定已发布版本');
  const lock = dialog.getByRole('combobox', { name: '锁定已发布版本' });
  expect(lock).toBeDisabled();
  expect(lock).toHaveTextContent('当前锁定（发布列表未确认） · 101');
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(onSave).not.toHaveBeenCalled();
});

test.each([
  ['non-service', 'service'],
  ['service', 'personal'],
] as const)('a %s detail cannot edit a scoped %s grant', async (serviceMode, botType) => {
  stubApi({ botType });
  renderPanel(jest.fn(), serviceMode);
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(/Bot 类型与绑定权限不一致/)).toBeInTheDocument();
  expect(await card.findByText('可选发布 2 个')).toBeInTheDocument();
  expect(card.getByRole('switch')).toBeDisabled();
  fireEvent.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('跟随默认运行版本');
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(writes()).toEqual([]);
});

test('service members see the saved strategy instead of a proposed migration to lock', async () => {
  stubApi({ botType: 'service', canManageBinding: false });
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('可选发布 2 个')).toBeInTheDocument();
  fireEvent.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('跟随默认运行版本');
  expect(dialog.queryByRole('combobox', { name: '锁定已发布版本' })).not.toBeInTheDocument();
  expect(dialog.getByRole('switch')).toBeDisabled();
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(writes()).toEqual([]);
});

test.each([
  ['legacy row', [{ ...allowed, botType: undefined, canManageBinding: undefined }]],
  ['missing type', [{ ...allowed, botType: undefined }]],
  ['unknown type', [{ ...allowed, botType: 'non-service' }]],
  ['missing authority', [{ ...allowed, canManageBinding: undefined }]],
  ['numeric authority', [{ ...allowed, canManageBinding: 1 }]],
  ['string authority', [{ ...allowed, canManageBinding: 'true' }]],
  ['wildcard', [{ ...allowed, botId: '*' }]],
  ['another Bot', [{ ...allowed, botId: 'other' }]],
  ['space instead of owner', [{ ...allowed, botOwnerId: 'space-1' }]],
  ['different workflow', [{ ...allowed, workflowId: 'orders' }]],
  ['duplicate', [allowed, { ...allowed, id: 17 }]],
  ['unscoped ACL', [allowed, { ...allowed, id: 17, botOwnerId: 'another-owner' }]],
] as const)('rejects %s without retries, broader lookup or release access', async (_, rows) => {
  request.mockResolvedValueOnce(rows);
  const { result } = renderHook(() =>
    useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, 'non-service', true),
  );
  await waitFor(() => expect(result.current.values?.get('risk/a')?.permission.kind).toBe('error'));
  await expect(
    result.current.save('risk/a', { bindingEnabled: 0, versionMode: 'follow', primaryReleaseId: null }),
  ).resolves.toBe(false);
  expect(request.mock.calls).toEqual([
    [
      riskPermissions,
      expect.objectContaining({ method: 'GET', params: { botRef: 'bot-1:owner-1' }, injectUserId: false }),
    ],
  ]);
});

test.each([
  ['member', 'non-service', 'personal', false, true],
  ['read-only parent', 'non-service', 'personal', true, false],
  ['mismatched service', 'non-service', 'service', true, true],
  ['mismatched personal', 'service', 'personal', true, true],
] as const)(
  'the save boundary blocks both modes for a %s',
  async (_, serviceMode, botType, canManageBinding, editable) => {
    stubApi({ botType, canManageBinding });
    const { result } = renderHook(() =>
      useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, serviceMode, editable),
    );
    await waitFor(() => expect(result.current.values?.get('risk/a')?.releases.kind).toBe('ready'));
    await expect(
      result.current.save('risk/a', { bindingEnabled: 0, versionMode: 'follow', primaryReleaseId: null }),
    ).resolves.toBe(false);
    await expect(
      result.current.save('risk/a', { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101' }),
    ).resolves.toBe(false);
    expect(writes()).toEqual([]);
  },
);

test.each([undefined, 500])(
  'the save boundary blocks service follow with published or unknown history (error: %s)',
  async (releaseStatus) => {
    stubApi({ botType: 'service', releaseStatus });
    const { result } = renderHook(() =>
      useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, 'service', true),
    );
    await waitFor(() =>
      expect(result.current.values?.get('risk/a')?.releases.kind).toBe(releaseStatus ? 'error' : 'ready'),
    );
    await expect(
      result.current.save('risk/a', { bindingEnabled: 1, versionMode: 'follow', primaryReleaseId: null }),
    ).resolves.toBe(false);
    expect(writes()).toEqual([]);
  },
);

test('the controller never submits a member write or fetches releases for an inexact target', async () => {
  const signal = new AbortController().signal;
  await expect(
    controller.saveConfig(
      'risk/a',
      { botId, botOwnerId },
      { ...allowed, workflowId: 'risk/a', canManageBinding: false },
      { bindingEnabled: 0, versionMode: 'follow', primaryReleaseId: null },
      signal,
    ),
  ).rejects.toThrow();
  await expect(controller.getReleases('risk/a', { botId: '*', botOwnerId }, signal)).rejects.toThrow();
  expect(request).not.toHaveBeenCalled();
});

test('a scoped read-back downgrade immediately removes management without losing the saved state', async () => {
  stubApi();
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('可选发布 2 个')).toBeInTheDocument();
  request
    .mockResolvedValueOnce({ ok: true, permissionId: allowed.id, bindingRevision: nextRevision })
    .mockResolvedValueOnce([{ ...allowed, bindingEnabled: 0, bindingRevision: nextRevision, canManageBinding: false }]);
  fireEvent.click(card.getByRole('switch'));
  expect(await card.findByText('已停用')).toBeInTheDocument();
  expect(card.getByRole('switch')).toBeDisabled();
  expect(card.getByText(/修改绑定需要此 Bot 的管理权限/)).toBeInTheDocument();
  expect(request.mock.calls.map(([url, options]) => [url, options?.params])).toEqual([
    [riskPermissions, { botRef: 'bot-1:owner-1' }],
    ['/api/workflows/orders/binding-management/permissions', { botRef: 'bot-1:owner-1' }],
    [`${risk}/releases`, { limit: 100, botRef: 'bot-1:owner-1' }],
    [`${riskPermissions}/4/version-config`, { botRef: 'bot-1:owner-1' }],
    [riskPermissions, { botRef: 'bot-1:owner-1' }],
  ]);
});

test('a submit captured before a read-back cannot reuse the previous management grant', async () => {
  stubApi();
  const { result } = renderHook(() =>
    useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, 'non-service', true),
  );
  await waitFor(() => expect(result.current.values?.get('risk/a')?.releases.kind).toBe('ready'));
  const submit = result.current.save;
  const config = { bindingEnabled: 0, versionMode: 'follow', primaryReleaseId: null } as const;
  request
    .mockResolvedValueOnce({ ok: true, permissionId: allowed.id, bindingRevision: nextRevision })
    .mockResolvedValueOnce([{ ...allowed, ...config, bindingRevision: nextRevision, canManageBinding: false }]);
  await act(async () => {
    await expect(submit('risk/a', config)).resolves.toBe(true);
  });
  await expect(submit('risk/a', config)).resolves.toBe(false);
  expect(writes()).toHaveLength(1);
});
