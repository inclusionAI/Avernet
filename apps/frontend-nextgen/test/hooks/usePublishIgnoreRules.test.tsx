/** @jest-environment jsdom */
/**
 * usePublishIgnoreRules 测试（jsdom + renderHook）
 * 覆盖：GET 首包（成功/失败/迟到判废）、差分串行保存链（先 add 后 remove、
 * 禁并发、首败中断且快照停在最后成功）、无差分不发请求、reset 作废。
 * Service 层 jest-mock，模块级稳定引用（jsdom OOM 红线：工厂不得逐渲染建新对象）。
 */
import { usePublishIgnoreRules } from '@/hooks/usePublishIgnoreRules';
import type { BuildIgnoreSnapshot } from '@/services/botWorkshop/publishExcludeService';
import { act, renderHook, waitFor } from '@testing-library/react';

// Service 层替身；实现按用例在 beforeEach 注入
const mockFetchBuildIgnoreRules = jest.fn();
const mockPostBuildIgnoreOperation = jest.fn();

jest.mock('@/services/botWorkshop/publishExcludeService', () => ({
  fetchBuildIgnoreRules: (...args: unknown[]) => mockFetchBuildIgnoreRules(...args),
  postBuildIgnoreOperation: (...args: unknown[]) => mockPostBuildIgnoreOperation(...args),
}));

const snapshotWith = (paths: string[], revision: number): BuildIgnoreSnapshot => ({
  paths,
  revision,
  engineType: 'openclaw',
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe('usePublishIgnoreRules — load（GET 首包）', () => {
  it('成功：snapshot 落地、error 清空', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith(['workspace/a'], 3));
    const { result } = renderHook(() => usePublishIgnoreRules());
    let ok = false;
    await act(async () => {
      ok = await result.current.load('bot-1', 'entity-1');
    });
    expect(ok).toBe(true);
    expect(result.current.snapshot).toEqual(snapshotWith(['workspace/a'], 3));
    expect(result.current.error).toBeNull();
    expect(mockFetchBuildIgnoreRules).toHaveBeenCalledWith('bot-1', 'entity-1');
  });

  it('失败：error 落地、snapshot 维持 null', async () => {
    mockFetchBuildIgnoreRules.mockRejectedValue(new Error('内部错误'));
    const { result } = renderHook(() => usePublishIgnoreRules());
    let ok = true;
    await act(async () => {
      ok = await result.current.load('bot-1', 'entity-1');
    });
    expect(ok).toBe(false);
    expect(result.current.error).toBe('内部错误');
    expect(result.current.snapshot).toBeNull();
  });

  it('迟到响应判废：二次 load 后第一次的迟到结果不落地', async () => {
    let resolveFirst: (value: BuildIgnoreSnapshot) => void = () => {};
    mockFetchBuildIgnoreRules.mockImplementationOnce(
      () => new Promise<BuildIgnoreSnapshot>((resolve) => { resolveFirst = resolve; }),
    );
    mockFetchBuildIgnoreRules.mockResolvedValueOnce(snapshotWith(['workspace/second'], 2));

    const { result } = renderHook(() => usePublishIgnoreRules());
    act(() => { void result.current.load('bot-1', 'entity-1'); });
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    await act(async () => {
      resolveFirst(snapshotWith(['workspace/stale'], 99));
    });
    expect(result.current.snapshot?.paths).toEqual(['workspace/second']);
  });
});

