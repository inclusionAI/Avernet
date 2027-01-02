/** @jest-environment jsdom */
import { act, renderHook, waitFor } from '@testing-library/react';
import { useBotPins } from '@/hooks/useBotPins';
import { botPinService } from '@/services/botWorkshop/botPinService';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botPinService', () => ({
  botPinService: { list: jest.fn(), set: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const list = jest.mocked(botPinService.list);
const set = jest.mocked(botPinService.set);
const errorToast = jest.mocked(toast.error);

beforeEach(() => {
  jest.clearAllMocks();
  list.mockImplementation(async (scope) => ({ scope, max_pins: 5, items: [] }));
  set.mockImplementation(async (scope, botId, pinned) => ({
    bot_id: botId,
    scope,
    pinned,
    sort_order: pinned ? 1 : null,
  }));
});

test('每个 scope 独立计数，第 6 个置顶被阻止且另一组不受影响', async () => {
  const { result } = renderHook(() =>
    useBotPins(['conversation:managed', 'conversation:team']),
  );
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));

  for (let index = 0; index < 5; index += 1) {
    await act(async () => {
      await result.current.togglePin('conversation:managed', `managed-${index}`);
    });
  }
  expect(set).toHaveBeenCalledTimes(5);

  await act(async () => {
    await result.current.togglePin('conversation:managed', 'managed-sixth');
  });
  expect(set).toHaveBeenCalledTimes(5);
  expect(errorToast).toHaveBeenCalledWith('该列表最多置顶 5 个 Bot');
  expect(result.current.isPinned('conversation:managed', 'managed-sixth')).toBe(false);

  await act(async () => {
    await result.current.togglePin('conversation:team', 'team-first');
  });
  expect(result.current.isPinned('conversation:team', 'team-first')).toBe(true);
  expect(result.current.isPinned('conversation:managed', 'team-first')).toBe(false);
});

test('后置顶的 Bot 排在最前（LIFO）', async () => {
  const { result } = renderHook(() => useBotPins(['conversation:managed']));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1));

  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b1');
  });
  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b5');
  });

  expect(result.current.pinnedIds('conversation:managed')).toEqual(['b5', 'b1']);
});

test('同一 Bot 在对话分组与管理空间各自独立置顶', async () => {
  const { result } = renderHook(() =>
    useBotPins(['conversation:managed', 'space:12']),
  );
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));

  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b1');
  });
  expect(result.current.isPinned('conversation:managed', 'b1')).toBe(true);
  expect(result.current.isPinned('space:12', 'b1')).toBe(false);

  await act(async () => {
    await result.current.togglePin('space:12', 'b1');
  });
  expect(result.current.isPinned('space:12', 'b1')).toBe(true);
});

test('身份未就绪不发读请求，身份到位后按 userId 重跑', async () => {
  const { result, rerender } = renderHook(
    ({ enabled }: { enabled: boolean }) =>
      useBotPins(['conversation:managed'], enabled, enabled ? 'u-1' : ''),
    { initialProps: { enabled: false } },
  );

  expect(list).not.toHaveBeenCalled();
  expect(result.current.ready).toBe(false);
  expect(result.current.settled).toBe(false);

  rerender({ enabled: true });

  await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.settled).toBe(true);
  expect(result.current.error).toBeNull();
});

test('读失败不当作空列表，retry 后可恢复真实列表', async () => {
  list.mockImplementation(async (scope) => ({
    scope,
    max_pins: 5,
    items: [{ bot_id: 'b1', scope, sort_order: 1 }],
  }));
  const { result } = renderHook(() => useBotPins(['conversation:managed'], true, 'u-1'));
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.isPinned('conversation:managed', 'b1')).toBe(true);

  // A 422 (identity/token not ready) must not be mistaken for "no pins".
  list.mockRejectedValueOnce(Object.assign(new Error('identity not ready'), { status: 422 }));
  await act(async () => {
    result.current.retry();
  });
  await waitFor(() => expect(result.current.settled).toBe(true));
  expect(result.current.ready).toBe(false);
  expect(result.current.error).not.toBeNull();
  expect(result.current.isPinned('conversation:managed', 'b1')).toBe(true);

  await act(async () => {
    result.current.retry();
  });
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.error).toBeNull();
  expect(result.current.isPinned('conversation:managed', 'b1')).toBe(true);
});

test('HTTP 409 maps to the list-full toast even when the message has no hint', async () => {
  const { result } = renderHook(() => useBotPins(['conversation:managed']));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1));

  set.mockRejectedValueOnce(Object.assign(new Error('conflict'), { status: 409 }));
  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b1');
  });

  expect(result.current.isPinned('conversation:managed', 'b1')).toBe(false);
  expect(errorToast).toHaveBeenCalledWith('该列表最多置顶 5 个 Bot');
});

test('取消置顶失败只回滚该 Bot，不清空同组其它置顶', async () => {
  const { result } = renderHook(() => useBotPins(['conversation:managed']));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1));

  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b1');
  });
  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b2');
  });
  expect(result.current.pinnedIds('conversation:managed')).toEqual(['b2', 'b1']);

  set.mockRejectedValueOnce(new Error('network'));
  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b2');
  });

  expect(result.current.pinnedIds('conversation:managed')).toEqual(['b2', 'b1']);
  expect(errorToast).toHaveBeenCalledWith('取消置顶失败，请稍后重试');
});
