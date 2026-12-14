/** @jest-environment jsdom */
import { DesktopStartProgress } from '@/components/BotWorkshop/BotCard/DesktopStartProgress';
import { useDesktopStartProgress } from '@/hooks/useDesktopStartProgress';
import { localBotService } from '@/services/botWorkshop/localBotService';
import '@testing-library/jest-dom';
import { act, render, renderHook, screen } from '@testing-library/react';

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

test('waiting state is cleared when progress switches to downloading', async () => {
  progressMock
    .mockResolvedValueOnce({ progress: '0', state: 'waiting_daemon', message: '等待中：本地服务尚未就绪' })
    .mockResolvedValueOnce({ status: 'downloading', progress: '35' });

  const { result } = renderHook(() => useDesktopStartProgress('bot-1'));
  await flush();

  expect(result.current.state.waitingState).toBe('waiting_daemon');
  expect(result.current.state.percent).toBe(0);

  await act(async () => {
    jest.advanceTimersByTime(3000);
  });
  await flush();

  expect(progressMock).toHaveBeenCalledTimes(2);
  expect(result.current.state.waitingState).toBeUndefined();
  expect(result.current.state.stepIndex).toBe(1);
  expect(result.current.state.percent).toBe(35);
});

test('waiting copy and labels revert to download state after payload switches to downloading', async () => {
  progressMock
    .mockResolvedValueOnce({ progress: '0', state: 'waiting_daemon', message: '等待中：本地服务尚未就绪' })
    .mockResolvedValueOnce({ status: 'downloading', progress: '35' });

  render(<DesktopStartProgress botId="bot-1" />);
  await flush();

  expect(screen.getByText('等待中，本地服务尚未就绪')).toBeInTheDocument();
  expect(screen.getByText('启动进度')).toBeInTheDocument();

  await act(async () => {
    jest.advanceTimersByTime(3000);
  });
  await flush();

  expect(screen.queryByText('启动进度')).not.toBeInTheDocument();
  expect(screen.queryByText('等待中，本地服务尚未就绪')).not.toBeInTheDocument();
  expect(screen.getByText('运行环境下载')).toBeInTheDocument();
  // 步骤列表里本来就有「下载运行环境」，标题也恢复为该文案，因此应命中多处。
  expect(screen.getAllByText('下载运行环境').length).toBeGreaterThanOrEqual(2);
  expect(screen.getByLabelText('下载进度')).toHaveValue(35);
});
