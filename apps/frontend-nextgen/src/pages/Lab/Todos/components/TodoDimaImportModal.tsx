import { Modal, ModalContent, ModalDescription, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { notifySuccess, notifyWarning } from '@/components/ui/notify';
import type {
  DimaImportResult,
  TodoExecutor,
  TodoExecutorOption,
  TodoOwner,
  TodoSourceProject,
  TodoSourceWorkItem,
} from '@/domain/todos/models';
import {
  importTodoDimaItems,
  loadTodoSourceProjects,
  loadTodoSourceWorkItems,
} from '@/services/todos/todoService';
import { reportTodoUsage } from '@/services/todos/todoUsageService';
import { safeReportError } from '@/utils/errorToast';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useTodoDimaDrafts } from './useTodoDimaDrafts';
import { TodoDimaImportFilters } from './TodoDimaImportFilters';
import { TodoDimaImportActions } from './TodoDimaImportActions';
import {
  TodoDimaImportSelection,
  type DimaImportStatusCounts,
  type DimaImportStatusFilter,
} from './TodoDimaImportSelection';

interface TodoDimaImportModalProps {
  open: boolean;
  spaceId?: number;
  executorOptions: TodoExecutorOption[];
  owners: TodoOwner[];
  /** 当前登录操作人；每次打开弹窗都以此作为「本批次负责人」默认值，不复用上次选择。 */
  currentOwner?: TodoOwner;
  onOpenChange: (open: boolean) => void;
  onImported: () => void | Promise<void>;
}

const MAX_IMPORT_COUNT = 20;

