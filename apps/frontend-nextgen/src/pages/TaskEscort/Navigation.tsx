import { Tabs, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import type { PageId } from '@/domain/taskEscortWorkspace/types';

export const pages: {
  id: PageId;
  label: string;
  /** 管理员专属视图，普通身份不在导航中曝光。 */
  adminOnly?: boolean;
}[] = [
  { id: 'dashboard', label: '数据大盘', adminOnly: true },
  { id: 'runs', label: '运行概览' },
  { id: 'issues', label: '问题与优化' },
  { id: 'experiences', label: '可复用经验' },
  { id: 'workbench', label: '工作台' },
  { id: 'editor', label: '编辑器' },
  { id: 'settings', label: '管理设置' },
];

export function WorkspaceNavigation({
  page,
  navigate,
  showDashboard = false,
}: {
  page: PageId;
  navigate: (page: PageId) => void;
  /** 仅当已确认管理员权限时才展示「数据大盘」，避免普通身份撞无权提示。 */
  showDashboard?: boolean;
}) {
  const visiblePages = pages.filter((item) => !item.adminOnly || showDashboard);
  return (
    <Tabs
      value={page}
      onValueChange={(value) => {
        const target = visiblePages.find((item) => item.id === value);
        if (target) navigate(target.id);
      }}
      className="workspace-navigation"
    >
      <TabsList
        aria-label="工作流导航"
        aria-orientation="horizontal"
        className="workspace-tabs"
        onKeyDown={(event) => {
          if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
          const tabs = Array.from(
            event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]:not(:disabled)'),
          );
          const index = tabs.indexOf(document.activeElement as HTMLButtonElement);
          if (index < 0) return;
          event.preventDefault();
          const next =
            event.key === 'Home'
              ? 0
              : event.key === 'End'
              ? tabs.length - 1
              : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
          tabs[next]?.focus();
          tabs[next]?.click();
        }}
      >
        {visiblePages.map((item) => (
          <TabsTrigger
            key={item.id}
            value={item.id}
            id={`task-escort-tab-${item.id}`}
            aria-controls={`task-escort-panel-${item.id}`}
            tabIndex={page === item.id || (page === 'dashboard' && item.id === 'runs') ? 0 : -1}
            className="workspace-tab"
          >
            {item.label}
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  );
}
