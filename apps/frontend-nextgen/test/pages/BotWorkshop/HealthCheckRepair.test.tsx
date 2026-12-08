/** @jest-environment jsdom */
import BotHealthCheckPage from '@/pages/BotWorkshop/HealthCheck';
import { backendRequest } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

jest.mock('@umijs/max', () => ({
  useLocation: () => ({ search: '?id=bot-1' }),
  history: { push: jest.fn() },
}));

jest.mock('@/hooks/useBotWorkshopEditorIdentity', () => ({
  useBotWorkshopRequestIdentity: () => ({ ready: true, loading: false, error: undefined, userId: 'u1' }),
}));

jest.mock('@/hooks/useBotWorkshopDetail', () => ({
  useBotWorkshopDetail: () => ({
    bot: {
      id: 'bot-1',
      name: '测试 Bot',
      runtime: { engine: 'openclaw', visibleInOpenCore: true },
      deployment: 'cloud',
      harnessContext: { entityType: 'staff', entityId: 'owner', botPublishId: '19' },
      ownerId: 'owner',
      serviceMode: 'service',
      lifecycle: 'running',
    },
    loading: false,
    error: undefined,
    capability: {
      dimensions: ['configuration'],
      showRadar: false,
      showLogDetails: false,
      showRawSnapshot: false,
    },
  }),
}));

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));

it('在健康检查页预览、确认应用并刷新为已修复', async () => {
  const report = (isApplied: boolean) => ({
    data: {
      bot_id: 'bot-1',
      entity_id: 'owner',
      items: [
        {
          scan_dim: 'full:L1',
          status: 'completed',
          patches: [{ patch_id: 17, name: 'TOOLS.md 修复补丁', is_applied: isApplied }],
        },
      ],
    },
  });
  const history = { data: { bot_id: 'bot-1', entity_id: 'owner', items: [] } };
  const request = jest.mocked(backendRequest);
  request.mockReset();
  request
    .mockResolvedValueOnce(report(false))
    .mockResolvedValueOnce(history)
    .mockResolvedValueOnce({ data: { success: true, operations: [{ target: 'TOOLS.md', diff: '+修复内容' }] } })
    .mockResolvedValueOnce({ data: { status: 'draft', publication_id: 20 } })
    .mockResolvedValueOnce({ data: { success: false, err_msg: '草稿写入失败' } })
    .mockResolvedValueOnce({ data: { success: true } })
    .mockResolvedValueOnce(report(true))
    .mockResolvedValueOnce(history);
  render(<BotHealthCheckPage />);

  expect(screen.getByLabelText('返回 Bot 管理')).toBeInTheDocument();
  expect(screen.getByText('测试 Bot')).toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button', { name: '一键修复' }));
  expect(await screen.findByText('+修复内容')).toBeVisible();
  expect(screen.getByText(/确认后将创建升级草稿/)).toBeVisible();
  expect(request).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByRole('button', { name: '应用修复' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('草稿写入失败');
  fireEvent.click(screen.getByRole('button', { name: '应用修复' }));
  expect(await screen.findByText('已修复')).toBeVisible();
  expect(screen.queryByRole('button', { name: '一键修复' })).not.toBeInTheDocument();
  expect(request.mock.calls[3][0]).toBe('/openapi/v1/bots/bot-1/lifecycle/19/upgrade');
  expect(request.mock.calls[4][1]?.data).toEqual({
    entity_type: 'staff',
    entity_id: 'owner',
    patch_id_list: [17],
    bot_publish_id: '20',
  });
  expect(request.mock.calls[5]).toEqual(request.mock.calls[4]);
  expect(request.mock.calls.map(([url]) => url.split('/').pop())).toEqual([
    'dim-report',
    'dim-history',
    'preview',
    'upgrade',
    'apply',
    'apply',
    'dim-report',
    'dim-history',
  ]);
});

it('查看已修复补丁时只加载所选记录，关闭后可以查看另一条', async () => {
  const request = jest.mocked(backendRequest);
  request.mockReset();
  const patches = [
    { patch_id: 17, name: 'TOOLS.md 修复补丁', is_applied: true },
    { patch_id: 23, name: 'AGENTS.md 修复补丁', is_applied: true },
  ];
  request
    .mockResolvedValueOnce({
      data: { bot_id: 'bot-1', entity_id: 'owner', items: [{ scan_dim: 'full:L1', status: 'completed', patches }] },
    })
    .mockResolvedValueOnce({ data: { items: [] } });
  render(<BotHealthCheckPage />);
  const buttons = await screen.findAllByRole('button', { name: '查看修复记录' });
  for (const [index, patch] of patches.entries()) {
    const diff = '+修改 ' + patch.name;
    request.mockResolvedValueOnce({ data: { success: true, operations: [{ target: patch.name, diff }] } });
    fireEvent.click(buttons[index]);
    expect(await screen.findByRole('dialog', { name: '修复记录：' + patch.name })).toBeVisible();
    expect(await screen.findByText(diff)).toBeVisible();
    expect(screen.queryByRole('button', { name: '应用修复' })).not.toBeInTheDocument();
    expect(screen.queryByText(/确认后将创建升级草稿/)).not.toBeInTheDocument();
    expect(request).toHaveBeenLastCalledWith(
      '/openapi/v1/bots/bot-1/harness/preview',
      expect.objectContaining({
        data: expect.objectContaining({ patch_id_list: [patch.patch_id] }),
      }),
    );
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  }
  request.mockRejectedValueOnce(new Error('读取补丁失败'));
  fireEvent.click(buttons[0]);
  expect(await screen.findByRole('alert')).toHaveTextContent('读取补丁失败');
  expect(screen.queryByRole('button', { name: '应用修复' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '关闭' }));
  expect(request.mock.calls.slice(2).map(([url]) => url.split('/').pop())).toEqual(['preview', 'preview', 'preview']);
});
