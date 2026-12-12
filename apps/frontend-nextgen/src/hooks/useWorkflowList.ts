/**
 * useWorkflowList —— 「+」号工作流菜单的可执行工作流按需加载。
 *
 * 数据只来自 GET /api/workflows/executable。请求范围绑定已验证当前人、认证代次、
 * engine-qualified Bot 与会话；范围变化、搜索和分页都使用 AbortController 与单调
 * generation 双防线，避免旧结果覆盖新会话或 A→B→A 的晚到响应。
 */
import type { WorkflowMenuScope } from '@/services/tasks/taskMapper';
import {
  fetchExecutableWorkflows,
  type ExecutableWorkflowPage,
} from '@/services/tasks/taskService';
import { useCallback, useEffect, useRef, useState } from 'react';

export const WORKFLOW_MENU_PAGE_SIZE = 50;

export interface UseWorkflowListResult {
  workflows: ExecutableWorkflowPage['data'];
  workflowsLoading: boolean;
  workflowsError: string | null;
  workflowQuery: string;
  workflowTotal: number;
  workflowHasMore: boolean;
  /** Only true for an empty-query page 1 that covers the whole result. */
  workflowCoversAll: boolean;
  /** Open the actual workflow submenu (and reopen) and refresh page 1. */
  loadWorkflows: () => Promise<void>;
  searchWorkflows: (query: string) => void;
  loadMoreWorkflows: () => Promise<void>;
  workflowScope: WorkflowMenuScope | null;
}

interface ActiveRequest {
  key: string;
  controller: AbortController;
}

function scopeKey(scope: WorkflowMenuScope | null | undefined): string | null {
  if (!scope) return null;
  return JSON.stringify([scope.userId, scope.authEpoch, scope.botRef, scope.sessionKey]);
}

function mergeRows(existing: ExecutableWorkflowPage['data'], next: ExecutableWorkflowPage['data']): ExecutableWorkflowPage['data'] {
  const rows = new Map(existing.map((row) => [row.workflowId, row]));
  for (const row of next) rows.set(row.workflowId, row);
  return [...rows.values()];
}

export function useWorkflowList(context: { workflowScope?: WorkflowMenuScope } | null): UseWorkflowListResult {
  const scope = context?.workflowScope ?? null;
  const [workflows, setWorkflows] = useState<ExecutableWorkflowPage['data']>([]);
  const [workflowsLoading, setWorkflowsLoading] = useState(false);
  const [workflowsError, setWorkflowsError] = useState<string | null>(null);
  const [workflowQuery, setWorkflowQuery] = useState('');
  const [pagination, setPagination] = useState({ page: 0, total: 0, totalPages: 0 });
  const [coversAll, setCoversAll] = useState(false);
  const activeRequestRef = useRef<ActiveRequest | null>(null);
  const generationRef = useRef(0);
  const scopeRef = useRef(scopeKey(scope));
  const queryRef = useRef('');

  const abortActive = useCallback(() => {
    activeRequestRef.current?.controller.abort();
    activeRequestRef.current = null;
  }, []);

  // Abort the active executable-workflows request when this chat composer unmounts.
  useEffect(() => () => {
    activeRequestRef.current?.controller.abort();
    generationRef.current += 1;
  }, []);

  // Scope changes always invalidate list state. This must not clear composer text or attachments;
  // workflow chips are removed by the owner hook in useTaskExecution.
  useEffect(() => {
    const nextScope = scopeKey(scope);
    if (scopeRef.current === nextScope) return;
    scopeRef.current = nextScope;
    abortActive();
    generationRef.current += 1;
    queryRef.current = '';
    setWorkflows([]);
    setWorkflowsLoading(false);
    setWorkflowsError(null);
    setWorkflowQuery('');
    setPagination({ page: 0, total: 0, totalPages: 0 });
    setCoversAll(false);
  }, [abortActive, scope]);

  const startRequest = useCallback(
    async (request: { page: number; q: string; append: boolean; force: boolean }) => {
      const { page, q, append, force } = request;
      if (!scope) {
        setWorkflows([]);
        setCoversAll(false);
        setWorkflowsError('当前会话无法确认可执行工作流');
        return;
      }
      const key = [scopeKey(scope), q, page].join('|');
      if (!append && !force && activeRequestRef.current?.key === key) return;
      abortActive();
      generationRef.current += 1;
      const requestGeneration = generationRef.current;
      const controller = new AbortController();
      activeRequestRef.current = { key, controller };
      queryRef.current = q;
      setWorkflowQuery(q);
      setWorkflowsError(null);
      setWorkflowsLoading(true);
      if (!append) {
        setWorkflows([]);
        // Invalidate before the async gap so stale full-coverage evidence cannot reconcile empty rows.
        setCoversAll(false);
      }

      try {
        const response: ExecutableWorkflowPage = await fetchExecutableWorkflows({
          botRef: scope.botRef,
          page,
          pageSize: WORKFLOW_MENU_PAGE_SIZE,
          q,
          signal: controller.signal,
        });
        if (generationRef.current !== requestGeneration || activeRequestRef.current?.controller !== controller) return;
        setWorkflows((previous) => (append ? mergeRows(previous, response.data) : response.data));
        setPagination({
          page: response.pagination.page,
          total: response.pagination.total,
          totalPages: response.pagination.totalPages,
        });
        setCoversAll(!q && page === 1 && response.pagination.total <= response.pagination.pageSize);
      } catch (error) {
        const isAbort = error instanceof Error && error.name === 'AbortError';
        if (
          isAbort ||
          generationRef.current !== requestGeneration ||
          activeRequestRef.current?.controller !== controller
        ) return;
        setWorkflows([]);
        setWorkflowsError(error instanceof Error ? error.message : '工作流加载失败');
        setCoversAll(false);
      } finally {
        if (generationRef.current === requestGeneration && activeRequestRef.current?.controller === controller) {
          activeRequestRef.current = null;
          setWorkflowsLoading(false);
        }
      }
    },
    [abortActive, scope],
  );

  const loadWorkflows = useCallback(async () => {
    await startRequest({ page: 1, q: queryRef.current, append: false, force: true });
  }, [startRequest]);

  const searchWorkflows = useCallback(
    (query: string) => {
      const q = query.trim();
      void startRequest({ page: 1, q, append: false, force: false });
    },
    [startRequest],
  );

  const loadMoreWorkflows = useCallback(async () => {
    if (!scope || workflowsLoading) return;
    if (workflows.length >= pagination.total) return;
    void startRequest({ page: pagination.page + 1, q: queryRef.current, append: true, force: false });
  }, [pagination.page, pagination.total, scope, startRequest, workflows.length, workflowsLoading]);

  return {
    workflows,
    workflowsLoading,
    workflowsError,
    workflowQuery,
    workflowTotal: pagination.total,
    workflowHasMore: scope !== null && workflows.length < pagination.total,
    workflowCoversAll: coversAll,
    loadWorkflows,
    searchWorkflows,
    loadMoreWorkflows,
    workflowScope: scope,
  };
}
