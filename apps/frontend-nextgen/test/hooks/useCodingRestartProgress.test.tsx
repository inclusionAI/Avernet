/** @jest-environment jsdom */
import { useCodingRestartProgress } from '@/hooks/useCodingRestartProgress';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { withRestartResponse } from '@/services/botWorkshop/botRestartTracking';
import { refreshCodingRestartProgress } from '@/services/botWorkshop/codingRestartProgress';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { act, renderHook } from '@testing-library/react';
jest.mock('@/services/botWorkshop/codingRestartProgress', () => ({ refreshCodingRestartProgress: jest.fn() }));
const refresh = jest.mocked(refreshCodingRestartProgress);
function pending(operationId = 'op-1') {
  return withRestartResponse(
    mapBotDto({ bot_id: 'bot-1', owner_entity_id: 'owner-1', active_engine: 'aicoding', status: 'ACTIVE' }).item,
    { ext: { aicoding: { restart: { operation_id: operationId, status: 'RUNNING' } } } },
  );
}
beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  sessionStorage.clear();
  useBotWorkshopStore.getState().reset();
});
afterEach(() => {
  jest.useRealTimers();
});
it('only polls tracked targets, does not overlap requests, aborts on leave and ignores late responses', async () => {
  const bot = pending();
  let finish!: (value: typeof bot) => void;
  refresh.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  useBotWorkshopStore.setState({ items: [bot] });
  const { unmount } = renderHook(() => useCodingRestartProgress([bot], 'caller-1', true));
  expect(refresh).toHaveBeenCalledTimes(1);
  await act(async () => {
    jest.advanceTimersByTime(15_000);
  });
  expect(refresh).toHaveBeenCalledTimes(1);
  const signal = refresh.mock.calls[0][2];
  unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => {
    finish({ ...bot, pendingRestart: undefined });
  });
  expect(useBotWorkshopStore.getState().items[0].pendingRestart).toBeDefined();
});
it('does not overwrite a newer operation with the preceding request response', async () => {
  const bot = pending();
  let finish!: (value: typeof bot) => void;
  refresh.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  useBotWorkshopStore.setState({ items: [bot] });
  const { unmount } = renderHook(() => useCodingRestartProgress([bot], 'caller-1', true));
  useBotWorkshopStore.setState({ items: [pending('op-new')] });
  await act(async () => {
    finish({ ...bot, pendingRestart: undefined });
  });
  expect(useBotWorkshopStore.getState().items[0].pendingRestart?.operationId).toBe('op-new');
  unmount();
});
it('does not request when identity is unavailable or no operation is tracked', () => {
  const bot = pending();
  const { rerender, unmount } = renderHook(
    ({ user, enabled, items }) => useCodingRestartProgress(items, user, enabled),
    { initialProps: { user: '', enabled: false, items: [bot] } },
  );
  rerender({ user: 'caller-1', enabled: true, items: [] });
  expect(refresh).not.toHaveBeenCalled();
  unmount();
});

it('pauses hidden-page polling and immediately observes again when visible', async () => {
  const visible = jest.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const bot = pending();
  refresh.mockResolvedValue(bot);
  useBotWorkshopStore.setState({ items: [bot] });
  const { unmount } = renderHook(() => useCodingRestartProgress([bot], 'caller-1', true));
  expect(refresh).not.toHaveBeenCalled();
  visible.mockReturnValue('visible');
  await act(async () => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
  expect(refresh).toHaveBeenCalledTimes(1);
  visible.mockReturnValue('hidden');
  await act(async () => {
    document.dispatchEvent(new Event('visibilitychange'));
    jest.advanceTimersByTime(15_000);
  });
  expect(refresh).toHaveBeenCalledTimes(1);
  unmount();
  visible.mockRestore();
});
