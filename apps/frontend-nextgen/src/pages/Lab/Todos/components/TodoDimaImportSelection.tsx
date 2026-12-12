import { Button } from '@/components/ui/Button';
import { Segmented } from '@/components/ui/Segmented';
import type { TodoSourceWorkItem } from '@/domain/todos/models';
import { TodoDimaWorkItemTable } from './TodoDimaWorkItemTable';

export type DimaImportStatusFilter = 'all' | 'unimported' | 'imported';

export interface DimaImportStatusCounts {
  all: number;
  unimported: number;
  imported: number;
}

interface TodoDimaImportSelectionProps {
  items: TodoSourceWorkItem[];
  selectedIds: string[];
  statusFilter: DimaImportStatusFilter;
  statusCounts: DimaImportStatusCounts;
  loading: boolean;
  projectId: string;
  projectCount: number;
  projectsLoading: boolean;
  error: string;
  maxImportCount: number;
  allSelected: boolean;
  someSelected: boolean;
  onReloadProjects: () => void;
  onStatusFilterChange: (value: DimaImportStatusFilter) => void;
  onToggleAll: (checked: boolean) => void;
  onToggleItem: (item: TodoSourceWorkItem, checked: boolean) => void;
}

export function TodoDimaImportSelection({
  items,
  selectedIds,
  statusFilter,
  statusCounts,
  loading,
  projectId,
  projectCount,
  projectsLoading,
  error,
  maxImportCount,
  allSelected,
  someSelected,
  onReloadProjects,
  onStatusFilterChange,
  onToggleAll,
  onToggleItem,
}: TodoDimaImportSelectionProps) {
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <div className="flex flex-wrap items-center gap-2">
          <span>
            已选择 <strong className="text-foreground">{selectedIds.length}</strong> / {maxImportCount}
            {projectId ? ` · 当前结果 ${items.length} 条` : ''}
          </span>
          {projectId ? (
            <Segmented<DimaImportStatusFilter>
              aria-label="Dima 导入状态筛选"
              value={statusFilter}
              options={[
                { value: 'all', label: `全部 ${statusCounts.all}` },
                { value: 'unimported', label: `未导入 ${statusCounts.unimported}` },
                { value: 'imported', label: `已导入 ${statusCounts.imported}` },
              ]}
              onChange={onStatusFilterChange}
              className="shrink-0"
            />
          ) : null}
        </div>
        {projectCount === 0 && !projectsLoading && error ? (
          <Button variant="outline" size="sm" onClick={onReloadProjects}>
            重新加载项目
          </Button>
        ) : null}
      </div>
      {error ? (
        <div role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
          {error}
        </div>
      ) : null}
      <TodoDimaWorkItemTable
        items={items}
        selectedIds={selectedIds}
        loading={loading}
        projectId={projectId}
        allSelected={allSelected}
        someSelected={someSelected}
        onToggleAll={onToggleAll}
        onToggleItem={onToggleItem}
      />
    </>
  );
}
