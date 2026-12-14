/** @jest-environment jsdom */
import { useDesktopStartProgress } from '@/hooks/useDesktopStartProgress';
import { localBotService } from '@/services/botWorkshop/localBotService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/botWorkshop/localBotService', () => ({
  localBotService: { progress: jest.fn() },
}));

const progressMock = jest.mocked(localBotService.progress);

beforeEach(() => {
  jest.useFakeTimers();
  progressMock.mockReset();
});

afterEach(() => {
  jest.useRealTimers();
});

async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
  });
}

test('waiting payload keeps polling every 3 seconds', async () => {
  progressMock.mockResolvedValue({
    progress: '0',
    state: 'waiting_daemon',
    message: '等待中：本地服务尚未就绪',
  });

  const { result } = renderHook(() => useDesktopStartProgress('bot-1'));
  await flush();

  expect(progressMock).toHaveBeenCalledTimes(1);
  expect(result.current.error).toBe('');

  await act(async () => {
    jest.advanceTimersByTime(3000);
    await Promise.resolve();
  });
  expect(progressMock).toHaveBeenCalledTimes(2);
});

test('terminal error stops polling and surfaces the message', async () => {
  progressMock.mockRejectedValue(Object.assign(new Error('Bot 已释放'), { status: 404 }));

  const { result } = renderHook(() => useDesktopStartProgress('bot-1'));
  await flush();

  expect(result.current.error).toBe('Bot 已释放');

  await act(async () => {
    jest.advanceTimersByTime(3000);
    await Promise.resolve();
  });
  expect(progressMock).toHaveBeenCalledTimes(1);
});
