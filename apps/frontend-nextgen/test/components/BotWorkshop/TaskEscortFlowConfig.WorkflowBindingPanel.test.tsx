/** @jest-environment jsdom */

import { useTaskEscortWorkflowBindings } from '@/hooks/useTaskEscortWorkflowBindings';
import '@testing-library/jest-dom';
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  allowed,
  botId,
  botOwnerId,
  nextRevision,
  priorRevision,
  published,
  releases,
  renderPanel,
  request,
  resetBindingApi,
  riskConfig,
  riskPermissions,
  stubApi,
  writes,
} from './TaskEscortFlowConfig.bindingFixtures';

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

beforeEach(resetBindingApi);

test('renders one card per workflow with a confirmed count and leaves DAG selection independent of binding', async () => {
  stubApi();
  const onSelect = jest.fn();
  renderPanel(onSelect);
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  const orders = within(screen.getByRole('group', { name: '订单审核' }));

  expect(await screen.findByText('已启用 1 / 2 个流程')).toBeInTheDocument();
  expect(screen.getByText(/停用绑定后，此 Bot 不能启动该工作流的新任务/)).toBeInTheDocument();
  expect(await risk.findByText('跟随默认运行版本 · V3 #33 · rollback')).toBeInTheDocument();
  expect(risk.getByRole('switch')).toBeChecked();
  expect(risk.getByText('可选发布 2 个')).toBeInTheDocument();
  expect(orders.getByRole('switch')).toBeDisabled();
  expect(orders.getByText(/当前 Bot 和 Owner 没有此工作流的精确执行授权/)).toBeInTheDocument();
  fireEvent.click(orders.getByRole('button', { name: '查看流程：订单审核' }));
  expect(onSelect).toHaveBeenCalledWith('orders');
  expect(writes()).toEqual([]);
});

test('uses real immutable release IDs, keeps the default separate, and reads back per-card saves', async () => {
  stubApi();
  const selectDag = jest.fn();
  const user = userEvent.setup();
  renderPanel(selectDag);
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));

  const history = risk.getByRole('button', { name: '发布版本：风险处理器' });
  await waitFor(() => expect(history).toBeEnabled());
  await user.click(history);
  const dialog = within(screen.getByRole('dialog'));
  expect(await dialog.findByText('默认运行版本：V3 #33 · rollback')).toBeInTheDocument();
  dialog.getByRole('combobox', { name: '版本策略' }).focus();
  await user.keyboard('{ArrowDown}{End}{Enter}');
  const lock = dialog.getByRole('combobox', { name: '锁定已发布版本' });
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  lock.focus();
  await user.keyboard('{ArrowDown}');
  expect(screen.getByRole('option', { name: 'V8 #29 · stable' })).toBeInTheDocument();
  expect(screen.getByRole('option', { name: 'V8 #15' })).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: /rollback/ })).not.toBeInTheDocument();
  await user.keyboard('{End}{Enter}');
  await user.click(dialog.getByRole('button', { name: '保存绑定' }));
  expect(await risk.findByText('锁定 V8 #15')).toBeInTheDocument();
  expect(risk.getByText('新版本 V8 #29 · stable')).toBeInTheDocument();
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        method: 'PUT',
        injectUserId: false,
        params: { botRef: 'bot-1:owner-1' },
        data: { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: priorRevision },
      }),
    ],
  ]);
  expect(request).toHaveBeenLastCalledWith(
    riskPermissions,
    expect.objectContaining({ method: 'GET', params: { botRef: 'bot-1:owner-1' } }),
  );

  fireEvent.click(risk.getByRole('switch'));
  expect(await screen.findByText('已启用 0 / 2 个流程')).toBeInTheDocument();
  expect(writes()[1]).toEqual([
    riskConfig,
    expect.objectContaining({
      data: { bindingEnabled: 0, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: nextRevision },
    }),
  ]);
  expect(selectDag).not.toHaveBeenCalled();
});

