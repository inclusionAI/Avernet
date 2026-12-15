/** @jest-environment jsdom */
import { usePublishProgress } from '@/hooks/usePublishProgress';
import { act, renderHook } from '@testing-library/react';
import '@testing-library/jest-dom';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: { getPublishProgress: jest.fn() },
}));
const svc = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService;

const baseProgress = {
  publish_id: 77,
  status: 'APPROVING',
  overall_progress: {
    total_batches: 2,
    completed_batches: 1,
    total_devices: 2,
    processed_devices: 1,
    failed_devices: 0,
    progress_percentage: 50,
  },
  stages: [],
  device_details: [],
};

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

test('manual 模式非终态启用 3s 轮询', async () => {
  svc.getPublishProgress.mockResolvedValue({ ...baseProgress, publish_mode: 'manual' });
  const { result } = renderHook(() => usePublishProgress('bot-1', 17, 'owner-1', true));

  await act(async () => {
    await Promise.resolve();
  });
  expect(svc.getPublishProgress).toHaveBeenCalledTimes(1);
  expect(result.current.progress?.publish_mode).toBe('manual');

  await act(async () => {
    await jest.advanceTimersByTimeAsync(3000);
  });
  expect(svc.getPublishProgress).toHaveBeenCalledTimes(2);
});

test('auto 模式保持 fetch-once，不轮询', async () => {
  svc.getPublishProgress.mockResolvedValue({ ...baseProgress, publish_mode: 'auto' });
  renderHook(() => usePublishProgress('bot-1', 17, 'owner-1', true));

  await act(async () => {
    await Promise.resolve();
  });
  expect(svc.getPublishProgress).toHaveBeenCalledTimes(1);

  await act(async () => {
    await jest.advanceTimersByTimeAsync(9000);
  });
  expect(svc.getPublishProgress).toHaveBeenCalledTimes(1);
});
