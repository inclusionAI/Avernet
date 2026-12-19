import { getTheme, subscribeTheme, type ThemeMode } from '@/styles/theme';
import { useSyncExternalStore } from 'react';

/**
 * 订阅当前主题模式（light / dark）。
 * 与服务端渲染兼容：SSR 快照固定为 light，保证水合前后结构一致。
 */
export function useThemeMode(): ThemeMode {
  return useSyncExternalStore(subscribeTheme, getTheme, () => 'light');
}