test('toggles a lock outside the 100 release options without replacing or rounding its ID', async () => {
  const lockedReleaseId = '90071992547409933';
  stubApi({
    lockedReleaseId,
    lockUnavailable: false,
    releaseOptions: Array.from({ length: 100 }, (_, i) => ({
      releaseId: String(1000 + i),
      version: 10 + i,
      deployNumber: 300 + i,
      tagName: null,
      isActive: false,
    })),
  });
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await risk.findByText('可选发布 100 个')).toBeInTheDocument();
  fireEvent.click(risk.getByRole('switch'));
  expect(await risk.findByText('已停用')).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        data: {
          bindingEnabled: 0,
          versionMode: 'lock',
          primaryReleaseId: lockedReleaseId,
          expectedRevision: priorRevision,
        },
      }),
    ],
  ]);
  expect(request).toHaveBeenLastCalledWith(
    riskPermissions,
    expect.objectContaining({ method: 'GET', params: { botRef: 'bot-1:owner-1' } }),
  );

  fireEvent.click(risk.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent(
    `当前锁定（不在列表） · ${lockedReleaseId}`,
  );
  fireEvent.click(dialog.getByRole('switch'));
  fireEvent.click(dialog.getByRole('button', { name: '保存绑定' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(risk.getByRole('switch')).toBeChecked();
  expect(writes()[1]).toEqual([
    riskConfig,
    expect.objectContaining({
      data: {
        bindingEnabled: 1,
        versionMode: 'lock',
        primaryReleaseId: lockedReleaseId,
        expectedRevision: nextRevision,
      },
    }),
  ]);
});

test('retains only the current lock when the release request fails', async () => {
  const lockedReleaseId = '90071992547409933';
  stubApi({ lockedReleaseId, releaseStatus: 500 });
  const user = userEvent.setup();
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await risk.findByText(/无法读取发布版本/)).toBeInTheDocument();
  expect(risk.queryByText(/可选发布|新版本/)).not.toBeInTheDocument();
  await user.click(risk.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  const lock = dialog.getByRole('combobox', { name: '锁定已发布版本' });
  expect(dialog.queryByRole('list', { name: '已发布版本' })).not.toBeInTheDocument();
  lock.focus();
  await user.keyboard('{ArrowDown}');
  expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual([
    `当前锁定（发布列表未确认） · ${lockedReleaseId}`,
  ]);
  await user.keyboard('{Escape}');
  await user.click(dialog.getByRole('button', { name: '取消' }));
  fireEvent.click(risk.getByRole('switch'));
  expect(await risk.findByText('已停用')).toBeInTheDocument();
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        data: {
          bindingEnabled: 0,
          versionMode: 'lock',
          primaryReleaseId: lockedReleaseId,
          expectedRevision: priorRevision,
        },
      }),
    ],
  ]);
});

test.each([false, true])(
  'rejects a new unlisted ID even at the save boundary (failed release read: %s)',
  async (failReleases) => {
    stubApi({ lockedReleaseId: '90071992547409933', releaseStatus: failReleases ? 500 : undefined });
    const { result } = renderHook(() =>
      useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, 'non-service', true),
    );
    await waitFor(() => {
      expect(result.current.values?.get('risk/a')?.permission.kind).toBe('ready');
      expect(result.current.values?.get('risk/a')?.releases.kind).toBe(failReleases ? 'error' : 'ready');
    });
    await expect(
      result.current.save('risk/a', {
        bindingEnabled: 0,
        versionMode: 'lock',
        primaryReleaseId: '90071992547409934',
      }),
    ).resolves.toBe(false);
    expect(writes()).toEqual([]);
  },
);

test('presents follow as a draft default for an exact row without a saved configuration', async () => {
  stubApi({ neverConfigured: true });
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await risk.findByText('未配置')).toBeInTheDocument();
  expect(risk.queryByText(/跟随默认运行版本/)).not.toBeInTheDocument();
  fireEvent.click(risk.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('跟随默认运行版本');
  expect(writes()).toEqual([]);
  fireEvent.click(dialog.getByRole('switch'));
  fireEvent.click(dialog.getByRole('button', { name: '保存绑定' }));
  expect(await screen.findByText('已启用 1 / 2 个流程')).toBeInTheDocument();
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        data: { bindingEnabled: 1, versionMode: 'follow', primaryReleaseId: null, expectedRevision: null },
      }),
    ],
  ]);
});

