import { Tabs, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import type { PageId } from '@/domain/taskEscortWorkspace/types';

export const pages: {
  id: Exclude<PageId, 'dashboard'>;
  label: string;
}[] = [
  { id: 'runs', label: '运行概览' },
  { id: 'issues', label: '问题与优化' },
  { id: 'experiences', label: '可复用经验' },
  { id: 'workbench', label: '工作台' },
  { id: 'editor', label: '编辑器' },
  { id: 'settings', label: '管理设置' },
];

export function WorkspaceNavigation({ page, navigate }: { page: PageId; navigate: (page: PageId) => void }) {
  return (
    <Tabs
      value={page}
      onValueChange={(value) => {
        const target = pages.find((item) => item.id === value);
        if (target) navigate(target.id);
      }}
      className="workspace-navigation"
    >
      <TabsList
        aria-label="任务护航导航"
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
        {pages.map((item) => (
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
