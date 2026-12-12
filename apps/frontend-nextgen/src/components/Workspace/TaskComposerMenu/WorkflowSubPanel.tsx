// @asset-migrated: teamclaw 自研
/** WorkflowSubPanel —— 能力菜单「工作流任务」行的 hover 子面板。
 *
 * 数据来自 `GET /api/workflows/executable`：服务端按搜索词 q 返回当前人与当前 Bot
 * 都可执行的工作流。加载与错误态不渲染可点击的历史行，避免 stale list 误导选择。
 */
import { Button, Input } from '@/components/ui';
import { Search, Workflow } from 'lucide-react';

export interface WorkflowPanelItem {
  workflowId: string;
  title: string;
  command: string;
}

export function WorkflowSubPanel({
  workflows,
  loading,
  error,
  query,
  total,
  hasMore,
  onSearch,
  onLoadMore,
  onPick,
  onRetry,
}: {
  workflows: WorkflowPanelItem[];
  loading: boolean;
  error: string | null;
  query: string;
  total: number;
  hasMore: boolean;
  onSearch: (query: string) => void;
  onLoadMore: () => void;
  onPick: (w: WorkflowPanelItem) => void;
  onRetry: () => void;
}) {
  const showRows = !loading && !error;
  return (
    <div className="flex flex-col gap-1">
      <div className="relative">
        <Search
          aria-hidden="true"
          className="pointer-events-none absolute left-2.5 top-1/2 size-3 -translate-y-1/2 text-muted-foreground"
        />
        <Input
          value={query}
          onChange={(event) => onSearch(event.target.value)}
          placeholder="搜索工作流"
          aria-label="搜索工作流"
          className="h-[28px] rounded-lg pl-8 text-xs"
        />
      </div>
      {loading && <p className="px-3 py-2 text-xs text-muted-foreground">加载中…</p>}
      {error && (
        <div className="flex flex-col gap-1 px-2 py-2">
          <p className="rounded-lg bg-destructive/10 px-2 py-1 text-xs text-destructive">{error}</p>
          <Button variant="outline" onClick={onRetry} className="h-7 rounded-lg text-xs">
            重试
          </Button>
        </div>
      )}
      {showRows && workflows.length === 0 && (
        <p className="px-3 py-2 text-xs text-muted-foreground">
          {query ? '无匹配工作流' : '当前用户和该 Bot 均无可执行工作流'}
        </p>
      )}
      {showRows && (
        <div className="flex max-h-[170px] flex-col gap-1 overflow-y-auto">
          {workflows.map((workflow) => (
            <Button
              key={workflow.workflowId}
              variant="ghost"
              onClick={() => onPick(workflow)}
              className="h-[34px] w-full justify-start gap-1.5 rounded-xl px-2.5 text-left"
            >
              <Workflow aria-hidden="true" className="size-3.5 shrink-0" />
              <span className="min-w-0 flex-1 truncate text-[13px] font-normal text-foreground">{workflow.title}</span>
            </Button>
          ))}
          {hasMore && (
            <Button
              variant="ghost"
              onClick={onLoadMore}
              className="h-[30px] w-full justify-start rounded-xl px-2.5 text-xs text-muted-foreground"
            >
              加载更多（共 {total} 个）
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