// The permissions read is authoritative even if a stale release list still contains the old ID.
test.each(['follow', 'lock'] as const)('requires an explicit %s repair for a renamed workflow lock', async (mode) => {
  stubApi({
    lockedReleaseId: releases[0].releaseId,
    lockUnavailable: true,
    releaseStatus: mode === 'follow' ? 500 : undefined,
    bindingEnabled: mode === 'follow' ? 0 : 1,
  });
  const user = userEvent.setup();
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('待重新选版')).toBeInTheDocument();
  const toggle = card.getByRole('switch');
  expect(toggle).toBeDisabled();
  expect(toggle).not.toBeChecked();
  await user.click(toggle);
  expect(writes()).toEqual([]);

  await user.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  const save = dialog.getByRole('button', { name: '保存绑定' });
  expect(save).toBeDisabled();
  let optionTexts: string[] = [];
  if (mode === 'follow') {
    // Enabling only the draft switch must not make the old lock savable.
    await user.click(dialog.getByRole('switch'));
    dialog.getByRole('combobox', { name: '版本策略' }).focus();
    await user.keyboard('{ArrowDown}{Home}{Enter}');
    const confirmation = within(await screen.findByRole('alertdialog'));
    await user.click(confirmation.getByRole('button', { name: '确认跟随默认运行版本' }));
  } else {
    dialog.getByRole('combobox', { name: '锁定已发布版本' }).focus();
    await user.keyboard('{ArrowDown}');
    optionTexts = screen.getAllByRole('option').map((option) => option.textContent ?? '');
    await user.keyboard('{Enter}');
  }
  expect(writes()).toEqual([]);
  expect(save).toBeEnabled();
  expect(optionTexts).toEqual(mode === 'lock' ? ['V8 #15'] : []);
  await user.click(save);
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(card.queryByText('待重新选版')).not.toBeInTheDocument();
  expect(card.getByRole('switch')).toBeChecked();
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        method: 'PUT',
        data: {
          bindingEnabled: 1,
          versionMode: mode,
          primaryReleaseId: mode === 'lock' ? '101' : null,
          expectedRevision: priorRevision,
        },
      }),
    ],
  ]);
});

test('switching a lock to follow requires risk confirmation, then a separate binding save', async () => {
  stubApi({ lockedReleaseId: '101' });
  const user = userEvent.setup();
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('锁定 V8 #15')).toBeInTheDocument();
  await user.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  const mode = dialog.getByRole('combobox', { name: '版本策略' });
  mode.focus();
  await user.keyboard('{ArrowDown}{Home}{Enter}');
  const confirmation = await screen.findByRole('alertdialog', { name: '确认解除版本锁定？' });
  expect(confirmation).toHaveTextContent(/风险处理器.*发布或回滚.*新任务/);
  await user.click(within(confirmation).getByRole('button', { name: '取消' }));
  expect(mode).toHaveTextContent('锁定已发布版本');
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #15');
  mode.focus();
  await user.keyboard('{ArrowDown}{Home}{Enter}');
  await user.click(await screen.findByRole('button', { name: '确认跟随默认运行版本' }));
  expect(mode).toHaveTextContent('跟随默认运行版本');
  expect(writes()).toEqual([]);
  await user.click(dialog.getByRole('button', { name: '保存绑定' }));
  expect(await card.findByText('跟随默认运行版本 · V3 #33 · rollback')).toBeInTheDocument();
  expect(writes()[0][1]?.data).toEqual({
    bindingEnabled: 1,
    versionMode: 'follow',
    primaryReleaseId: null,
    expectedRevision: priorRevision,
  });
});

