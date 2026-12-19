/** @jest-environment jsdom */

import WorkflowBindingPanel from '@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowBindingPanel';
import { useTaskEscortWorkflowBindings } from '@/hooks/useTaskEscortWorkflowBindings';
import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

const request = jest.mocked(backendRequest);
const workflows = [
  { workflowId: 'risk/a', title: '风险处理器', packId: null, updatedAt: 1 },
  { workflowId: 'orders', title: '订单审核', packId: null, updatedAt: 2 },
];
const botId = 'bot-1';
const botOwnerId = 'owner-1';
const priorRevision = '90071992547409933';
const nextRevision = '90071992547409934';
const allowed = {
  id: 4,
  botId,
  botOwnerId,
  bindingEnabled: 1,
  versionMode: 'follow',
  primaryReleaseId: null,
  bindingRevision: priorRevision,
};
const other = { ...allowed, id: 7, botOwnerId: 'another-owner', bindingEnabled: 0 };
const risk = '/api/workflows/risk%2Fa/binding-management';
const riskPermissions = `${risk}/permissions`;
const riskConfig = `${riskPermissions}/${allowed.id}/version-config`;
const releases = [
  { releaseId: '90071992547409931', version: 8, deployNumber: 29, tagName: 'stable', isActive: false },
  { releaseId: '101', version: 8, deployNumber: 15, tagName: null, isActive: false },
];
const active = { version: 3, deployNumber: 33, tagName: 'rollback' };

function stubApi({
  orderStatus,
  failSave = false,
  neverConfigured = false,
  lockedReleaseId,
  lockUnavailable,
  bindingEnabled = 1,
  releaseOptions = releases,
  failReleases = false,
}: {
  orderStatus?: number;
  failSave?: boolean;
  neverConfigured?: boolean;
  lockedReleaseId?: string;
  lockUnavailable?: boolean;
  bindingEnabled?: 0 | 1;
  releaseOptions?: typeof releases;
  failReleases?: boolean;
} = {}) {
  let current: {
    id: number;
    botId: string;
    botOwnerId: string;
    bindingEnabled: number | null;
    versionMode: string | null;
    primaryReleaseId: string | null;
    bindingRevision: string | null;
    lockUnavailable?: boolean;
  } = neverConfigured
    ? { ...allowed, bindingEnabled: null, versionMode: null, bindingRevision: null }
    : lockedReleaseId
    ? { ...allowed, bindingEnabled, versionMode: 'lock', primaryReleaseId: lockedReleaseId, lockUnavailable }
    : allowed;
  request.mockImplementation(async (url, options) => {
    if (url === riskConfig && options?.method === 'PUT') {
      if (failSave) throw new BackendRequestError('upstream failure', { status: 500, apiPath: url });
      const { expectedRevision, ...config } = options.data as Partial<typeof current> & {
        expectedRevision: string | null;
      };
      if (expectedRevision !== current.bindingRevision) {
        throw new BackendRequestError('stale revision', { status: 409, apiPath: url });
      }
      current = {
        ...current,
        ...config,
        lockUnavailable: undefined,
        bindingRevision: String(BigInt(current.bindingRevision ?? '0') + BigInt(1)),
      };
      return { ok: true, permissionId: current.id, ...current };
    }
    if (options?.method !== 'GET') throw new Error(`Unexpected write: ${url}`);
    if (url === riskPermissions) return [other, current, { ...other, id: 13, botId: '*' }];
    if (url === '/api/workflows/orders/binding-management/permissions') {
      if (orderStatus) throw new BackendRequestError('order read failed', { status: orderStatus, apiPath: url });
      return [other, { ...allowed, id: 11, botId: 'other-bot' }, { ...allowed, id: 12, botOwnerId: 'space-1' }];
    }
    if (url === `${risk}/releases`) {
      if (failReleases) throw new BackendRequestError('release lookup failed', { status: 500, apiPath: url });
      return { workflowId: 'risk/a', versions: releaseOptions, active };
    }
    if (url === '/api/workflows/orders/binding-management/releases')
      return { workflowId: 'orders', versions: [], active: null };
    throw new Error(`Unexpected request ${url}`);
  });
  return {
    lockElsewhere: (releaseId: string) => {
      current = { ...current, versionMode: 'lock', primaryReleaseId: releaseId, bindingRevision: nextRevision };
    },
  };
}

function renderPanel(onSelectWorkflow = jest.fn()) {
  return render(
    <WorkflowBindingPanel
      workflows={workflows}
      selectedWorkflowId={null}
      botId={botId}
      botOwnerId={botOwnerId}
      onSelectWorkflow={onSelectWorkflow}
    />,
  );
}

const writes = () => request.mock.calls.filter(([, options]) => options?.method !== 'GET');

