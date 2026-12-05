import { Tabs, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { PageId } from '@/domain/taskEscortWorkspace/types';
import { useId } from 'react';

export const pages: {
  id: Exclude<PageId, 'dashboard'>;
  label: string;
  disabledReason?: string;
}[] = [
  { id: 'runs', label: '运行概览' },
  { id: 'issues', label: '问题与优化' },
  { id: 'experiences', label: '可复用经验' },
  { id: 'workbench', label: '工作台', disabledReason: '独立工作台的真实读写能力尚未接入。' },
  { id: 'editor', label: '编辑器' },
  { id: 'settings', label: '管理设置' },
];

export function WorkspaceNavigation({ page, navigate }: { page: PageId; navigate: (page: PageId) => void }) {
  const reasonId = useId();
  // Legacy workbench links still resolve to Issues; they do not enable the independent Workbench.
  const selected = page === 'workbench' ? 'issues' : page;
  const workbench = pages.find((item) => item.id === 'workbench')!;
  return (
    <Tabs
      value={selected}
      onValueChange={(value) => {
        const target = pages.find((item) => item.id === value);
        if (target && !target.disabledReason) navigate(target.id);
      }}
      className="workspace-navigation"
    >
      <TooltipProvider>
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
          {pages.map((item) => {
            const tab = (
              <TabsTrigger
                key={item.id}
                value={item.id}
                id={`task-escort-tab-${item.id}`}
                aria-controls={`task-escort-panel-${item.id}`}
                disabled={!!item.disabledReason}
                aria-describedby={item.disabledReason ? reasonId : undefined}
                tabIndex={selected === item.id || (selected === 'dashboard' && item.id === 'runs') ? 0 : -1}
                className="workspace-tab"
              >
                {item.label}
              </TabsTrigger>
            );
            return item.disabledReason ? (
              <Tooltip key={item.id}>
                <TooltipTrigger asChild>
                  <span className="workspace-tab-unavailable">{tab}</span>
                </TooltipTrigger>
                <TooltipContent>{item.disabledReason}</TooltipContent>
              </Tooltip>
            ) : (
              tab
            );
          })}
        </TabsList>
      </TooltipProvider>
      <p id={reasonId} className="workspace-navigation-reason">
        工作台：{workbench.disabledReason}
      </p>
    </Tabs>
  );
}