test('new-version badge opens the lock picker without changing the current lock or selecting the DAG', async () => {
  stubApi({
    botType: 'service',
    lockedReleaseId: '101',
    releaseOptions: [{ ...releases[0], isActive: true }, releases[1]],
    defaultRelease: releases[0],
  });
  const user = userEvent.setup();
  const selectDag = jest.fn();
  renderPanel(selectDag, 'service');
  await user.click(await screen.findByRole('button', { name: '新版本 V8 #29 · stable' }));
  expect(screen.getByRole('option', { name: 'V8 #15（线上）' })).toHaveAttribute('data-state', 'checked');
  await user.click(screen.getByRole('option', { name: 'V8 #29 · stable' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #29 · stable');
  expect(writes()).toEqual([]);
  await user.click(dialog.getByRole('button', { name: '保存绑定' }));
  expect(await screen.findByText('待发布版本：V8 #29 · stable')).toBeInTheDocument();
  expect(screen.getByText('线上版本：V8 #15')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /新版本/ })).not.toBeInTheDocument();
  expect(writes()[0][1]?.data).toEqual({
    bindingEnabled: 1,
    versionMode: 'lock',
    primaryReleaseId: releases[0].releaseId,
    expectedRevision: priorRevision,
  });
  expect(selectDag).not.toHaveBeenCalled();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  await user.click(card.getByRole('button', { name: '绑定态' }));
  const reopened = within(screen.getByRole('dialog'));
  expect(reopened.getByText(/待发布版本仅在确认切流后生效/)).toBeInTheDocument();
  expect(reopened.getByText('线上版本：V8 #15')).toBeInTheDocument();
  expect(reopened.getByText('待发布版本：V8 #29 · stable')).toBeInTheDocument();
  expect(reopened.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #29 · stable（待发布）');
  expect(writes()).toHaveLength(1);
});

test.each([undefined, '102'])(
  'an unchanged service picker cannot overwrite a concurrent draft (initial: %s)',
  async (pendingReleaseId) => {
    stubApi({ botType: 'service', lockedReleaseId: '101', pendingReleaseId });
    const user = userEvent.setup();
    renderPanel(jest.fn(), 'service');
    const card = within(screen.getByRole('group', { name: '风险处理器' }));
    await card.findByText('线上版本：V8 #15');
    await user.click(card.getByRole('button', { name: '绑定态' }));
    const save = within(screen.getByRole('dialog')).getByRole('button', { name: '保存绑定' });
    expect(save).toBeDisabled();
    await user.click(save);
    expect(writes()).toEqual([]);
  },
);

test('only explicitly saving the online release cancels a pending service lock, even outside the release page', async () => {
  const onlineId = '90071992547409936';
  const pendingId = '90071992547409937';
  stubApi({ botType: 'service', lockedReleaseId: onlineId, pendingReleaseId: pendingId });
  const user = userEvent.setup();
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(`线上版本：发布 ${onlineId}`)).toBeInTheDocument();
  expect(card.getByText(`待发布版本：发布 ${pendingId}`)).toBeInTheDocument();
  const toggle = card.getByRole('switch');
  expect(toggle).toBeDisabled();
  await user.click(toggle);
  await user.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByText(`线上版本：发布 ${onlineId}`)).toBeInTheDocument();
  expect(dialog.getByText(`待发布版本：发布 ${pendingId}`)).toBeInTheDocument();
  expect(dialog.getByRole('switch')).toBeDisabled();
  const picker = dialog.getByRole('combobox', { name: '锁定已发布版本' });
  expect(picker).toHaveTextContent(`待发布版本 · ${pendingId}`);
  await user.click(picker);
  await user.click(screen.getByRole('option', { name: `线上版本（不在列表） · ${onlineId}` }));
  expect(dialog.getByText(/保存后将取消暂存/)).toBeInTheDocument();
  expect(writes()).toEqual([]);
  await user.click(dialog.getByRole('button', { name: '保存绑定' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  expect(writes()).toHaveLength(1);
  expect(writes()[0][1]?.data).toEqual({
    bindingEnabled: 1,
    versionMode: 'lock',
    primaryReleaseId: onlineId,
    expectedRevision: priorRevision,
  });
  expect(card.getByText(`线上版本：发布 ${onlineId}`)).toBeInTheDocument();
  expect(card.queryByText(/待发布版本/)).not.toBeInTheDocument();
  expect(toggle).toBeEnabled();
});

test.each([0, 1] as const)(
  'blocks changing a service lock with a disabled binding before or after editing (%i)',
  async (bindingEnabled) => {
    stubApi({ botType: 'service', lockedReleaseId: '101', bindingEnabled });
    const user = userEvent.setup();
    renderPanel(jest.fn(), 'service');
    await user.click(await screen.findByRole('button', { name: '新版本 V8 #29 · stable' }));
    await user.click(screen.getByRole('option', { name: 'V8 #29 · stable' }));
    const dialog = within(screen.getByRole('dialog'));
    const save = dialog.getByRole('button', { name: '保存绑定' });
    expect(save).toHaveProperty('disabled', bindingEnabled === 0);
    await user.click(dialog.getByRole('switch'));
    expect(dialog.getByText(/换版时绑定必须保持启用/)).toBeInTheDocument();
    expect(save).toBeDisabled();
    await user.click(save);
    expect(writes()).toEqual([]);
  },
);

test('rejects a service version change that directly replaces the online lock instead of staging it', async () => {
  stubApi({ botType: 'service', lockedReleaseId: '101' });
  const user = userEvent.setup();
  renderPanel(jest.fn(), 'service');
  await user.click(await screen.findByRole('button', { name: '新版本 V8 #29 · stable' }));
  await user.click(screen.getByRole('option', { name: 'V8 #29 · stable' }));
  const dialog = within(screen.getByRole('dialog'));
  const changed = {
    ...allowed,
    botType: 'service',
    versionMode: 'lock',
    primaryReleaseId: releases[0].releaseId,
    pendingReleaseId: null,
    bindingRevision: nextRevision,
  };
  request.mockResolvedValueOnce({ ok: true, permissionId: changed.id, ...changed }).mockResolvedValueOnce([changed]);
  await user.click(dialog.getByRole('button', { name: '保存绑定' }));
  expect(await dialog.findByRole('alert')).toHaveTextContent(/未能确认绑定保存/);
  expect(dialog.getByText('线上版本：V8 #15')).toBeInTheDocument();
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(writes()).toHaveLength(1);
});

test('service defaults to the active published ID, not newest, even if history arrives after opening', async () => {
  let finish!: () => void;
  const releaseGate = new Promise<void>((resolve) => {
    finish = resolve;
  });
  stubApi({
    botType: 'service',
    neverConfigured: true,
    releaseOptions: published,
    defaultRelease: published[1],
    releaseGate,
  });
  const user = userEvent.setup();
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(/发布情况尚未确认/)).toBeInTheDocument();
  expect(card.getByRole('switch')).toBeDisabled();
  await user.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  const mode = dialog.getByRole('combobox', { name: '版本策略' });
  const save = dialog.getByRole('button', { name: '保存绑定' });
  expect(mode).toBeDisabled();
  expect(save).toBeDisabled();
  expect(writes()).toEqual([]);
  await act(async () => finish());
  expect(dialog.getByText(/避免默认版本变化影响线上服务/)).toBeInTheDocument();
  expect(mode).toHaveTextContent('锁定已发布版本');
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('V8 #15');
  mode.focus();
  await user.keyboard('{ArrowDown}');
  expect(screen.getByRole('option', { name: '跟随默认运行版本' })).toHaveAttribute('aria-disabled', 'true');
  await user.keyboard('{Escape}');
  await user.click(dialog.getByRole('switch'));
  await user.click(save);
  expect(await card.findByText('线上版本：V8 #15')).toBeInTheDocument();
  expect(writes()[0][1]?.data).toEqual({
    bindingEnabled: 1,
    versionMode: 'lock',
    primaryReleaseId: '101',
    expectedRevision: null,
  });
});

test('unpublished service follow explains first-publish draft auto-pin without publishing the Bot', async () => {
  stubApi({ botType: 'service', neverConfigured: true, releaseOptions: [], defaultRelease: null });
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  const hint =
    /从未发布.*暂可跟随.*标准编辑器首次发布工作流时.*草稿绑定已启用且仍在跟随.*自动锁定首发版本.*不会发布 Bot/;
  expect(await card.findByText(hint)).toBeInTheDocument();
  expect(writes()).toEqual([]);
  fireEvent.click(card.getByRole('switch'));
  expect(await card.findByText('已启用')).toBeInTheDocument();
  expect(writes()).toHaveLength(1);
  expect(writes()[0][1]?.data).toEqual({
    bindingEnabled: 1,
    versionMode: 'follow',
    primaryReleaseId: null,
    expectedRevision: null,
  });
  fireEvent.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByText(hint)).toBeInTheDocument();
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('跟随默认运行版本');
  expect(writes()).toHaveLength(1);
});

test('service release errors never enable a legacy follow, including on the quick toggle', async () => {
  stubApi({ botType: 'service', releaseStatus: 500 });
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(/无法读取发布版本/)).toBeInTheDocument();
  expect(card.getByRole('switch')).toBeDisabled();
  fireEvent.click(card.getByRole('switch'));
  fireEvent.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(dialog.getByRole('switch')).toBeDisabled();
  expect(dialog.queryByText(/从未发布/)).not.toBeInTheDocument();
  expect(writes()).toEqual([]);
});

