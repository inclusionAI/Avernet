/** @jest-environment jsdom */
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ConversationBotView } from '@/domain/conversation/types';
import { useCallerConversationRuntime } from '@/pages/Workspace/Chat/hooks/useCallerConversationRuntime';
import { callerConversationRuntimeService } from '@/services/workspace/callerConversationRuntimeService';
import { useConversationStore } from '@/stores/conversationStore';

jest.mock('@/services/workspace/callerConversationRuntimeService', () => ({
  callerConversationRuntimeService: { observe: jest.fn(), recover: jest.fn() },
}));

const observe = jest.mocked(callerConversationRuntimeService.observe);
const recover = jest.mocked(callerConversationRuntimeService.recover);
function view(id: string, overrides: Partial<ConversationBotView['bot']> = {}): ConversationBotView {
  return { section: 'friend', bot: {
    botId: id, realBotId: id, ownerId: 'owner', displayName: id, online: true, chatable: true,
    botType: 'service', engine: 'openclaw', callType: 'caller', ...overrides,
  } };
}
function directory(...views: ConversationBotView[]) {
  return new Map(views.map((item) => [item.bot.botId, item]));
}

beforeEach(() => {
  jest.clearAllMocks();
  useConversationStore.getState().reset();
});

it('observes only eligible Caller Bots and distinguishes absent from unhealthy instances', async () => {
  const first = view('first');
  const broken = view('broken');
  observe.mockImplementation(async (bot) => ({ data: {
    exists: bot.botId === 'broken', alive: false, preparing: false,
  } }));
  const bots = directory(first, broken, view('owner', { callType: 'owner' }),
    view('offline', { status: 'OFFLINE' }), view('teclaw', { engine: 'teclaw' }));
  const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
  await waitFor(() => expect(result.current.state('broken')).toBe('abnormal'));
  expect(result.current.state('first')).toBe('unprovisioned');
  expect(observe).toHaveBeenCalledTimes(2);
  expect(result.current.state('owner')).toBeUndefined();
});

it('retains preparation across Bot selection and does not show guidance on later creates', async () => {
  observe.mockResolvedValue({ data: { exists: false, alive: false, preparing: false } });
  const bot = view('first');
  const bots = directory(bot, view('second'));
  const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
  await waitFor(() => expect(result.current.state('first')).toBe('unprovisioned'));
  act(() => { expect(result.current.beginCreate(bot)).toBe(true); });
  expect(result.current.state('first')).toBe('preparing');
  expect(useConversationStore.getState().selectedBotId).toBe('first');
  act(() => result.current.open(bots.get('second')!));
  expect(result.current.state('first')).toBe('preparing');
  act(() => result.current.finishCreate(bot, true));
  expect(result.current.state('first')).toBe('ready');
  expect(useConversationStore.getState().selectedBotId).toBe('second');
  act(() => { expect(result.current.beginCreate(bot)).toBe(true); });
  expect(result.current.state('first')).toBe('ready');
});

it('recovers only the selected unhealthy Caller and clears its warning on server readiness', async () => {
  observe.mockResolvedValue({ data: { exists: true, alive: false, preparing: false } });
  recover.mockResolvedValue({ data: { ready: true } });
  const bot = view('broken');
  const bots = directory(bot);
  const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
  await waitFor(() => expect(result.current.state('broken')).toBe('abnormal'));
  await act(async () => { await result.current.restart(bot); });
  expect(recover).toHaveBeenCalledTimes(1);
  expect(recover).toHaveBeenCalledWith(bot.bot, 'user', false, expect.any(AbortSignal));
  expect(result.current.state('broken')).toBe('recovered');
});

it('does not mark a failed health request abnormal', async () => {
  observe.mockRejectedValue(new Error('unavailable'));
  const bots = directory(view('unknown'));
  const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
  await waitFor(() => expect(observe).toHaveBeenCalledTimes(1));
  expect(result.current.state('unknown')).toBeUndefined();
});

it('bounds background observations across independently arriving directory groups', async () => {
  const completions: Array<(value: { data: { exists: boolean; alive: boolean; preparing: boolean } }) => void> = [];
  observe.mockImplementation(() => new Promise((resolve) => {
    completions.push(resolve);
  }));
  const initial = directory(view('a'), view('b'));
  const { rerender } = renderHook(({ bots }) => useCallerConversationRuntime('user', bots), {
    initialProps: { bots: initial },
  });
  await waitFor(() => expect(observe).toHaveBeenCalledTimes(2));
  rerender({ bots: directory(view('a'), view('b'), view('c'), view('d')) });
  expect(observe).toHaveBeenCalledTimes(2);
  await act(async () => { completions[0]({ data: { exists: false, alive: false, preparing: false } }); });
  expect(observe).toHaveBeenCalledTimes(3);
});

it('uses generic creation feedback until the server confirms Caller preparation', () => {
  observe.mockImplementation(() => new Promise(() => {}));
  const bot = view('unknown');
  const bots = directory(bot);
  const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
  act(() => { result.current.beginCreate(bot); });
  expect(result.current.state('unknown')).toBe('creating');
  act(() => result.current.preparing('unknown'));
  expect(result.current.state('unknown')).toBe('preparing');
});

it('reconciles a pending recovery without sending a second restart', async () => {
  jest.useFakeTimers();
  try {
    observe.mockResolvedValue({ data: { exists: true, alive: false, preparing: false } });
    recover.mockResolvedValueOnce({ data: { ready: false } }).mockResolvedValueOnce({ data: { ready: true } });
    const bot = view('broken');
    const bots = directory(bot);
    const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
    await act(async () => {});
    let recovery: Promise<void> | undefined;
    await act(async () => { recovery = result.current.restart(bot); });
    expect(result.current.state('broken')).toBe('restarting');
    await act(async () => { jest.advanceTimersByTime(3000); await recovery; });
    expect(recover.mock.calls.map((call) => call[2])).toEqual([false, true]);
    expect(result.current.state('broken')).toBe('recovered');
  } finally {
    jest.useRealTimers();
  }
});

it('retries an unaccepted restart before switching to progress polling', async () => {
  jest.useFakeTimers();
  try {
    observe.mockResolvedValue({ data: { exists: true, alive: false, preparing: false } });
    recover
      .mockResolvedValueOnce({ data: { ready: false, retrySubmission: true } })
      .mockResolvedValueOnce({ data: { ready: false } })
      .mockResolvedValueOnce({ data: { ready: true } });
    const bot = view('broken');
    const bots = directory(bot);
    const { result } = renderHook(() => useCallerConversationRuntime('user', bots));
    await act(async () => {});
    let recovery: Promise<void> | undefined;
    await act(async () => { recovery = result.current.restart(bot); });
    await act(async () => { jest.advanceTimersByTime(3000); });
    expect(recover.mock.calls.map((call) => call[2])).toEqual([false, false]);
    await act(async () => { jest.advanceTimersByTime(3000); await recovery; });
    expect(recover.mock.calls.map((call) => call[2])).toEqual([false, false, true]);
    expect(result.current.state('broken')).toBe('recovered');
  } finally {
    jest.useRealTimers();
  }
});
