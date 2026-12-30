/** @jest-environment jsdom */

import type { BotCapabilitySet, BotEditorCliState } from '@/domain/botEditor';
import { useBotWorkshopClis } from '@/hooks/useBotWorkshopClis';
import { AceLoginRedirectError, BackendRequestError } from '@/services/backendApi/httpClient';
import {
  botWorkshopCliService,
  CliEngineOutdatedError,
} from '@/services/botWorkshop/botWorkshopCliService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botWorkshopCliService', () => {
  const actual = jest.requireActual('@/services/botWorkshop/botWorkshopCliService');
  return {
    ...actual,
    botWorkshopCliService: {
      ...actual.botWorkshopCliService,
      listMembers: jest.fn(),
      listStates: jest.fn(),
      setMembership: jest.fn(),
      retry: jest.fn(),
      updateCallType: jest.fn(),
    },
  };
});

const listMembersMock = botWorkshopCliService.listMembers as jest.Mock;
const listStatesMock = botWorkshopCliService.listStates as jest.Mock;

const EMPTY_SETS: BotCapabilitySet[] = [];

function cliState(status: BotEditorCliState['status']): BotEditorCliState {
  return {
    code: 'example-cli',
    name: 'Example CLI',
    identity: 'owner',
    isDefault: false,
    desired: true,
    installed: status === 'succeeded',
    legacyRuntime: false,
    status,
  };
}

function setVisibilityState(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    value: state,
  });
  document.dispatchEvent(new Event('visibilitychange'));
}

async function flushMicrotasks() {
  await Promise.resolve();
  await Promise.resolve();
}

