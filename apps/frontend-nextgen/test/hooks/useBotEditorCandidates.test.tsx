/** @jest-environment jsdom */

import type { BotEditorMcp } from '@/domain/botEditor';
import { useBotEditorCandidates } from '@/hooks/useBotEditorCandidates';
import { act, renderHook, waitFor } from '@testing-library/react';

const mcpPage = (code: string): BotEditorMcp => ({ serverCode: code, name: code, active: false });

// 工厂内联 jest.fn()（外置 const 会被 hoisting 抢跑成 undefined），实现经 requireMock 取用。
jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: { loadCapabilityCandidates: jest.fn() },
}));
const mockService = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService as {
  loadCapabilityCandidates: jest.Mock;
};

// sonner toast 走 jsdom 环境外依赖，钩子测试只关心状态，不渲染 toast。
jest.mock('sonner', () => ({ toast: { error: jest.fn() } }));

test('MCP 续读（page>1）按 serverCode 去重追加，hasMore 跟随末页', async () => {
  mockService.loadCapabilityCandidates
    .mockResolvedValueOnce({ availableMcps: [mcpPage('mcp.a'), mcpPage('mcp.b')], hasMore: true })
    .mockResolvedValueOnce({ availableMcps: [mcpPage('mcp.b'), mcpPage('mcp.c')], hasMore: false });

  const { result } = renderHook(() => useBotEditorCandidates('bot-1'));

  await act(async () => {
    await result.current.loadCapabilityCandidates('mcp', { source: 'internal', keyword: '', page: 1 });
  });
  expect(result.current.availableMcps.map((item) => item.serverCode)).toEqual(['mcp.a', 'mcp.b']);
  expect(result.current.mcpCandidatesHasMore).toBe(true);

  await act(async () => {
    await result.current.loadCapabilityCandidates('mcp', { source: 'internal', keyword: '', page: 2 });
  });
  // 重复页内项去重，跨页顺序保持。
  expect(result.current.availableMcps.map((item) => item.serverCode)).toEqual(['mcp.a', 'mcp.b', 'mcp.c']);
  expect(result.current.mcpCandidatesHasMore).toBe(false);
});

test('新搜索（page=1）整表替换，不残留续读项', async () => {
  mockService.loadCapabilityCandidates
    .mockResolvedValueOnce({ availableMcps: [mcpPage('mcp.a')], hasMore: true })
    .mockResolvedValueOnce({ availableMcps: [mcpPage('mcp.z')], hasMore: false });

  const { result } = renderHook(() => useBotEditorCandidates('bot-1'));

  await act(async () => {
    await result.current.loadCapabilityCandidates('mcp', { source: 'internal', keyword: 'a', page: 1 });
  });
  await act(async () => {
    await result.current.loadCapabilityCandidates('mcp', { source: 'internal', keyword: 'z', page: 1 });
  });
  expect(result.current.availableMcps.map((item) => item.serverCode)).toEqual(['mcp.z']);
});

test('MCP 续读失败摘掉哨兵并复述错误，成功续读后由调用方重新搜索恢复', async () => {
  mockService.loadCapabilityCandidates.mockRejectedValue(new Error('市场不可用'));

  const { result } = renderHook(() => useBotEditorCandidates('bot-1'));
  await act(async () => {
    await expect(
      result.current.loadCapabilityCandidates('mcp', { source: 'internal', keyword: '', page: 2 }),
    ).rejects.toThrow('市场不可用');
  });

  await waitFor(() => expect(result.current.mcpCandidatesHasMore).toBe(false));
});

// 弹窗会话缓存清理：resetMcpCandidates 同步清掉可用列表与哨兵，并先行置
// loading 桥接弹窗 300ms 防抖空窗（挂载后必有新搜索接续）。
test('resetMcpCandidates 清空候选与哨兵并先行置 loading', async () => {
  mockService.loadCapabilityCandidates.mockResolvedValue({
    availableMcps: [mcpPage('mcp.a')],
    hasMore: true,
  });
  const { result } = renderHook(() => useBotEditorCandidates('bot-1'));
  await act(async () => {
    await result.current.loadCapabilityCandidates('mcp', { source: 'internal', page: 1 });
  });
  expect(result.current.availableMcps).toHaveLength(1);
  expect(result.current.mcpCandidatesHasMore).toBe(true);

  act(() => {
    result.current.resetMcpCandidates();
  });
  expect(result.current.availableMcps).toEqual([]);
  expect(result.current.mcpCandidatesHasMore).toBe(false);
  expect(result.current.candidatesLoading).toBe(true);
});
