import { Checkbox } from '@/components/ui/Checkbox';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { TodoSourceWorkItem } from '@/domain/todos/models';
import { Loader2 } from 'lucide-react';

function formatDateTime(value?: string): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

function workItemCategory(category: TodoSourceWorkItem['category']): string {
  if (category === 'req') return '需求';
  if (category === 'bug') return '缺陷';
  return '任务';
}

interface TodoDimaWorkItemTableProps {
  items: TodoSourceWorkItem[];
  selectedIds: string[];
  loading: boolean;
  projectId: string;
  allSelected: boolean;
  someSelected: boolean;
  onToggleAll: (checked: boolean) => void;
  onToggleItem: (item: TodoSourceWorkItem, checked: boolean) => void;
}

export function TodoDimaWorkItemTable({
  items,
  selectedIds,
  loading,
  projectId,
  allSelected,
  someSelected,
  onToggleAll,
  onToggleItem,
}: TodoDimaWorkItemTableProps) {
  const importableCount = items.filter((item) => !item.alreadyImported).length;

  return (
    <section className="min-h-0 min-w-0 flex-1">
      <div className="h-full min-h-[300px] overflow-auto rounded-xl border border-border">
        <table
          aria-label="Dima 工作项列表"
          className="w-full min-w-[780px] border-collapse text-left text-xs"
        >
          <thead className="sticky top-0 z-10 bg-muted/90 text-muted-foreground backdrop-blur">
            <tr>
              <th className="w-12 px-3 py-3">
                <Checkbox
                  checked={allSelected}
                  indeterminate={!allSelected && someSelected}
                  disabled={importableCount === 0}
                  onCheckedChange={onToggleAll}
                  aria-label="选择当前结果"
                />
              </th>
              <th className="px-3 py-3 font-medium">标题</th>
              <th className="w-20 px-3 py-3 font-medium">优先级</th>
              <th className="w-24 px-3 py-3 font-medium">状态</th>
              <th className="w-44 px-3 py-3 font-medium">创建时间</th>
              <th className="w-24 px-3 py-3 font-medium">导入状态</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const imported = item.alreadyImported === true;
              return (
                <tr
                  key={item.id}
                  className={`border-t border-divider hover:bg-muted/20 ${imported ? 'opacity-60' : ''}`}
                >
                  <td className="px-3 py-3 align-top">
                    <Checkbox
                      checked={selectedIds.includes(item.id)}
                      disabled={imported}
                      onCheckedChange={(checked) => onToggleItem(item, checked)}
                      aria-label={imported ? `已导入 ${item.title}` : `选择 ${item.title}`}
                    />
                  </td>
                  <td className="px-3 py-3 align-top">
                    <TooltipProvider delayDuration={300}>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          {item.sourceUrl ? (
                            <a
                              href={item.sourceUrl}
                              target="_blank"
                              rel="noreferrer"
                              className="block max-w-[360px] truncate font-medium text-primary hover:underline"
                            >
                              {item.title}
                            </a>
                          ) : (
                            <span className="block max-w-[360px] truncate font-medium text-foreground">
                              {item.title}
                            </span>
                          )}
                        </TooltipTrigger>
                        <TooltipContent className="max-w-sm whitespace-normal break-words">
                          {item.title}
                        </TooltipContent>
                      </Tooltip>
                    </TooltipProvider>
                    <p className="m-0 mt-1 text-[11px] text-muted-foreground">
                      {workItemCategory(item.category)} · {item.id}
                    </p>
                  </td>
                  <td className="px-3 py-3 align-top text-muted-foreground">{item.priorityName || '—'}</td>
                  <td className="px-3 py-3 align-top text-muted-foreground">
                    {item.alreadyImported ? (
                      <span className="inline-flex items-center rounded-md bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">已导入</span>
                    ) : (
                      item.status || '—'
                    )}
                  </td>
                  <td className="px-3 py-3 align-top text-muted-foreground">{formatDateTime(item.createdAt)}</td>
                  <td className="px-3 py-3 align-top text-muted-foreground">{imported ? '已导入' : '未导入'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {loading ? (
          <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" /> 加载 Dima 工作项中…
          </div>
        ) : null}
        {!loading && projectId && items.length === 0 ? (
          <div className="py-16 text-center text-sm text-muted-foreground">没有符合条件的 Dima 工作项</div>
        ) : null}
        {!loading && !projectId ? (
          <div className="py-16 text-center text-sm text-muted-foreground">请先选择 Dima 空间或项目</div>
        ) : null}
      </div>
    </section>
  );
}
