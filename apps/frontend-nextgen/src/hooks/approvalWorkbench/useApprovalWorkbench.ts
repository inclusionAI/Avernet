import type { ApprovalSearchParams } from '@/domain/approvalWorkbench';
import { approvalWorkbenchService } from '@/services/approvalWorkbenchService';
import { createApprovalWorkbenchStore } from '@/stores/approvalWorkbenchStore';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useStore } from 'zustand';
import type { ApprovalScope } from './types';
import { useApprovalPrincipal } from './useApprovalPrincipal';

export function useApprovalWorkbench(scope: ApprovalScope) {
  const { workflowId } = scope;
  const auth = useApprovalPrincipal(scope);
  // A new render scope never observes even one frame of the old user's state.
  const store = useMemo(() => createApprovalWorkbenchStore(), [auth.base.token]);
  const state = useStore(store);
  const pending = useRef<{ controller: AbortController; promise: Promise<boolean> } | null>(null);
  const reader = useRef<(() => Promise<boolean>) | null>(null);

  useEffect(() => {
    if (!auth.allowed) return;
    const load = (): Promise<boolean> => {
      if (!auth.isAllowed()) return Promise.resolve(false);
      pending.current?.controller.abort();
      const controller = new AbortController();
      const snapshot = store.getState();
      const version = snapshot.version;
      const params: ApprovalSearchParams = {
        ...snapshot.filters,
        workflowId,
        role: snapshot.role,
        personalStatus: snapshot.tab,
        limit: snapshot.pageSize,
        ...(snapshot.cursors[snapshot.pageIndex] === undefined ? {} : { cursor: snapshot.cursors[snapshot.pageIndex] }),
      };
      const valid = () => auth.isAllowed() && !controller.signal.aborted && store.getState().version === version;
      store.getState().setRead(version, { page: null, isLoading: true, error: null });
      const promise = (async () => {
        try {
          const page = await approvalWorkbenchService.search(params, controller.signal);
          if (!valid()) return false;
          if (page.items.some((row) => row.workflowId !== workflowId)) {
            throw new Error('审批列表与当前工作流不匹配，请刷新后重试。');
          }
          store.getState().setRead(version, { page, isLoading: false, error: null });
          return true;
        } catch (error) {
          if (valid()) store.getState().setRead(version, { page: null, isLoading: false, error });
          return false;
        }
      })();
      pending.current = { controller, promise };
      return promise;
    };
    reader.current = load;
    const unsubscribe = store.subscribe((next, previous) => {
      if (next.version !== previous.version) void load();
    });
    void load();
    return () => {
      unsubscribe();
      pending.current?.controller.abort();
      reader.current = null;
    };
  }, [auth.allowed, auth.isAllowed, store, workflowId]);

  const refresh = useCallback((): Promise<boolean> => {
    if (!auth.isAllowed() || store.getState().version !== state.version || !reader.current)
      return Promise.resolve(false);
    pending.current?.controller.abort();
    store.getState().refresh(); // The synchronous subscription starts the new first-page request.
    return pending.current?.promise ?? Promise.resolve(false);
  }, [auth.isAllowed, state.version, store]);
  const page = auth.allowed ? state.page : null;
  const hasNextPage = Boolean(page?.page.hasMore && page.nextCursor);
  const nextPage = useCallback(() => {
    if (!auth.isAllowed() || store.getState().version !== state.version) return;
    const current = store.getState();
    if (!current.isLoading && current.page?.page.hasMore && current.page.nextCursor) {
      current.nextPage(current.page.nextCursor);
    }
  }, [auth.isAllowed, state.version, store]);
  const previousPage = useCallback(() => {
    if (auth.isAllowed() && store.getState().version === state.version) store.getState().previousPage();
  }, [auth.isAllowed, state.version, store]);
  const setFilters = useCallback(
    (patch: Parameters<typeof state.setFilters>[0]) => {
      if (auth.base.isCurrent()) store.getState().setFilters(patch);
    },
    [auth.base.isCurrent, store],
  );
  const setRole = useCallback(
    (role: typeof state.role) => {
      if (auth.base.isCurrent()) store.getState().setRole(role);
    },
    [auth.base.isCurrent, store],
  );
  const setTab = useCallback(
    (tab: typeof state.tab) => {
      if (auth.base.isCurrent()) store.getState().setTab(tab);
    },
    [auth.base.isCurrent, store],
  );
  const setPageSize = useCallback(
    (size: typeof state.pageSize) => {
      if (auth.base.isCurrent()) store.getState().setPageSize(size);
    },
    [auth.base.isCurrent, store],
  );

  return {
    page,
    items: page?.items ?? [],
    filters: state.filters,
    role: state.role,
    tab: state.tab,
    pageSize: state.pageSize,
    setFilters,
    setRole,
    setTab,
    setPageSize,
    nextPage,
    previousPage,
    hasNextPage,
    hasPreviousPage: state.pageIndex > 0,
    pageIndex: state.pageIndex + 1,
    refresh,
    isLoading: auth.isPrincipalLoading || (auth.allowed && state.isLoading),
    error: auth.principalError ?? (auth.allowed ? state.error : null),
    principal: auth.principal,
    isPrincipalLoading: auth.isPrincipalLoading,
    principalError: auth.principalError,
    retryPrincipal: auth.retryPrincipal,
  };
}
