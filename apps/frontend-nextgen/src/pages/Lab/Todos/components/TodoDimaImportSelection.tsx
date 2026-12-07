import { Button } from '@/components/ui/Button';
import type { TodoSourceWorkItem } from '@/domain/todos/models';
import { TodoDimaWorkItemTable } from './TodoDimaWorkItemTable';

interface TodoDimaImportSelectionProps {
  items: TodoSourceWorkItem[];
  selectedIds: string[];
  loading: boolean;
  projectId: string;
  projectCount: number;
  projectsLoading: boolean;
  error: string;
  maxImportCount: number;
  allSelected: boolean;
  someSelected: boolean;
  onReloadProjects: () => void;
  onToggleAll: (checked: boolean) => void;
  onToggleItem: (item: TodoSourceWorkItem, checked: boolean) => void;
}

export function TodoDimaImportSelection({
  items,
  selectedIds,
  loading,
  projectId,
  projectCount,
  projectsLoading,
  error,
  maxImportCount,
  allSelected,
  someSelected,
  onReloadProjects,
  onToggleAll,
  onToggleItem,
}: TodoDimaImportSelectionProps) {
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>
          已选择 <strong className="text-foreground">{selectedIds.length}</strong> / {maxImportCount}
          {projectId ? ` · 当前结果 ${items.length} 条` : ''}
        </span>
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
