// 账号「退出登录」收口 Hook。
// - oauth-provider（Open Core/外部部署）：委托 useExternalAuth（POST /openapi/v1/auth/logout → 刷新）。
// - ace-gateway（内部 overlay）：跳转 ACE 统一登录登出地址（getAceGatewayLogoutUrl capability），
//   ACE 域会话清理后经 returnUrl 回到当前站点，触发网关登录重定向。
// 本 hook 只做「形态门控 + 委托」，遵循 hook 层不新建编排序列的老规矩。
import { getCapabilities } from '@/capabilities';
import { useExternalAuth } from '@/hooks/useExternalAuth';
import { navigateToUrl } from '@/utils/redirectCurrentTab';
import { useCallback, useRef, useState } from 'react';

export interface UseAccountLogoutResult {
  /** 是否渲染退出入口：oauth-provider 始终 true；ace-gateway 有登出 URL 时为 true。 */
  canLogout: boolean;
  /** 退出执行中（按钮 spinner + disabled）。oauth 形态透传 useExternalAuthStore；ace 形态由本 hook 自管。 */
  isLoggingOut: boolean;
  /** ace 形态退出失败（如登出地址非法/跳转异常）时的人类可读提示；成功或未失败时为 null。 */
  logoutError: string | null;
  /** 退出编排：oauth-provider → POST /auth/logout + 刷新；ace-gateway → 跳转 ACE 登出 URL。 */
  logout: () => Promise<void>;
}

export function useAccountLogout(): UseAccountLogoutResult {
  const { isLoggingOut: oauthIsLoggingOut, logout: oauthLogout } = useExternalAuth();
  const [aceLoggingOut, setAceLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  // 同步防重入：state 更新到下一次渲染之间仍可能被连点，用 ref 兜住同一事件循环内的重复调用。
  const aceLoggingOutRef = useRef(false);
  const strategy = getCapabilities().getLoginStrategy();
  const aceLogoutUrl = getCapabilities().getAceGatewayLogoutUrl();
  const isAce = strategy.status === 'available' && strategy.value === 'ace-gateway';
  // ace-gateway 形态：有登出 URL 时 canLogout=true，缺失时回退 false（兜底安全）
  const canLogout = isAce
    ? aceLogoutUrl.status === 'available' && !!aceLogoutUrl.value
    : strategy.status === 'available' && strategy.value === 'oauth-provider';

  const aceLogout = useCallback(async (): Promise<void> => {
    if (!aceLogoutUrl.value || aceLoggingOutRef.current) return;
    aceLoggingOutRef.current = true;
    setAceLoggingOut(true);
    setLogoutError(null);
    try {
      const currentUrl =
        typeof window !== 'undefined'
          ? `${window.location.origin}${window.location.pathname}${window.location.search}${window.location.hash}`
          : '/';
      // 相对地址按当前 origin 解析；非法地址由 catch 收口，不让异常冒泡打断菜单。
      const url = new URL(
        aceLogoutUrl.value,
        typeof window !== 'undefined' ? window.location.origin : undefined,
      );
      if (!url.searchParams.has('returnUrl')) {
        url.searchParams.set('returnUrl', currentUrl);
      }
      navigateToUrl(url.toString());
    } catch (error) {
      aceLoggingOutRef.current = false;
      setAceLoggingOut(false);
      const detail = error instanceof Error ? error.message : String(error);
      setLogoutError(`退出登录失败：${detail}`);
    }
  }, [aceLogoutUrl.value]);

  return {
    canLogout,
    isLoggingOut: isAce ? aceLoggingOut : oauthIsLoggingOut,
    logoutError,
    logout: isAce ? aceLogout : oauthLogout,
  };
}