export function TodoDimaImportModal({
  open,
  spaceId,
  executorOptions,
  owners,
  currentOwner,
  onOpenChange,
  onImported,
}: TodoDimaImportModalProps) {
  const [projects, setProjects] = useState<TodoSourceProject[]>([]);
  const [projectId, setProjectId] = useState('');
  const [workItems, setWorkItems] = useState<TodoSourceWorkItem[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState<DimaImportStatusFilter>('all');
  const [executor, setExecutor] = useState<TodoExecutor>();
  const [ownerId, setOwnerId] = useState('');
  const [ownerTouched, setOwnerTouched] = useState(false);
  const [projectsLoading, setProjectsLoading] = useState(false);
  const [workItemsLoading, setWorkItemsLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [results, setResults] = useState<DimaImportResult[]>([]);
  const generation = useRef(0);
  const { loadDraft, resetDrafts } = useTodoDimaDrafts(generation);

  // 负责人候选只用空间内有权限的成员；默认值优先当前登录操作人。
  const defaultOwnerId = currentOwner?.userId ?? owners[0]?.userId ?? '';

  const resetExecutorAndOwner = () => {
    const firstExecutor = executorOptions[0];
    setExecutor(
      firstExecutor
        ? {
            type: firstExecutor.type,
            id: firstExecutor.id,
            ...(firstExecutor.revisionId ? { revisionId: firstExecutor.revisionId } : {}),
          }
        : undefined,
    );
    setOwnerTouched(false);
    setOwnerId(defaultOwnerId);
  };

  const loadProjects = async () => {
    const request = ++generation.current;
    setProjectsLoading(true);
    setError('');
    try {
      const items = await loadTodoSourceProjects();
      if (request !== generation.current) return;
      setProjects(items);
    } catch (cause) {
      if (request !== generation.current) return;
      setProjects([]);
      setError('Dima 空间与项目加载失败，请重试。');
      safeReportError(cause, { title: 'Dima 项目加载失败' });
    } finally {
      if (request === generation.current) setProjectsLoading(false);
    }
  };

  useEffect(() => {
    generation.current += 1;
    if (!open) {
      // 关闭时立即回到默认负责人，避免下次打开的首帧短暂显示上一次的手选结果。
      setOwnerId(defaultOwnerId);
      return;
    }
    setProjects([]);
    setProjectId('');
    setWorkItems([]);
    setSelectedIds([]);
    setStatusFilter('all');
    resetDrafts();
    setQuery('');
    setResults([]);
    setError('');
    resetExecutorAndOwner();
    void loadProjects();
  }, [open]);

  useEffect(() => {
    if (!open || executor || !executorOptions[0]) return;
    const first = executorOptions[0];
    setExecutor({ type: first.type, id: first.id, ...(first.revisionId ? { revisionId: first.revisionId } : {}) });
  }, [executor, executorOptions, open]);

  useEffect(() => {
    // 身份或成员列表晚到时，只要用户还没手动改过负责人，就跟随最新默认值。
    if (!open || ownerTouched || !defaultOwnerId) return;
    setOwnerId(defaultOwnerId);
  }, [open, ownerTouched, defaultOwnerId]);

  const changeProject = async (nextProjectId: string) => {
    if (!spaceId) {
      setError('请先选择待办所在空间。');
      return;
    }
    const request = ++generation.current;
    setProjectId(nextProjectId);
    setWorkItems([]);
    setSelectedIds([]);
    setStatusFilter('all');
    resetDrafts();
    setResults([]);
    setError('');
    setWorkItemsLoading(true);
    try {
      const items = await loadTodoSourceWorkItems(nextProjectId, { spaceId });
      if (request !== generation.current) return;
      setWorkItems(items);
    } catch (cause) {
      if (request !== generation.current) return;
      setError('Dima 工作项加载失败，请重试。');
      safeReportError(cause, { title: 'Dima 工作项加载失败' });
    } finally {
      if (request === generation.current) setWorkItemsLoading(false);
    }
  };

  const toggleItem = (item: TodoSourceWorkItem, checked: boolean) => {
    if (item.alreadyImported) return;
    if (checked && !selectedIds.includes(item.id)) {
      if (selectedIds.length >= MAX_IMPORT_COUNT) {
        notifyWarning(`单次最多导入 ${MAX_IMPORT_COUNT} 个 Dima 工作项`);
        return;
      }
      setSelectedIds((current) => [...current, item.id]);
      void loadDraft(item);
      return;
    }
    if (!checked) setSelectedIds((current) => current.filter((id) => id !== item.id));
  };

  const searchedItems = useMemo(() => {
    const keyword = query.trim().toLocaleLowerCase();
    if (!keyword) return workItems;
    return workItems.filter(
      (item) => item.title.toLocaleLowerCase().includes(keyword) || item.id.toLocaleLowerCase().includes(keyword),
    );
  }, [query, workItems]);

  const statusCounts = useMemo<DimaImportStatusCounts>(() => {
    const imported = searchedItems.filter((item) => item.alreadyImported).length;
    return {
      all: searchedItems.length,
      unimported: searchedItems.length - imported,
      imported,
    };
  }, [searchedItems]);

  const visibleItems = useMemo(() => {
    if (statusFilter === 'imported') {
      return searchedItems.filter((item) => item.alreadyImported);
    }
    if (statusFilter === 'unimported') {
      return searchedItems.filter((item) => !item.alreadyImported);
    }
    return searchedItems;
  }, [searchedItems, statusFilter]);

  const importableVisibleItems = visibleItems.filter((item) => !item.alreadyImported);
  const allVisibleSelected = importableVisibleItems.length > 0 && importableVisibleItems.every((item) => selectedIds.includes(item.id));
  const someVisibleSelected = importableVisibleItems.some((item) => selectedIds.includes(item.id));
  const toggleVisibleItems = (checked: boolean) => {
    if (!checked) {
      const visibleIds = new Set(importableVisibleItems.map((item) => item.id));
      setSelectedIds((current) => current.filter((id) => !visibleIds.has(id)));
      return;
    }
    const additions = importableVisibleItems.filter((item) => !selectedIds.includes(item.id));
    const remaining = Math.max(0, MAX_IMPORT_COUNT - selectedIds.length);
    const accepted = additions.slice(0, remaining);
    if (accepted.length < additions.length) notifyWarning(`单次最多导入 ${MAX_IMPORT_COUNT} 个 Dima 工作项`);
    setSelectedIds((current) => [...current, ...accepted.map((item) => item.id)]);
    accepted.forEach((item) => void loadDraft(item));
  };

  const selectedOwner = owners.find((owner) => owner.userId === ownerId);
  const submit = async () => {
    if (!spaceId || !executor || !selectedOwner || selectedIds.length === 0) return;
    setSubmitting(true);
    setError('');
    setResults([]);
    try {
      const selectedItems = selectedIds
        .map((id) => workItems.find((item) => item.id === id))
        .filter((item): item is TodoSourceWorkItem => item !== undefined && !item.alreadyImported);
      const resolvedDrafts = await Promise.all(selectedItems.map((item) => loadDraft(item)));
      if (resolvedDrafts.some((draft) => !draft)) {
        setError('部分 Dima 工作项详情加载失败，请重试后再导入。');
        return;
      }
      const imported = await importTodoDimaItems({
        spaceId,
        executor,
        owner: selectedOwner,
        items: resolvedDrafts.map((draft) => ({
          title: draft!.title,
          description: draft!.description,
          source: {
            type: 'dima',
            containerId: draft!.projectId,
            itemId: draft!.workItemId,
            ...(draft!.sourceUrl ? { url: draft!.sourceUrl } : {}),
            ...(draft!.sourceUpdatedAt ? { updatedAt: draft!.sourceUpdatedAt } : {}),
            metadata: draft!.metadata,
          },
        })),
      });
      setResults(imported);
      const importedCount = imported.filter((item) => item.status === 'imported').length;
      const duplicateCount = imported.filter((item) => item.status === 'duplicate').length;
      const failedCount = imported.filter((item) => item.status === 'failed').length;
      if (importedCount > 0) {
        // One batch is one import action regardless of how many items succeeded.
        void reportTodoUsage('dima_import', { spaceId });
        notifySuccess(`已导入 ${importedCount} 个 Dima 工作项，待办列表已刷新`);
        await onImported();
      }
      if (duplicateCount > 0 || failedCount > 0) {
        notifyWarning(`重复 ${duplicateCount} 个，失败 ${failedCount} 个`);
      }
      if (importedCount + duplicateCount > 0) {
        onOpenChange(false);
      }
    } catch (cause) {
      setError('Dima 工作项导入失败，请重试。');
      safeReportError(cause, { title: 'Dima 导入失败' });
    } finally {
      setSubmitting(false);
    }
  };

  const importedCount = results.filter((item) => item.status === 'imported').length;
  const duplicateCount = results.filter((item) => item.status === 'duplicate').length;
  const failedCount = results.filter((item) => item.status === 'failed').length;

  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      <ModalContent size="full" className="flex h-[80vh] max-w-[920px] flex-col" aria-describedby={undefined}>
        <ModalHeader>
          <ModalTitle>从 Dima 导入</ModalTitle>
          <ModalDescription>
            支持搜索、按项目筛选、多选批量导入为待办。单次最多 {MAX_IMPORT_COUNT} 个。
          </ModalDescription>
        </ModalHeader>

        <div className="flex min-h-0 flex-1 flex-col gap-3">
          <TodoDimaImportFilters
            projects={projects}
            projectId={projectId}
            projectsLoading={projectsLoading}
            query={query}
            executorOptions={executorOptions}
            executor={executor}
            owners={owners}
            ownerId={ownerId}
            onProjectChange={(value) => void changeProject(value)}
            onQueryChange={setQuery}
            onExecutorChange={setExecutor}
            onOwnerChange={(value) => {
              setOwnerTouched(true);
              setOwnerId(value);
            }}
          />

          <TodoDimaImportSelection
            items={visibleItems}
            selectedIds={selectedIds}
            loading={workItemsLoading}
            projectId={projectId}
            projectCount={projects.length}
            projectsLoading={projectsLoading}
            statusFilter={statusFilter}
            statusCounts={statusCounts}
            error={error}
            maxImportCount={MAX_IMPORT_COUNT}
            allSelected={allVisibleSelected}
            someSelected={someVisibleSelected}
            onReloadProjects={() => void loadProjects()}
            onStatusFilterChange={setStatusFilter}
            onToggleAll={toggleVisibleItems}
            onToggleItem={toggleItem}
          />
        </div>

        <TodoDimaImportActions
          resultCount={results.length}
          importedCount={importedCount}
          duplicateCount={duplicateCount}
          failedCount={failedCount}
          submitting={submitting}
          spaceId={spaceId}
          selectedCount={selectedIds.length}
          executor={executor}
          owner={selectedOwner}
          onClose={() => onOpenChange(false)}
          onSubmit={() => void submit()}
        />
      </ModalContent>
    </Modal>
  );
}
