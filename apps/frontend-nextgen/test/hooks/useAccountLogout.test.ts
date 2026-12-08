/** @jest-environment jsdom */
import type { CapabilityResult, LoginStrategy } from '@/capabilities';
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { act, renderHook } from '@testing-library/react';

let mockStrategy: CapabilityResult<LoginStrategy> = { status: 'available', value: 'oauth-provider' };
let mockAceLogoutUrl: CapabilityResult<string | null> = { status: 'available', value: null };
let mockIsLoggingOut = false;
const mockLogout = jest.fn<() => Promise<void>>();
const mockNavigateToUrl = jest.fn<(url: string) => void>();

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getLoginStrategy: () => mockStrategy,
    getAceGatewayLogoutUrl: () => mockAceLogoutUrl,
  }),
}));

// useExternalAuth 的退出编排在自身测试覆盖；此处仅验证门控映射与委托
jest.mock('@/hooks/useExternalAuth', () => ({
  useExternalAuth: () => ({ isLoggingOut: mockIsLoggingOut, logout: mockLogout }),
}));

// navigateToUrl 是硬跳转接缝；mock 后可在 jsdom 里断言实参，不触发真实导航。
jest.mock('@/utils/redirectCurrentTab', () => ({
  navigateToUrl: (...args: [string]) => mockNavigateToUrl(...args),
}));

// 中性占位 URL：开源测试不写死任何真实 SSO 主机，真实值只保留在闭源 overlay。
const ACE_SSO_LOGOUT_URL = 'https://sso.example.com/logout';

// 动态 import 以确保 mock 生效后再拉 hook
const { useAccountLogout } = require('@/hooks/useAccountLogout') as typeof import('@/hooks/useAccountLogout');

function setLocation(path: string): void {
  window.history.replaceState({}, '', path);
}

describe('useAccountLogout', () => {
  beforeEach(() => {
    mockStrategy = { status: 'available', value: 'oauth-provider' };
    mockAceLogoutUrl = { status: 'available', value: null };
    mockIsLoggingOut = false;
    mockLogout.mockClear();
    mockNavigateToUrl.mockClear();
    setLocation('/');
  });

  afterEach(() => {
    setLocation('/');
  });

  it('loginStrategy=oauth-provider（Open Core=外部部署）→ canLogout:true', () => {
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.canLogout).toBe(true);
  });

  it('loginStrategy=ace-gateway + aceLogoutUrl 可用 → canLogout:true', () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: ACE_SSO_LOGOUT_URL };
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.canLogout).toBe(true);
  });

  it('loginStrategy=ace-gateway 但 aceLogoutUrl 为 null → canLogout:false（兜底安全）', () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: null };
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.canLogout).toBe(false);
  });

  it('loginStrategy=ace-gateway 但 aceLogoutUrl unsupported → canLogout:false', () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'unsupported', value: null, reason: '不适用' };
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.canLogout).toBe(false);
  });

  it('strategy 不是 available → canLogout:false', () => {
    mockStrategy = { status: 'unsupported', value: 'oauth-provider', reason: '无登录策略' };
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.canLogout).toBe(false);
  });

  it('isLoggingOut 在 oauth-provider 形态透传 useExternalAuthStore', () => {
    mockIsLoggingOut = true;
    const { result } = renderHook(() => useAccountLogout());
    expect(result.current.isLoggingOut).toBe(true);
  });

  it('oauth-provider 形态 logout 委托 useExternalAuth.logout，不触发外部跳转', async () => {
    const { result } = renderHook(() => useAccountLogout());
    await act(async () => {
      await result.current.logout();
    });
    expect(mockLogout).toHaveBeenCalledTimes(1);
    expect(mockNavigateToUrl).not.toHaveBeenCalled();
  });

  it('ace-gateway 形态 logout 拼 returnUrl 跳转 SSO 登出地址（不调 useExternalAuth.logout）', async () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: ACE_SSO_LOGOUT_URL };
    setLocation('/chat?session=abc#msg-1');
    const { result } = renderHook(() => useAccountLogout());

    await act(async () => {
      await result.current.logout();
    });

    expect(mockLogout).not.toHaveBeenCalled();
    expect(mockNavigateToUrl).toHaveBeenCalledTimes(1);
    const calledWith = mockNavigateToUrl.mock.calls[0][0];
    const parsed = new URL(calledWith);
    expect(`${parsed.origin}${parsed.pathname}`).toBe(ACE_SSO_LOGOUT_URL);
    // returnUrl 保留当前页 path/search/hash
    expect(parsed.searchParams.get('returnUrl')).toBe('http://localhost/chat?session=abc#msg-1');
    expect(result.current.isLoggingOut).toBe(true);
  });

  it('ace-gateway 形态 aceLogoutUrl 已自带 returnUrl 时不覆盖', async () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = {
      status: 'available',
      value: `${ACE_SSO_LOGOUT_URL}?returnUrl=${encodeURIComponent('https://fixed.example.com/home')}`,
    };
    const { result } = renderHook(() => useAccountLogout());

    await act(async () => {
      await result.current.logout();
    });

    const calledWith = mockNavigateToUrl.mock.calls[0][0];
    const parsed = new URL(calledWith);
    expect(parsed.searchParams.get('returnUrl')).toBe('https://fixed.example.com/home');
  });

  it('ace-gateway 形态相对登出地址按当前 origin 解析', async () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: '/logout.htm' };
    const { result } = renderHook(() => useAccountLogout());

    await act(async () => {
      await result.current.logout();
    });

    const calledWith = mockNavigateToUrl.mock.calls[0][0];
    expect(calledWith.startsWith('http://localhost/logout.htm?')).toBe(true);
  });

  it('ace-gateway 形态非法登出地址不抛错，记录 logoutError 并恢复按钮', async () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: 'http://[invalid' };
    const { result } = renderHook(() => useAccountLogout());

    await act(async () => {
      await result.current.logout();
    });

    expect(mockNavigateToUrl).not.toHaveBeenCalled();
    expect(result.current.logoutError).toContain('退出登录失败');
    expect(result.current.isLoggingOut).toBe(false);
  });

  it('ace-gateway 形态重复点击只跳转一次', async () => {
    mockStrategy = { status: 'available', value: 'ace-gateway' };
    mockAceLogoutUrl = { status: 'available', value: ACE_SSO_LOGOUT_URL };
    const { result } = renderHook(() => useAccountLogout());

    await act(async () => {
      await result.current.logout();
    });
    await act(async () => {
      await result.current.logout();
    });

    expect(mockNavigateToUrl).toHaveBeenCalledTimes(1);
  });
});
