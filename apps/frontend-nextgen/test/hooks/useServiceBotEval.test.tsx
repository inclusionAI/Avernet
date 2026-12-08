/** @jest-environment jsdom */
import { useServiceBotEval } from '@/hooks/useServiceBotEval';
import { serviceBotEvalService } from '@/services/botWorkshop/serviceBotEvalService';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/botWorkshop/serviceBotEvalService', () => ({
  serviceBotEvalService: {
    detail: jest.fn(),
    history: jest.fn(),
    submission: jest.fn(),
    submit: jest.fn(),
  },
}));

describe('useServiceBotEval 提交生命周期', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    (serviceBotEvalService.detail as jest.Mock).mockReset().mockResolvedValue({
      cert_state: { cert_status: 'MISSING' },
    });
    (serviceBotEvalService.history as jest.Mock).mockReset().mockResolvedValue({
      records: [],
      page: { page_no: 1, page_size: 10, total: 0 },
    });
    (serviceBotEvalService.submission as jest.Mock).mockReset();
    (serviceBotEvalService.submit as jest.Mock).mockReset();
  });

  afterEach(() => {
    jest.runOnlyPendingTimers();
    jest.useRealTimers();
  });

  test('认证任务处理中禁用再次提交，到终态后自动刷新认证详情', async () => {
    (serviceBotEvalService.submit as jest.Mock).mockResolvedValueOnce({
      submission_id: 'submission-1',
      task_status: 'INIT',
    });
    (serviceBotEvalService.submission as jest.Mock).mockResolvedValueOnce({
      submission_id: 'submission-1',
      task_status: 'SUCCESS',
    });

    const { result } = renderHook(() =>
      useServiceBotEval('bot-1', 'v1', 'owner-1', true),
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.isSubmissionProcessing).toBe(false);

    await act(async () => {
      await result.current.submit([], [], 'manual_simple_cert');
    });
    expect(result.current.submission?.task_status).toBe('INIT');
    expect(result.current.isSubmissionProcessing).toBe(true);
    expect(serviceBotEvalService.detail).toHaveBeenCalledTimes(1);

    await act(async () => {
      await jest.advanceTimersByTimeAsync(3000);
    });
    expect(result.current.submission?.task_status).toBe('SUCCESS');
    expect(result.current.isSubmissionProcessing).toBe(false);
    expect(serviceBotEvalService.detail).toHaveBeenCalledTimes(2);
  });
});
