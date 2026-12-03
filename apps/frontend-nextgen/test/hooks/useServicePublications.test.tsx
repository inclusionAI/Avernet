/** @jest-environment jsdom */
import type { ServicePublication } from '@/domain/botEditor';
import { useServicePublications } from '@/hooks/useServicePublications';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    listLifecycle: jest.fn(), advanceLifecycle: jest.fn(), restartLifecycle: jest.fn(),
    cancelStaging: jest.fn(), offlineLifecycle: jest.fn(), retryLifecycle: jest.fn(),
    upgradeLifecycle: jest.fn(), deleteLifecycleDraft: jest.fn(),
  },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

beforeEach(() => {
  jest.clearAllMocks();
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([]);
});

test('发布查询及所有操作始终透传 Bot owner，切换 owner 后重新查询', async () => {
  const { result, rerender } = renderHook(({ owner }) => useServicePublications('bot-1', owner), {
    initialProps: { owner: 'owner-1' },
  });
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(botEditorService.listLifecycle).toHaveBeenCalledWith('bot-1', 'owner-1');
  await act(async () => {
    await result.current.advance('prestable');
    await result.current.restart('online');
    await result.current.cancel();
    await result.current.offline();
    await result.current.retry();
    await result.current.upgrade(17);
    await result.current.deleteDraft();
  });
  expect(botEditorService.advanceLifecycle).toHaveBeenCalledWith('bot-1', 'prestable', 'owner-1');
  expect(botEditorService.restartLifecycle).toHaveBeenCalledWith('bot-1', 'online', 'owner-1');
  expect(botEditorService.upgradeLifecycle).toHaveBeenCalledWith('bot-1', 17, 'owner-1');
  for (const method of ['cancelStaging', 'offlineLifecycle', 'retryLifecycle', 'deleteLifecycleDraft'] as const) {
    expect(botEditorService[method]).toHaveBeenCalledWith('bot-1', 'owner-1');
  }
  rerender({ owner: 'owner-2' });
  await waitFor(() => expect(botEditorService.listLifecycle).toHaveBeenLastCalledWith('bot-1', 'owner-2'));
});

/** 终态失败记录的 status 停留在 'deploying'（add-servicebot-failed-reset-draft），
 *  只看 status 会把失败详情抽屉拖进 5s 轮询。 */
const failedDeployingItem: ServicePublication = {
  publicationId: 17,
  cardId: 'service:bot-1:17',
  version: 2,
  status: 'deploying',
  internalStatus: 'failed',
  availableActions: ['retry'],
  deployment: { action: 'publish', target: 'online', status: 'failed', errorMessage: 'boom', finishedAt: '' },
  createdAt: '',
  updatedAt: '',
};

test('终态失败记录不触发 5s 轮询', async () => {
  const load = botEditorService.listLifecycle as jest.Mock;
  load.mockResolvedValue([failedDeployingItem]);
  // fake timers 须在 render 前启用，否则初始 effect 挂的是真 interval，替换后不可推进。
  jest.useFakeTimers();
  try {
    const { result } = renderHook(() => useServicePublications('bot-1'));
    await act(async () => {});
    expect(result.current.items).toHaveLength(1);
    await act(async () => {
      jest.advanceTimersByTime(15000);
    });
  } finally {
    jest.useRealTimers();
  }
  expect(load).toHaveBeenCalledTimes(1);
});

test('仍在部署中的记录保持 5s 轮询', async () => {
  const load = botEditorService.listLifecycle as jest.Mock;
  load.mockResolvedValue([{ ...failedDeployingItem, internalStatus: 'deploying', deployment: undefined }]);
  jest.useFakeTimers();
  try {
    const { result } = renderHook(() => useServicePublications('bot-1'));
    await act(async () => {});
    expect(result.current.items).toHaveLength(1);
    await act(async () => {
      jest.advanceTimersByTime(11000);
    });
  } finally {
    jest.useRealTimers();
  }
  expect(load).toHaveBeenCalledTimes(3); // 初始 1 次 + 5s/10s 各 1 次轮询
});
