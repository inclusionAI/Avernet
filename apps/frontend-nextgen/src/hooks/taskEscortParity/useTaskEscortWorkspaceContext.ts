import { useTaskEscortHistory, useTaskEscortLocation } from '@/contexts/TaskEscortNavigationContext';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import type { PageId } from '@/domain/taskEscortWorkspace/types';
import {
  hasWorkspaceTarget,
  readWorkspacePage,
  workspaceNavigationSearch,
  workspaceProductNavigationSearch,
  workspaceSelectionSearch,
} from '@/services/taskEscortParity/workspaceNavigation';
import { readTaskEscortWorkflows } from '@/services/taskEscortParity/workspaceService';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useTaskEscortRead } from './useTaskEscortRead';

interface WorkspaceScope {
  key: string;
  ready: boolean;
  loading?: boolean;
  error?: string;
  userId?: string;
  spaceId?: string;
  retry?: () => void;
}

export function useTaskEscortWorkspaceContext(scope: WorkspaceScope) {
  const history = useTaskEscortHistory();
  const location = useTaskEscortLocation();
  const page = readWorkspacePage(location.search);
  const query = useMemo(() => Object.fromEntries(new URLSearchParams(location.search)), [location.search]);
  // List readiness is identity/space-bound, not workflow-bound: selecting must not reload the list.
  const scopeReady = scope.ready && !!scope.spaceId;
  const listContext: TaskEscortParityContext = {
    scopeKey: scope.key,
    spaceId: scope.spaceId,
    ready: scopeReady,
    userId: scope.userId,
    workflowId: '',
    workflow: null,
    query: {},
    navigate: () => undefined,
    refreshWorkflows: () => undefined,
  };
  const read = useCallback(
    (signal: AbortSignal) => {
      if (!scope.spaceId) throw new Error('未获取到当前空间');
      return readTaskEscortWorkflows(scope.spaceId, signal);
    },
    [scope.spaceId],
  );
  const resource = useTaskEscortRead(listContext, 'workspace-workflows', read);
  const workflows = resource.data ?? [];
  const explicitSelection = query.workflowId !== undefined;
  // An explicit deep-link target must never borrow another workflow's evidence.
  const workflow = explicitSelection
    ? workflows.find((row) => row.id === query.workflowId) ?? null
    : workflows[0] ?? null;
  const selectionError =
    resource.data && explicitSelection && !workflow
      ? '所选工作流不存在或当前身份无权访问，请选择其他工作流或刷新。'
      : undefined;
  const refreshWorkflows = useCallback(() => {
    if (scopeReady) resource.refresh();
    else scope.retry?.();
  }, [scopeReady, scope.retry, resource.refresh]);
  const navigate = useCallback(
    (target: PageId, params?: Record<string, string | undefined>) => {
      // Never capture render-time location: dashboard may navigate then select in a single event.
      const current = history.location;
      const currentId = new URLSearchParams(current.search).get('workflowId');
      const selected =
        currentId && workflows.some((row) => row.id === currentId) ? {} : workflow ? { workflowId: workflow.id } : {};
      const nextId = params?.workflowId;
      const search =
        nextId !== undefined
          ? workspaceSelectionSearch(current.search, nextId, currentId ?? workflow?.id ?? '')
          : current.search;
      history.push(
        `${current.pathname}${workspaceNavigationSearch(search, target, { ...selected, ...params })}${current.hash}`,
      );
    },
    [history, workflows, workflow?.id],
  );
  const setProductNavigation = useCallback(
    (open: boolean) => {
      const current = history.location;
      // Use the normal router transition so dirty editors retain their existing leave guard.
      const search =
        !open && !hasWorkspaceTarget(current.search)
          ? workspaceNavigationSearch(current.search, 'runs')
          : workspaceProductNavigationSearch(current.search, open);
      history.push(`${current.pathname}${search}${current.hash}`);
    },
    [history],
  );
  const pendingCreated = useRef<{ scopeKey: string; userId: string | undefined; spaceId: string | undefined; id: string } | null>(null);
  const openCreatedWorkflow = useCallback(
    (id: string) => {
      pendingCreated.current = { scopeKey: scope.key, userId: scope.userId, spaceId: scope.spaceId, id };
      navigate('editor', { workflowId: id });
    },
    [scope.key, scope.userId, scope.spaceId, navigate],
  );
  useEffect(() => {
    const pending = pendingCreated.current;
    if (!pending) return;
    if (pending.scopeKey !== scope.key || pending.userId !== scope.userId || pending.spaceId !== scope.spaceId) {
      pendingCreated.current = null;
      return;
    }
    if (scopeReady && page === 'editor' && query.workflowId === pending.id) {
      pendingCreated.current = null;
      resource.refresh();
    }
  }, [scope.key, scope.userId, scope.spaceId, scopeReady, page, query.workflowId, resource.refresh]);
  const selectWorkflow = useCallback(
    (id: string) => {
      if (!workflows.some((row) => row.id === id)) return;
      const current = history.location;
      const selectedId = new URLSearchParams(current.search).get('workflowId') ?? workflow?.id ?? '';
      history.push(`${current.pathname}${workspaceSelectionSearch(current.search, id, selectedId)}${current.hash}`);
    },
    [history, workflows, workflow?.id],
  );
  const context: TaskEscortParityContext = {
    scopeKey: scope.key,
    spaceId: scope.spaceId,
    ready: scopeReady && !resource.loading && !resource.error && !!workflow,
    creationReady: scopeReady && !!scope.userId?.trim(),
    loading: (!scopeReady && !!scope.loading) || resource.loading,
    error: !scopeReady ? scope.error : resource.error ?? selectionError,
    userId: scope.userId,
    workflowId: workflow?.id ?? '',
    workflow,
    query,
    navigate,
    refreshWorkflows,
    openCreatedWorkflow,
  };
  // Neither an explicit guide marker nor a missing workflow may turn an unavailable collection
  // into a successful empty state or override an identity/space/selection failure.
  const emptyWorkspace = resource.data?.length === 0 && !explicitSelection;
  const showIntroduction =
    scopeReady &&
    !context.loading &&
    !context.error &&
    !!resource.data &&
    (query.productNavigation === '1' || emptyWorkspace);
  return { context, page, workflows, selectWorkflow, showIntroduction, setProductNavigation };
}
