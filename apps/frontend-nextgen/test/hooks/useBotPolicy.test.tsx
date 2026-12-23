/** @jest-environment jsdom */
import { useBotPolicy } from '@/hooks/useBotPolicy';
import { getBotPolicy, patchBotPolicy } from '@/services/collaborationPrivacy/botPolicy';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/collaborationPrivacy/botPolicy');

const getPolicy = jest.mocked(getBotPolicy);
const patchPolicy = jest.mocked(patchBotPolicy);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  jest.resetAllMocks();
  getPolicy.mockResolvedValue(false);
  patchPolicy.mockResolvedValue(false);
});

it('首次 GET 完成前不伪造 value，成功后只展示服务端布尔值', async () => {
  const pending = deferred<boolean>();
  getPolicy.mockReturnValue(pending.promise);

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));

  expect(result.current.value).toBeUndefined();
  expect(result.current.busy).toBe(true);
  expect(result.current.failed).toBe(false);
  expect(getPolicy).toHaveBeenCalledWith('bot-1:900004', expect.anything());

  await act(async () => {
    pending.resolve(false);
    await pending.promise;
  });

  expect(result.current.value).toBe(false);
  expect(result.current.busy).toBe(false);
  expect(result.current.failed).toBe(false);
});

it('GET 失败不是 false：清空值、标记失败并提供重试', async () => {
  getPolicy.mockRejectedValue({ status: 403 });

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));

  await waitFor(() => expect(result.current.failed).toBe(true));
  expect(result.current.value).toBeUndefined();
  expect(result.current.busy).toBe(false);
});

it('reload 只重新 GET，不触发 PATCH', async () => {
  getPolicy.mockRejectedValueOnce(new Error('读取失败')).mockResolvedValueOnce(true);

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));
  await waitFor(() => expect(result.current.failed).toBe(true));

  await act(async () => {
    result.current.reload();
  });
  await waitFor(() => expect(result.current.value).toBe(true));

  expect(getPolicy).toHaveBeenCalledTimes(2);
  expect(patchPolicy).not.toHaveBeenCalled();
  expect(result.current.failed).toBe(false);
});

it('save 展示 PATCH 返回的布尔值，而不是提交值', async () => {
  getPolicy.mockResolvedValue(false);
  patchPolicy.mockResolvedValue(false);

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));
  await waitFor(() => expect(result.current.value).toBe(false));

  await act(async () => {
    await result.current.save(true);
  });

  expect(patchPolicy).toHaveBeenCalledWith('bot-1:900004', true);
  expect(result.current.value).toBe(false);
  expect(result.current.failed).toBe(false);
});

it('save 失败保留最后确认值，只提供重新读取', async () => {
  getPolicy.mockResolvedValue(true);
  patchPolicy.mockRejectedValue(new Error('写入失败'));

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));
  await waitFor(() => expect(result.current.value).toBe(true));

  await act(async () => {
    await result.current.save(false);
  });

  expect(result.current.value).toBe(true);
  expect(result.current.failed).toBe(true);
  expect(result.current.busy).toBe(false);

  await act(async () => {
    result.current.reload();
  });
  await waitFor(() => expect(result.current.failed).toBe(false));
  expect(getPolicy).toHaveBeenCalledTimes(2);
});

it.each([403, 404])('PATCH %s 使旧值失效并禁用入口', async (status) => {
  getPolicy.mockResolvedValue(true);
  patchPolicy.mockRejectedValue({ status });

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));
  await waitFor(() => expect(result.current.value).toBe(true));

  await act(async () => {
    await result.current.save(false);
  });

  expect(result.current.value).toBeUndefined();
  expect(result.current.failed).toBe(true);
});

it('同步锁阻止重复提交，第二次 save 不发 PATCH', async () => {
  getPolicy.mockResolvedValue(false);
  const pending = deferred<boolean>();
  patchPolicy.mockReturnValue(pending.promise);

  const { result } = renderHook(() => useBotPolicy('bot-1:900004'));
  await waitFor(() => expect(result.current.value).toBe(false));

  let first!: Promise<void>;
  let second!: Promise<void>;
  act(() => {
    first = result.current.save(true);
    second = result.current.save(false);
  });

  expect(patchPolicy).toHaveBeenCalledTimes(1);
  expect(patchPolicy).toHaveBeenCalledWith('bot-1:900004', true);

  await act(async () => {
    pending.resolve(true);
    await first;
    await second;
  });
  expect(result.current.value).toBe(true);
});

it('切换目标后丢弃上一目标的迟到响应', async () => {
  const first = deferred<boolean>();
  const second = deferred<boolean>();
  getPolicy.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

  const { result, rerender } = renderHook(({ botId }: { botId: string }) => useBotPolicy(botId), {
    initialProps: { botId: 'bot-1:900004' },
  });

  rerender({ botId: 'bot-2:900004' });
  // 上一目标的迟到成功响应不得写入。
  await act(async () => {
    first.resolve(true);
    await Promise.resolve();
  });
  expect(result.current.value).toBeUndefined();

  await act(async () => {
    second.resolve(false);
    await second.promise;
  });
  expect(result.current.value).toBe(false);
});

it('目标切换首帧不展示上一目标已加载的值', async () => {
  const second = deferred<boolean>();
  getPolicy.mockResolvedValueOnce(true).mockReturnValueOnce(second.promise);

  const { result, rerender } = renderHook(({ botId }: { botId: string }) => useBotPolicy(botId), {
    initialProps: { botId: 'bot-1:900004' },
  });
  await waitFor(() => expect(result.current.value).toBe(true));

  rerender({ botId: 'bot-2:900004' });
  expect(result.current.value).toBeUndefined();

  await act(async () => {
    second.resolve(false);
    await second.promise;
  });
  expect(result.current.value).toBe(false);
});

it('卸载时中止在途 GET', () => {
  const pending = deferred<boolean>();
  getPolicy.mockReturnValue(pending.promise);

  const { unmount } = renderHook(() => useBotPolicy('bot-1:900004'));
  const signal = getPolicy.mock.calls[0][1] as AbortSignal;
  expect(signal.aborted).toBe(false);

  unmount();
  expect(signal.aborted).toBe(true);
});
