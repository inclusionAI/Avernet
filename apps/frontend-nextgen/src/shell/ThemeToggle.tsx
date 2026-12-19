// 侧栏主题切换入口：亮色显示 Moon（切到暗色），暗色显示 Sun（切回亮色）。
// 位置固定在侧栏底部用户区，展开态与折叠态均可见；状态经 useThemeMode 订阅，
// 多个挂载点（展开态 / <lg 抽屉 / 折叠态）保持同步。
import { IconButton } from '@/components/ui';
import { useThemeMode } from '@/hooks/useThemeMode';
import { toggleDark } from '@/styles/theme';
import { Moon, Sun } from 'lucide-react';

interface ThemeToggleProps {
  /** 折叠态 rail 使用 sm 尺寸，与相邻图标按钮对齐。 */
  collapsed?: boolean;
}

export function ThemeToggle({ collapsed = false }: ThemeToggleProps) {
  const mode = useThemeMode();
  const dark = mode === 'dark';

  return (
    <IconButton
      size={collapsed ? 'sm' : 'md'}
      className="text-muted-foreground"
      label={dark ? '切换到亮色模式' : '切换到暗色模式'}
      aria-pressed={dark}
      icon={dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
      onClick={() => {
        toggleDark();
      }}
    />
  );
}
