/** @jest-environment jsdom */

import { useTaskEscortWorkflowBindings } from '@/hooks/useTaskEscortWorkflowBindings';
import { AceLoginRedirectError, BackendRequestError } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import {
  allowed,
  botId,
  botOwnerId,
  nextRevision,
  priorRevision,
  renderPanel,
  request,
  resetBindingApi,
  risk,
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

test.each([
  [401, /缺少 ClawWeb 验证身份/],
  [403, /核对你的 Bot 访问权限和工作流执行授权/],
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
  expect(orders.queryByText(/没有此工作流的精确执行授权/)).not.toBeInTheDocument();
  expect(writes()).toEqual([]);
});

test.each([
  [400, /绑定配置被拒绝/],
  [403, /无权修改此绑定.*Bot 管理权限/],
  [500, /未能确认绑定保存/],
])('does not report HTTP %i as saved and requires a refresh before retry', async (saveStatus, hint) => {
  stubApi({ saveStatus });
  renderPanel();
  const risk = within(screen.getByRole('group', { name: '风险处理器' }));
  const toggle = risk.getByRole('switch');
  await waitFor(() => expect(toggle).toBeEnabled());
  fireEvent.click(toggle);
  expect(await risk.findByRole('alert')).toHaveTextContent(hint);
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

test.each([
  [401, /缺少 ClawWeb 验证身份/],
  [403, /核对你的 Bot 访问权限/],
  [404, /未找到工作流或绑定接口/],
])('release access failure HTTP %i blocks even a retained lock', async (releaseStatus, hint) => {
  stubApi({ lockedReleaseId: '101', releaseStatus });
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText(hint)).toBeInTheDocument();
  expect(card.getByRole('switch')).toBeDisabled();
  expect(writes()).toEqual([]);
});

const apiPath = `${risk}/releases`;
const inviteGate = { code: 40300, data: { error_code: 'invite_code_required' } };

test.each([
  ['login redirect', new AceLoginRedirectError(), /缺少 ClawWeb 验证身份/],
  [
    'invite gate on HTTP 200',
    new BackendRequestError('gate', { apiPath, status: 200, data: inviteGate }),
    /Bot 访问权限/,
  ],
  ['invite gate without HTTP status', new BackendRequestError('gate', { apiPath, data: inviteGate }), /Bot 访问权限/],
] as const)('a release %s also denies retained-lock saves at the hook boundary', async (_, error, hint) => {
  request
    .mockResolvedValueOnce([{ ...allowed, versionMode: 'lock', primaryReleaseId: '101' }])
    .mockRejectedValueOnce(error);
  const { result } = renderHook(() =>
    useTaskEscortWorkflowBindings(['risk/a'], { botId, botOwnerId }, 'non-service', true),
  );
  await waitFor(() =>
    expect(result.current.values?.get('risk/a')?.releases).toMatchObject({
      kind: 'error',
      accessDenied: true,
      message: expect.stringMatching(hint),
    }),
  );
  await expect(
    result.current.save('risk/a', { bindingEnabled: 0, versionMode: 'lock', primaryReleaseId: '101' }),
  ).resolves.toBe(false);
  expect(writes()).toEqual([]);
});

test('a late release 403 shows the saved switch instead of an edit made while loading', async () => {
  let finish!: () => void;
  const releaseGate = new Promise<void>((resolve) => {
    finish = resolve;
  });
  stubApi({ releaseGate, releaseStatus: 403 });
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('已启用')).toBeInTheDocument();
  fireEvent.click(card.getByRole('button', { name: '绑定态' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('switch'));
  expect(dialog.getByRole('switch')).not.toBeChecked();
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeEnabled();
  await act(async () => finish());
  expect(dialog.getByText(/只读模式/)).toBeInTheDocument();
  expect(dialog.getByRole('switch')).toBeDisabled();
  expect(dialog.getByRole('switch')).toBeChecked();
  expect(dialog.getByRole('button', { name: '保存绑定' })).toBeDisabled();
  expect(writes()).toEqual([]);
});

test.each([
  ['changed Bot type', { botType: 'service' }],
  ['missing authority', { canManageBinding: undefined }],
  ['changed owner', { botOwnerId: 'other' }],
  ['stale revision', { bindingRevision: priorRevision }],
])('does not confirm a save with %s on read-back', async (_, changed) => {
  stubApi();
  renderPanel();
  const card = within(screen.getByRole('group', { name: '风险处理器' }));
  expect(await card.findByText('可选发布 2 个')).toBeInTheDocument();
  request
    .mockResolvedValueOnce({ ok: true, permissionId: allowed.id, bindingRevision: nextRevision })
    .mockResolvedValueOnce([{ ...allowed, bindingEnabled: 0, bindingRevision: nextRevision, ...changed }]);
  fireEvent.click(card.getByRole('switch'));
  expect(await card.findByRole('alert')).toHaveTextContent('未能确认绑定保存');
  expect(card.getByRole('switch')).toBeChecked();
  expect(card.getByRole('switch')).toBeDisabled();
  expect(writes()).toHaveLength(1);
});
