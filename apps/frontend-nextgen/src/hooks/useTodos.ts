import { notifySuccess } from '@/components/ui/notify';
import type { CreateTodoInput, TodoStatus } from '@/domain/todos/models';
import { addTodo, loadTodos } from '@/services/todos/todoService';
import { reportTodoUsage } from '@/services/todos/todoUsageService';
import { useTodoStore } from '@/stores/todoStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useRef, useState } from 'react';

const DEFAULT_PAGE = 1;
const DEFAULT_PAGE_SIZE = 10;
const SEARCH_SETTLE_MS = 400;

interface UseTodosInitialState {
  page?: number;
  pageSize?: number;
  keyword?: string;
  status?: TodoStatus;
  botId?: string;
  templateId?: string;
  ownerId?: string;
}

interface UseTodosOptions {
  currentSpaceId?: number;
  initialized: boolean;
  initialState?: UseTodosInitialState;
}

export function useTodos({ currentSpaceId, initialized, initialState }: UseTodosOptions) {
  const [page, setPage] = useState(initialState?.page ?? DEFAULT_PAGE);
  const [pageSize, setPageSize] = useState(initialState?.pageSize ?? DEFAULT_PAGE_SIZE);
  const [keyword, setKeywordState] = useState(initialState?.keyword ?? '');
  const [status, setStatusState] = useState<TodoStatus | undefined>(initialState?.status);
  const [botId, setBotIdState] = useState<string | undefined>(initialState?.botId);
  const [templateId, setTemplateIdState] = useState<string | undefined>(initialState?.templateId);
  const [ownerId, setOwnerIdState] = useState<string | undefined>(initialState?.ownerId);
  const requestId = useRef(0);
  const pendingSearch = useRef(false);
  const searchSeq = useRef(0);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const todos = useTodoStore((state) => state.todos);
  const total = useTodoStore((state) => state.total);
  const loading = useTodoStore((state) => state.listLoading);
  const error = useTodoStore((state) => state.listError);
  const mutationLoading = useTodoStore((state) => state.mutationLoading);
  const setTodos = useTodoStore((state) => state.setTodos);
  const setLoading = useTodoStore((state) => state.setListLoading);
  const setError = useTodoStore((state) => state.setListError);
  const setMutationLoading = useTodoStore((state) => state.setMutationLoading);

  const refresh = useCallback(async () => {
    if (currentSpaceId === undefined) {
      setTodos([], 0);
      return;
    }
    const currentRequestId = ++requestId.current;
    setLoading(true);
    setError(null);
    const trimmedKeyword = keyword.trim();
    try {
      const result = await loadTodos({
        spaceId: currentSpaceId,
        ...(trimmedKeyword ? { keyword: trimmedKeyword } : {}),
        ...(status ? { status } : {}),
        ...(botId ? { botId } : {}),
        ...(templateId ? { templateId } : {}),
        ...(ownerId ? { ownerId } : {}),
        page,
        pageSize,
      });
      if (currentRequestId === requestId.current) {
        setTodos(result.items, result.total);
        // A search/filter is one user action even when typing produces several
        // intermediate loads: wait for the query to settle, then report once.
        if (pendingSearch.current && currentSpaceId !== undefined) {
          pendingSearch.current = false;
          const seq = ++searchSeq.current;
          if (searchTimer.current) clearTimeout(searchTimer.current);
          searchTimer.current = setTimeout(() => {
            if (searchSeq.current !== seq) return;
            void reportTodoUsage('search', { spaceId: currentSpaceId });
          }, SEARCH_SETTLE_MS);
        }
      }
    } catch (cause) {
      if (currentRequestId === requestId.current) {
        setError(cause instanceof Error ? cause.message : '待办加载失败');
        safeReportError(cause, { title: '待办加载失败' });
      }
    } finally {
      if (currentRequestId === requestId.current) setLoading(false);
    }
  }, [
    botId,
    currentSpaceId,
    keyword,
    ownerId,
    page,
    pageSize,
    setError,
    setLoading,
    setTodos,
    status,
    templateId,
  ]);

  useEffect(
    () => () => {
      if (searchTimer.current) clearTimeout(searchTimer.current);
    },
    [],
  );

  const markSearchIntent = useCallback(() => {
    pendingSearch.current = true;
    searchSeq.current += 1;
  }, []);

  useEffect(() => {
    if (!initialized || currentSpaceId === undefined) {
      requestId.current += 1;
      setTodos([], 0);
      setLoading(false);
      return;
    }
    void refresh();
    return () => {
      requestId.current += 1;
    };
  }, [currentSpaceId, initialized, refresh, setLoading, setTodos]);

  const setKeyword = useCallback((value: string) => {
    setKeywordState(value);
    setPage(DEFAULT_PAGE);
  }, []);

  const setStatus = useCallback((value: TodoStatus | undefined) => {
    setStatusState(value);
    setPage(DEFAULT_PAGE);
  }, []);

  const setBotId = useCallback((value: string | undefined) => {
    setBotIdState(value);
    setPage(DEFAULT_PAGE);
  }, []);

  const setTemplateId = useCallback((value: string | undefined) => {
    setTemplateIdState(value);
    setPage(DEFAULT_PAGE);
  }, []);

  const setOwnerId = useCallback((value: string | undefined) => {
    setOwnerIdState(value);
    setPage(DEFAULT_PAGE);
  }, []);

  const create = useCallback(
    async (input: Omit<CreateTodoInput, 'spaceId'>) => {
      if (currentSpaceId === undefined) {
        safeReportError(new Error('当前空间未就绪'), { title: '创建待办失败' });
        return null;
      }
      setMutationLoading(true);
      try {
        const todo = await addTodo({ ...input, spaceId: currentSpaceId });
        void reportTodoUsage('create', { spaceId: currentSpaceId });
        notifySuccess('待办已创建，将等待系统自动调度');
        await refresh();
        return todo;
      } catch (cause) {
        safeReportError(cause, { title: '创建待办失败' });
        return null;
      } finally {
        setMutationLoading(false);
      }
    },
    [currentSpaceId, refresh, setMutationLoading],
  );

  return {
    currentSpaceId,
    todos,
    total,
    page,
    pageSize,
    keyword,
    status,
    botId,
    templateId,
    ownerId,
    loading,
    mutationLoading,
    error,
    setPage: (value: number) => {
      pendingSearch.current = false;
      setPage(value);
    },
    setPageSize: (value: number) => {
      pendingSearch.current = false;
      setPageSize(value);
      setPage(DEFAULT_PAGE);
    },
    setKeyword,
    setStatus,
    setBotId,
    setTemplateId,
    setOwnerId,
    markSearchIntent,
    refresh,
    create,
  };
}
