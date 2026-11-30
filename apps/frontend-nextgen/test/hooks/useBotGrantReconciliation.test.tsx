/** @jest-environment jsdom */
import { defaultCapabilities, extendCapabilities } from '@/capabilities';
import { useBotGrantReconciliation } from '@/hooks/useBotGrantReconciliation';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import { reconcileOwnedBotGrants } from '@/services/collaboration/botGrantReconciliationService';
import { renderHook, waitFor } from '@testing-library/react';

jest.mock('@/hooks/useHumanIdentity', () => ({ useHumanIdentity: jest.fn() }));
jest.mock('@/services/collaboration/botGrantReconciliationService', () => ({
  reconcileOwnedBotGrants: jest.fn(),
}));

const identity = jest.mocked(useHumanIdentity);
const reconcile = jest.mocked(reconcileOwnedBotGrants);

test('reconciles once per ready Human identity without blocking rendering', async () => {
  identity.mockReturnValue({
    status: 'ready',
    identity: { userId: 'u-1', displayName: 'User 1', online: true },
  });

  const { rerender } = renderHook(() => useBotGrantReconciliation());
  await waitFor(() => expect(reconcile).toHaveBeenCalledTimes(1));
  expect(reconcile).toHaveBeenLastCalledWith();

  rerender();
  expect(reconcile).toHaveBeenCalledTimes(1);

  identity.mockReturnValue({
    status: 'ready',
    identity: { userId: 'u-2', displayName: 'User 2', online: true },
  });
  rerender();
  await waitFor(() => expect(reconcile).toHaveBeenCalledTimes(2));
});

test('capability 关闭（collab）：身份就绪也不发补偿请求', async () => {
  extendCapabilities({
    getBotGrantReconciliationEnabled: () => ({ status: 'available', value: false }),
  });
  try {
    identity.mockReturnValue({
      status: 'ready',
      identity: { userId: 'u-collab-off', displayName: 'Collab User', online: true },
    });
    renderHook(() => useBotGrantReconciliation());
    // effect 已同步执行；关掉后不应触碰补偿入口（次数停留在上例 2 次）。
    await Promise.resolve();
    expect(reconcile).toHaveBeenCalledTimes(2);
  } finally {
    extendCapabilities(defaultCapabilities);
  }
});
