/** @jest-environment jsdom */
/**
 * useDirectoryFileCounts 测试（jsdom + renderHook）
 * 覆盖：FIFO 限并发 2（第 3 条等任一在途完成才发车）、幂等登记、failed 可重新入队、
 * reset 判废迟到写回。Service 层 jest-mock。
 */
import { useDirectoryFileCounts } from '@/hooks/useDirectoryFileCounts';
import type { RawDirectoryCount } from '@/services/botWorkshop/publishExcludeService';
import { act, renderHook, waitFor } from '@testing-library/react';

const mockFetchDirectoryRawFileCount = jest.fn();

jest.mock('@/services/botWorkshop/publishExcludeService', () => ({
  fetchDirectoryRawFileCount: (...args: unknown[]) => mockFetchDirectoryRawFileCount(...args),
}));

const countsResult = (count: number): RawDirectoryCount => ({
  kind: 'counts',
  instances: [{ count, partial: false, errorCode: undefined }],
  requestId: 'req-x',
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe('useDirectoryFileCounts — FIFO 限并发', () => {
  it('同时入队 3 个目录只发 2 个；第 3 个等任一在途完成后才发车', async () => {
    const releases: Array<() => void> = [];
    mockFetchDirectoryRawFileCount.mockImplementation(
      () => new Promise<RawDirectoryCount>((resolve) => { releases.push(() => resolve(countsResult(5))); }),
    );
    const { result } = renderHook(() => useDirectoryFileCounts());
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/a');
      result.current.ensureCount('bot-1', undefined, 'workspace/b');
      result.current.ensureCount('bot-1', undefined, 'workspace/c');
    });
    // 补位完成后在途 = 2，第 3 条待发
    await waitFor(() => expect(mockFetchDirectoryRawFileCount).toHaveBeenCalledTimes(2));
    expect(result.current.counts['workspace/a'].status).toBe('loading');
    expect(result.current.counts['workspace/c'].status).toBe('loading'); // 已登记 loading 占位
    // 放行第 1 条 → 第 3 条发车
    await act(async () => {
      releases[0]();
    });
    await waitFor(() => expect(mockFetchDirectoryRawFileCount).toHaveBeenCalledTimes(3));
    const requestedPaths = mockFetchDirectoryRawFileCount.mock.calls.map(
      (call: [{ rulePath: string }]) => call[0].rulePath,
    );
    expect(requestedPaths).toEqual(['workspace/a', 'workspace/b', 'workspace/c']);
  });

  it('非 failed 状态幂等：loading / counts 期间不重复入队', async () => {
    let release = () => {};
    mockFetchDirectoryRawFileCount.mockImplementationOnce(
      () => new Promise<RawDirectoryCount>((resolve) => { release = () => resolve(countsResult(7)); }),
    );
    const { result } = renderHook(() => useDirectoryFileCounts());
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/a');
    });
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/a'); // loading 期间重复点击
    });
    expect(mockFetchDirectoryRawFileCount).toHaveBeenCalledTimes(1);
    await act(async () => { release(); });
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/a'); // counts 完成后仍幂等
    });
    expect(mockFetchDirectoryRawFileCount).toHaveBeenCalledTimes(1);
    expect(result.current.counts['workspace/a']).toEqual(
      expect.objectContaining({ status: 'counts' }),
    );
  });

  it('failed 状态允许重新入队（用户手动重试入口）', async () => {
    mockFetchDirectoryRawFileCount
      .mockResolvedValueOnce({ kind: 'failed', errorText: '统计失败' })
      .mockResolvedValueOnce(countsResult(3));
    const { result } = renderHook(() => useDirectoryFileCounts());
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/logs');
    });
    await waitFor(() => expect(result.current.counts['workspace/logs'].status).toBe('failed'));
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/logs'); // 重试
    });
    await waitFor(() =>
      expect(result.current.counts['workspace/logs']).toEqual(expect.objectContaining({ status: 'counts' })),
    );
    expect(mockFetchDirectoryRawFileCount).toHaveBeenCalledTimes(2);
  });

  it('HTTP 504 failed 保留 httpStatus（「文件数过多」判定源）', async () => {
    mockFetchDirectoryRawFileCount.mockResolvedValueOnce({
      kind: 'failed',
      errorText: '网关超时',
      httpStatus: 504,
    });
    const { result } = renderHook(() => useDirectoryFileCounts());
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/huge');
    });
    await waitFor(() => expect(result.current.counts['workspace/huge'].status).toBe('failed'));
    expect(result.current.counts['workspace/huge']).toEqual(
      expect.objectContaining({ httpStatus: 504 }),
    );
  });

  it('reset 判废：在途响应回来不写回', async () => {
    let release = () => {};
    mockFetchDirectoryRawFileCount.mockImplementationOnce(
      () => new Promise<RawDirectoryCount>((resolve) => { release = () => resolve(countsResult(9)); }),
    );
    const { result } = renderHook(() => useDirectoryFileCounts());
    act(() => {
      result.current.ensureCount('bot-1', undefined, 'workspace/a');
    });
    act(() => {
      result.current.reset();
    });
    await act(async () => { release(); });
    expect(result.current.counts).toEqual({});
  });
});
