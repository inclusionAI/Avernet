/** @jest-environment jsdom */
// useBotCallerMode 单测（遗留问题：caller Bot 需明确标识+引导）：
// 显式 call_type 同步判定零请求；缺省经 caller-context 兜底探测；失败按非 caller 落缓存；
// 模块级缓存单飞——多订阅共享同一次探测。各用例用独立 botId 隔离模块级缓存槽。
import { useBotCallerMode } from '@/hooks/useBotCallerMode';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import { renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botEditorService', () => {
  const { jest: mockJest } = require('@jest/globals');
  return { botEditorService: { getCallerContext: mockJest.fn() } };
});

const callerContext = (botCallType?: 'caller' | 'owner') => ({
  editable: true,
  botCallType,
  mcpCallTypes: {},
  cliCallTypes: {},
});

beforeEach(() => {
  jest.mocked(botEditorService.getCallerContext).mockReset();
});

describe('useBotCallerMode（遗留问题：caller Bot 需明确标识）', () => {
  it('显式 call_type=caller 同步判定为 true，零请求（大小写不敏感）', () => {
    const { result } = renderHook(() => useBotCallerMode('bot-explicit-caller', undefined, 'CALLER'));
    expect(result.current).toBe(true);
    expect(botEditorService.getCallerContext).not.toHaveBeenCalled();
  });

  it('显式 call_type=owner 同步判定为 false，零请求', () => {
    const { result } = renderHook(() => useBotCallerMode('bot-explicit-owner', undefined, 'owner'));
    expect(result.current).toBe(false);
    expect(botEditorService.getCallerContext).not.toHaveBeenCalled();
  });

  it('call_type 缺省时经 caller-context 兜底探测判定为 caller', async () => {
    jest.mocked(botEditorService.getCallerContext).mockResolvedValue(callerContext('caller'));
    const { result } = renderHook(() => useBotCallerMode('bot-probe-caller', undefined, undefined));
    await waitFor(() => expect(result.current).toBe(true));
    expect(botEditorService.getCallerContext).toHaveBeenCalledWith('bot-probe-caller', undefined, {
      suppressErrorNotification: true,
    });
  });

  it('探测失败（非协作 404 契约态/网络异常）按非 caller 落缓存，不重试', async () => {
    jest.mocked(botEditorService.getCallerContext).mockRejectedValue(new Error('404'));
    const { result } = renderHook(() => useBotCallerMode('bot-probe-fail', undefined, undefined));
    await waitFor(() => expect(result.current).toBe(false));
  });

  it('模块级缓存单飞：同 key 多订阅共享同一次探测结果', async () => {
    jest.mocked(botEditorService.getCallerContext).mockResolvedValue(callerContext('caller'));
    const first = renderHook(() => useBotCallerMode('bot-shared', undefined, undefined));
    await waitFor(() => expect(first.result.current).toBe(true));
    const second = renderHook(() => useBotCallerMode('bot-shared', undefined, undefined));
    // 第二个订阅同步拿到缓存结论，不再发起探测。
    expect(second.result.current).toBe(true);
    expect(botEditorService.getCallerContext).toHaveBeenCalledTimes(1);
  });
});