beforeEach(() => {
  request.mockReset();
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

test('renders one card per workflow with a confirmed count and leaves DAG selection independent of binding', async () => {
  stubApi();
  const onSelect = jest.fn();
  renderPanel(onSelect);
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  const orders = within(screen.getByRole('group', { name: '订单审核' }));

  expect(await screen.findByText('已启用 1 / 2 个流程')).toBeInTheDocument();
  expect(await risk.findByText('跟随默认运行版本 · V3 #33 · rollback')).toBeInTheDocument();
  expect(risk.getByRole('switch')).toBeChecked();
  expect(risk.getByText('可选发布 2 个')).toBeInTheDocument();
  expect(orders.getByRole('switch')).toBeDisabled();
  expect(orders.getByText(/ClawWeb.*为此 Bot 和 Owner 添加精确记录/)).toBeInTheDocument();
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
        data: { bindingEnabled: 1, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: priorRevision },
      }),
    ],
  ]);
  expect(request).toHaveBeenLastCalledWith(riskPermissions, expect.objectContaining({ method: 'GET' }));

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
  expect(request).toHaveBeenLastCalledWith(riskPermissions, expect.objectContaining({ method: 'GET' }));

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
  stubApi({ lockedReleaseId, failReleases: true });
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
    stubApi({ lockedReleaseId: '90071992547409933', failReleases });
    const { result } = renderHook(() => useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }));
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

test.each([
  [401, /缺少 ClawWeb 验证身份/],
  [403, /ClawWeb.*确认你的编辑权限/],
  [404, /未找到工作流或绑定接口/],
  [500, /无法读取绑定权限/],
])('shows a distinct read failure for HTTP %i and leaves the workflow inspectable', async (orderStatus, hint) => {
  stubApi({ orderStatus });
  const onSelect = jest.fn();
  renderPanel(onSelect);
  const orders = within(screen.getByRole('group', { name: '订单审核' }));
  expect(await orders.findByText(hint)).toBeInTheDocument();
  fireEvent.click(orders.getByRole('button', { name: '查看流程：订单审核' }));
  expect(onSelect).toHaveBeenCalledWith('orders');
  expect(orders.getByRole('switch')).toBeDisabled();
  expect(orders.queryByText(/添加精确记录/)).not.toBeInTheDocument();
  expect(writes()).toEqual([]);
});

test('does not report a failed write as saved and requires a refresh before retry', async () => {
  stubApi({ failSave: true });
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  const toggle = risk.getByRole('switch');
  await waitFor(() => expect(toggle).toBeEnabled());
  fireEvent.click(toggle);
  expect(await risk.findByRole('alert')).toHaveTextContent('未能确认绑定保存');
  expect(toggle).toBeChecked();
  expect(toggle).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '刷新绑定' }));
  await waitFor(() => expect(risk.queryByRole('alert')).not.toBeInTheDocument());
  await waitFor(() => expect(screen.getByRole('switch', { name: '启用绑定：风险处理器' })).toBeEnabled());
  expect(writes()).toHaveLength(1);
});

test('a stale follow switch does not overwrite a ClawWeb lock or confirm success on conflict', async () => {
  const server = stubApi();
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  const toggle = risk.getByRole('switch');
  expect(await risk.findByText(/跟随默认运行版本/)).toBeInTheDocument();
  expect(toggle).toBeChecked();

  server.lockElsewhere('101');
  fireEvent.click(toggle);
  expect(await risk.findByRole('alert')).toHaveTextContent('绑定已在别处更新，本次未保存。请刷新绑定');
  expect(toggle).toBeChecked();
  expect(toggle).toBeDisabled();
  expect(screen.getByRole('status')).toHaveTextContent('已启用 1 / 2 个流程 · 1 个待确认');
  expect(writes()).toEqual([
    [
      riskConfig,
      expect.objectContaining({
        data: { bindingEnabled: 0, versionMode: 'follow', primaryReleaseId: null, expectedRevision: priorRevision },
      }),
    ],
  ]);
  expect(request.mock.calls.filter(([path]) => path === riskPermissions)).toHaveLength(1);

  fireEvent.click(screen.getByRole('button', { name: '刷新绑定' }));
  expect(await screen.findByText('锁定 V8 #15')).toBeInTheDocument();
  const refreshed = screen.getByRole('switch', { name: '启用绑定：风险处理器' });
  expect(refreshed).toBeEnabled();
  expect(refreshed).toBeChecked();
  fireEvent.click(refreshed);
  expect(await screen.findByText('已停用')).toBeInTheDocument();
  expect(writes()[1]).toEqual([
    riskConfig,
    expect.objectContaining({
      data: { bindingEnabled: 0, versionMode: 'lock', primaryReleaseId: '101', expectedRevision: nextRevision },
    }),
  ]);
});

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

// The permissions read is authoritative even if a stale release list still contains the old ID.
test.each(['follow', 'lock'] as const)('requires an explicit %s repair for a renamed workflow lock', async (mode) => {
  stubApi({
    lockedReleaseId: releases[0].releaseId,
    lockUnavailable: true,
    failReleases: mode === 'follow',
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
  } else {
    dialog.getByRole('combobox', { name: '锁定已发布版本' }).focus();
    await user.keyboard('{ArrowDown}');
    optionTexts = screen.getAllByRole('option').map((option) => option.textContent ?? '');
    await user.keyboard('{Enter}');
  }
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