describe('useBotWorkshopClis polling resilience', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    listMembersMock.mockResolvedValue([]);
    setVisibilityState('visible');
  });

  afterEach(() => {
    setVisibilityState('visible');
    jest.useRealTimers();
  });

  test('瞬时错误按 2s→4s→8s→16s→30s 指数退避重试，成功后重置连续失败计数与退避间隔', async () => {
    const transient = new BackendRequestError('gateway timeout', {
      status: 504,
      apiPath: '/openapi/v1/bots/bot-1/clis',
    });
    listStatesMock
      .mockResolvedValueOnce([cliState('pending')])
      .mockRejectedValueOnce(transient) // failure #1 -> backoff 2s
      .mockRejectedValueOnce(transient) // failure #2 -> backoff 4s
      .mockRejectedValueOnce(transient) // failure #3 -> backoff 8s
      .mockRejectedValueOnce(transient) // failure #4 -> backoff 16s
      .mockRejectedValueOnce(transient) // failure #5 -> backoff 30s
      .mockRejectedValueOnce(transient) // failure #6 -> capped 30s
      .mockResolvedValueOnce([cliState('running')]) // success -> reset backoff & failure count
      .mockRejectedValueOnce(transient) // failure #1 after reset -> backoff 2s again
      .mockResolvedValueOnce([cliState('succeeded')]);

    const { result } = renderHook(() => useBotWorkshopClis('bot-1', 'owner-1', EMPTY_SETS, false));
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);
    expect(result.current.stateError).toBeNull();

    // Normal poll at 2s -> failure #1
    await act(async () => {
      jest.advanceTimersByTime(1_999);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);
    await act(async () => {
      jest.advanceTimersByTime(1);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);
    expect(result.current.stateError).toBeNull();

    // Exponential backoff sequence: 2s, 4s, 8s, 16s, 30s, 30s
    const expectedDelays = [2_000, 4_000, 8_000, 16_000, 30_000, 30_000];
    let expectedCalls = 2;
    for (const delay of expectedDelays) {
      await act(async () => {
        jest.advanceTimersByTime(delay - 1);
        await flushMicrotasks();
      });
      expect(listStatesMock).toHaveBeenCalledTimes(expectedCalls);
      await act(async () => {
        jest.advanceTimersByTime(1);
        await flushMicrotasks();
      });
      expectedCalls += 1;
      expect(listStatesMock).toHaveBeenCalledTimes(expectedCalls);
      expect(result.current.stateError).toBeNull();
    }

    // Call #8 succeeded with 'running' -> next poll is back to 2s, and subsequent failure backs off at 2s
    expect(result.current.states[0].status).toBe('running');
    await act(async () => {
      jest.advanceTimersByTime(2_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(9); // failure #1 after reset

    await act(async () => {
      jest.advanceTimersByTime(1_999);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(9);
    await act(async () => {
      jest.advanceTimersByTime(1);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(10); // succeeded!
    expect(result.current.states[0].status).toBe('succeeded');
    expect(result.current.stateError).toBeNull();

    // No further polling after terminal state
    await act(async () => {
      jest.advanceTimersByTime(60_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(10);
  });

  test('连续失败 10 次后停止轮询并进入可手动重载状态，reload 可恢复', async () => {
    const transient = new Error('temporary network error');
    listStatesMock.mockResolvedValueOnce([cliState('running')]);
    for (let i = 0; i < 10; i += 1) {
      listStatesMock.mockRejectedValueOnce(transient);
    }
    listStatesMock.mockResolvedValueOnce([cliState('succeeded')]);

    const { result } = renderHook(() => useBotWorkshopClis('bot-1', 'owner-1', EMPTY_SETS, false));
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);

    // First 9 failures keep polling without entering poll_exhausted
    const retryDelays = [2_000, 2_000, 4_000, 8_000, 16_000, 30_000, 30_000, 30_000, 30_000];
    for (const delay of retryDelays) {
      await act(async () => {
        jest.advanceTimersByTime(delay);
        await flushMicrotasks();
      });
      expect(result.current.stateError).toBeNull();
    }
    // 10th consecutive failure stops polling and surfaces poll_exhausted
    await act(async () => {
      jest.advanceTimersByTime(30_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(11);
    expect(result.current.stateError).toBe('poll_exhausted');

    // Polling has stopped completely
    await act(async () => {
      jest.advanceTimersByTime(120_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(11);

    // Manual reload recovers cleanly
    await act(async () => {
      result.current.reload();
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(12);
    expect(result.current.stateError).toBeNull();
    expect(result.current.states[0].status).toBe('succeeded');
  });

  test.each([
    ['AceLoginRedirectError', new AceLoginRedirectError('https://login.example.com'), 'load_failed'],
    ['CliEngineOutdatedError', new CliEngineOutdatedError(), 'engine_outdated'],
    ['HTTP 401', new BackendRequestError('unauthorized', { status: 401, apiPath: '/clis' }), 'load_failed'],
    ['HTTP 403', new BackendRequestError('forbidden', { status: 403, apiPath: '/clis' }), 'load_failed'],
    ['HTTP 404', new BackendRequestError('not found', { status: 404, apiPath: '/clis' }), 'load_failed'],
    ['silent error', new BackendRequestError('silent', { status: 500, apiPath: '/clis', silent: true }), 'load_failed'],
  ] as const)('在途轮询遇到 %s 时立即停止轮询', async (_label, fatalError, expectedStateError) => {
    listStatesMock
      .mockResolvedValueOnce([cliState('running')])
      .mockRejectedValueOnce(fatalError);

    const { result } = renderHook(() => useBotWorkshopClis('bot-1', 'owner-1', EMPTY_SETS, false));
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      jest.advanceTimersByTime(2_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);
    expect(result.current.stateError).toBe(expectedStateError);

    await act(async () => {
      jest.advanceTimersByTime(60_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);
  });

  test('页面不可见时暂停轮询，恢复可见且仍在途时立即恢复轮询', async () => {
    listStatesMock
      .mockResolvedValueOnce([cliState('running')])
      .mockResolvedValueOnce([cliState('running')])
      .mockResolvedValueOnce([cliState('succeeded')]);

    const { result } = renderHook(() => useBotWorkshopClis('bot-1', 'owner-1', EMPTY_SETS, false));
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);

    // Hide tab before 2s timer fires -> pauses polling
    act(() => {
      setVisibilityState('hidden');
    });
    await act(async () => {
      jest.advanceTimersByTime(30_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);

    // Become visible again -> resumes immediately
    await act(async () => {
      setVisibilityState('visible');
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);

    // Next scheduled poll at 2s completes to succeeded
    await act(async () => {
      jest.advanceTimersByTime(2_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(3);
    expect(result.current.states[0].status).toBe('succeeded');

    // Hide and show after terminal state must NOT trigger extra polls
    await act(async () => {
      setVisibilityState('hidden');
      setVisibilityState('visible');
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(3);
  });

  test('unmount 和依赖变更时彻底清理 timer 与 visibilitychange listener', async () => {
    const addSpy = jest.spyOn(document, 'addEventListener');
    const removeSpy = jest.spyOn(document, 'removeEventListener');
    listStatesMock.mockResolvedValue([cliState('running')]);

    const { rerender, unmount } = renderHook(
      ({ botId }: { botId: string }) => useBotWorkshopClis(botId, 'owner-1', EMPTY_SETS, false),
      { initialProps: { botId: 'bot-1' } },
    );
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(1);
    const addedCount1 = addSpy.mock.calls.filter(([event]) => event === 'visibilitychange').length;
    expect(addedCount1).toBe(1);

    // Dependency change cleans up old timer & listener before registering new ones
    rerender({ botId: 'bot-2' });
    await act(async () => {
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);
    const removedAfterRerender = removeSpy.mock.calls.filter(([event]) => event === 'visibilitychange').length;
    expect(removedAfterRerender).toBe(1);

    // Unmount cleans up remaining timer & listener
    unmount();
    const removedAfterUnmount = removeSpy.mock.calls.filter(([event]) => event === 'visibilitychange').length;
    expect(removedAfterUnmount).toBe(2);

    await act(async () => {
      setVisibilityState('hidden');
      setVisibilityState('visible');
      jest.advanceTimersByTime(60_000);
      await flushMicrotasks();
    });
    expect(listStatesMock).toHaveBeenCalledTimes(2);

    addSpy.mockRestore();
    removeSpy.mockRestore();
  });
});
