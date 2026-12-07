/** @jest-environment jsdom */
// useBotCallerMode 单测（遗留问题：caller Bot 需明确标识+引导）：
// 判定只消费目录 call_type：显式 'caller'（大小写/首尾空白不敏感）→ true；
// owner/缺省/未知值/无 botId → false 不猜测；全程零请求——回归守护探测链路不复活
// （2026-12-07 产品拍板移除 caller-context 兜底探测，前置依赖 Dima 2026120700121286865）。
import { useBotCallerMode } from '@/hooks/useBotCallerMode';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import { renderHook } from '@testing-library/react';

jest.mock('@/services/botWorkshop/botEditorService', () => {
  const { jest: mockJest } = require('@jest/globals');
  return { botEditorService: { getCallerContext: mockJest.fn() } };
});

beforeEach(() => {
  jest.mocked(botEditorService.getCallerContext).mockReset();
});

describe('useBotCallerMode（遗留问题：caller Bot 需明确标识）', () => {
  it('显式 call_type=caller 同步判定为 true（大小写/首尾空白不敏感）', () => {
    expect(renderHook(() => useBotCallerMode('bot-explicit-caller', undefined, 'caller')).result.current).toBe(true);
    expect(renderHook(() => useBotCallerMode('bot-explicit-caller-2', undefined, ' CALLER ')).result.current).toBe(true);
  });

  it('owner/缺省/未知值/无 botId 均判定为 false，不猜测', () => {
    expect(renderHook(() => useBotCallerMode('bot-explicit-owner', undefined, 'owner')).result.current).toBe(false);
    expect(renderHook(() => useBotCallerMode('bot-missing-calltype', undefined, undefined)).result.current).toBe(false);
    expect(renderHook(() => useBotCallerMode('bot-unknown-value', undefined, 'unknown')).result.current).toBe(false);
    expect(renderHook(() => useBotCallerMode(null, undefined, 'caller')).result.current).toBe(false);
  });

  it('全程零请求：任何输入都不触发 caller-context 探测（探测链路移除的回归守护）', () => {
    renderHook(() => useBotCallerMode('bot-guard-no-probe', undefined, undefined));
    renderHook(() => useBotCallerMode('bot-guard-friend', '447147', undefined));
    renderHook(() => useBotCallerMode('bot-guard-caller', undefined, 'caller'));
    expect(botEditorService.getCallerContext).not.toHaveBeenCalled();
  });
});
