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
  expect(result.current.pinnedIds('conversation:managed')).toEqual(['b1', 'b2']);

  set.mockRejectedValueOnce(new Error('network'));
  await act(async () => {
    await result.current.togglePin('conversation:managed', 'b2');
  });

  expect(result.current.pinnedIds('conversation:managed')).toEqual(['b1', 'b2']);
  expect(errorToast).toHaveBeenCalledWith('取消置顶失败，请稍后重试');
});