describe('usePublishIgnoreRules — save（差分串行链）', () => {
  it('串行先 add 后 remove：全覆盖快照替代本地状态；无并发', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith(['workspace/keep', 'workspace/old'], 1));
    const order: string[] = [];
    // 每条单写成功后的权威 paths（后端逐条返回完整集合的契约形态）
    const postResponsePaths: Record<string, string[]> = {
      'add:workspace/new': ['workspace/keep', 'workspace/old', 'workspace/new'],
      'remove:workspace/old': ['workspace/keep', 'workspace/new'],
    };
    let inFlight = 0;
    mockPostBuildIgnoreOperation.mockImplementation(async (request: { operation: string; path: string }) => {
      inFlight += 1;
      expect(inFlight).toBe(1); // 任一时刻只允许一条在途（串行证据）
      const key = `${request.operation}:${request.path}`;
      order.push(key);
      expect(mockPostBuildIgnoreOperation).toHaveBeenCalledTimes(order.length); // 前一条完成后才发下一条
      await Promise.resolve();
      inFlight -= 1;
      return snapshotWith(postResponsePaths[key], 10 + order.length);
    });

    const { result } = renderHook(() => usePublishIgnoreRules());
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.save({
        botId: 'bot-1',
        entityId: 'entity-1',
        ownerId: 'owner-1',
        target: ['workspace/keep', 'workspace/new'],
      });
    });
    expect(outcome).toEqual(expect.objectContaining({ ok: true }));
    expect(order).toEqual(['add:workspace/new', 'remove:workspace/old']);
    // 快照以最后一条成功响应为准（整表替换语义）
    expect(result.current.snapshot?.revision).toBe(12);
  });

  it('无差分 → 不发请求，返回 changed:false', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith(['workspace/a'], 1));
    const { result } = renderHook(() => usePublishIgnoreRules());
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.save({ botId: 'bot-1', target: ['workspace/a'] });
    });
    expect(outcome).toEqual({ ok: true, changed: false });
    expect(mockPostBuildIgnoreOperation).not.toHaveBeenCalled();
  });

  it('首条失败中断链：已成功项保留、failedRuleKey 与文案上抛、不再发后续请求', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith([], 0));
    // 第一条 add 失败；target 含 add-a、add-b → 链应停在第一条
    const calls: string[] = [];
    mockPostBuildIgnoreOperation.mockImplementation(async (request: { operation: string; path: string }) => {
      calls.push(request.path);
      if (calls.length === 1) throw new Error('concurrent_update：配置已被其他会话更新');
      return snapshotWith([request.path], 1);
    });
    const { result } = renderHook(() => usePublishIgnoreRules());
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    let outcome: Awaited<ReturnType<ReturnType<typeof usePublishIgnoreRules>['save']>> | undefined;
    await act(async () => {
      outcome = await result.current.save({ botId: 'bot-1', target: ['workspace/a', 'workspace/b'] });
    });
    expect(outcome).toEqual({
      ok: false,
      failedRuleKey: 'workspace/a',
      errorText: 'concurrent_update：配置已被其他会话更新',
    });
    expect(calls).toEqual(['workspace/a']); // 中断：第二条未发
    expect(mockPostBuildIgnoreOperation).toHaveBeenCalledTimes(1);
  });

  it('链中段失败：快照停在前一条成功的 paths', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith([], 0));
    mockPostBuildIgnoreOperation
      .mockResolvedValueOnce(snapshotWith(['workspace/a'], 1))
      .mockRejectedValueOnce(new Error('规则容量超限'));
    const { result } = renderHook(() => usePublishIgnoreRules());
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.save({ botId: 'bot-1', target: ['workspace/a', 'workspace/b'] });
    });
    expect(outcome).toEqual({ ok: false, failedRuleKey: 'workspace/b', errorText: '规则容量超限' });
    expect(result.current.snapshot?.paths).toEqual(['workspace/a']);
  });

  it('isUpdating 覆盖整条链：保存中状态可见', async () => {
    mockFetchBuildIgnoreRules.mockResolvedValue(snapshotWith(['workspace/old'], 0));
    let release = () => {};
    mockPostBuildIgnoreOperation.mockImplementation(
      () => new Promise<BuildIgnoreSnapshot>((resolve) => { release = () => resolve(snapshotWith([], 1)); }),
    );
    const { result } = renderHook(() => usePublishIgnoreRules());
    await act(async () => {
      await result.current.load('bot-1', 'entity-1');
    });
    let savePromise: Promise<unknown> = Promise.resolve();
    act(() => {
      savePromise = result.current.save({ botId: 'bot-1', target: [] });
    });
    await waitFor(() => expect(result.current.isUpdating).toBe(true));
    await act(async () => {
      release();
      await savePromise;
    });
    expect(result.current.isUpdating).toBe(false);
  });
});

describe('usePublishIgnoreRules — reset', () => {
  it('reset 清空快照/错误并作废在途 GET（迟到结果不落地）', async () => {
    let resolveLoad: (value: BuildIgnoreSnapshot) => void = () => {};
    mockFetchBuildIgnoreRules.mockImplementationOnce(
      () => new Promise<BuildIgnoreSnapshot>((resolve) => { resolveLoad = resolve; }),
    );
    const { result } = renderHook(() => usePublishIgnoreRules());
    act(() => { void result.current.load('bot-1', 'entity-1'); });
    act(() => { result.current.reset(); });
    await act(async () => {
      resolveLoad(snapshotWith(['workspace/late'], 9));
    });
    expect(result.current.snapshot).toBeNull();
    expect(result.current.error).toBeNull();
  });
});