test('a service legacy follow with an out-of-page default requires explicit version selection', async () => {
  stubApi({ botType: 'service' });
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(/跟随默认运行版本 · V3 #33/)).toBeInTheDocument();
  fireEvent.click(card.getByRole('switch'));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByRole('combobox', { name: '版本策略' })).toHaveTextContent('锁定已发布版本');
  expect(dialog.getByRole('combobox', { name: '锁定已发布版本' })).toHaveTextContent('请选择已发布版本');
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(writes()).toEqual([]);
});

test('service quick enable previews and pins the actual default; later toggling retains that lock', async () => {
  stubApi({ botType: 'service', neverConfigured: true, releaseOptions: published, defaultRelease: published[1] });
  renderPanel(jest.fn(), 'service');
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('启用时将锁定当前默认版本 V8 #15。')).toBeInTheDocument();
  expect(writes()).toEqual([]);
  fireEvent.click(card.getByRole('switch'));
  expect(await card.findByText('线上版本：V8 #15')).toBeInTheDocument();
  fireEvent.click(card.getByRole('switch'));
  expect(await card.findByText('已停用')).toBeInTheDocument();
  expect(writes().map(([, options]) => options?.data)).toEqual([
    { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: null },
    { bindingEnabled: 0, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: '1' },
  ]);
});
