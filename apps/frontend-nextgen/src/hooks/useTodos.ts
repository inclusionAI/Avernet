import { notifySuccess } from '@/components/ui/notify';
import type { CreateTodoInput, TodoStatus } from '@/domain/todos/models';
import {
  addTodo,
  loadTodos,
  reportTodoUserActionInBackground,
} from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useRef, useState } from 'react';

const DEFAULT_PAGE = 1;
const DEFAULT_PAGE_SIZE = 10;

interface UseTodosInitialState {
  page?: number;
  pageSize?: number;
  keyword?: string;
  status?: TodoStatus;
  botId?: string;
  templateId?: string;
  relatedUserId?: string;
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
  const [relatedUserId, setRelatedUserIdState] = useState<string | undefined>(initialState?.relatedUserId);
  const requestId = useRef(0);
  const listViewSpaceIdRef = useRef<number | null>(null);
  const searchEventPendingRef = useRef(false);

  const todos = useTodoStore((state) => state.todos);
  const total = useTodoStore((state) => state.total);
  const loading = useTodoStore((state) => state.listLoading);
  const error = useTodoStore((state) => state.listError);
  const mutationLoading = useTodoStore((state) => state.mutationLoading);
  const setTodos = useTodoStore((state) => state.setTodos);
  const setLoading = useTodoStore((state) => state.setListLoading);
  const setError = useTodoStore((state) => state.setListError);
  const setMutationLoading = useTodoStore((state) => state.setMutationLoading);

  const markSearchEventPending = useCallback(() => {
    searchEventPendingRef.current = true;
  }, []);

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
        ...(relatedUserId ? { relatedUserId } : {}),
        page,
        pageSize,
      });
      if (currentRequestId === requestId.current) {
        setTodos(result.items, result.total);
        if (listViewSpaceIdRef.current !== currentSpaceId) {
          listViewSpaceIdRef.current = currentSpaceId;
          reportTodoUserActionInBackground({
            eventName: 'todo_list_view',
            spaceId: currentSpaceId,
          });
        }
        if (searchEventPendingRef.current) {
          searchEventPendingRef.current = false;
          reportTodoUserActionInBackground({
            eventName: 'todo_search',
            spaceId: currentSpaceId,
          });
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
    relatedUserId,
    page,
    pageSize,
    setError,
    setLoading,
    setTodos,
    status,
    templateId,
  ]);

  useEffect(() => {
    if (!initialized || currentSpaceId === undefined) {
      requestId.current += 1;
      setTodos([], 0);
      setLoading(false);
      return undefined;
    }
    void refresh();
    return () => {
      requestId.current += 1;
    };
  }, [currentSpaceId, initialized, refresh, setLoading, setTodos]);

  const setKeyword = useCallback(
    (value: string) => {
      setKeywordState(value);
      markSearchEventPending();
      setPage(DEFAULT_PAGE);
    },
    [markSearchEventPending],
  );

  const setStatus = useCallback(
    (value: TodoStatus | undefined) => {
      setStatusState(value);
      markSearchEventPending();
      setPage(DEFAULT_PAGE);
    },
    [markSearchEventPending],
  );

  const setBotId = useCallback(
    (value: string | undefined) => {
      setBotIdState(value);
      markSearchEventPending();
      setPage(DEFAULT_PAGE);
    },
    [markSearchEventPending],
  );

  const setTemplateId = useCallback(
    (value: string | undefined) => {
      setTemplateIdState(value);
      markSearchEventPending();
      setPage(DEFAULT_PAGE);
    },
    [markSearchEventPending],
  );

  const setRelatedUserId = useCallback(
    (value: string | undefined) => {
      setRelatedUserIdState(value);
      markSearchEventPending();
      setPage(DEFAULT_PAGE);
    },
    [markSearchEventPending],
  );

  const create = useCallback(
    async (input: Omit<CreateTodoInput, 'spaceId'>) => {
      if (currentSpaceId === undefined) {
        safeReportError(new Error('当前空间未就绪'), { title: '创建待办失败' });
        return null;
      }
      setMutationLoading(true);
      try {
        const todo = await addTodo({ ...input, spaceId: currentSpaceId });
        reportTodoUserActionInBackground({
          eventName: 'todo_create_manual',
          spaceId: currentSpaceId,
          todoId: todo.todoId,
        });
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
    relatedUserId,
    loading,
    mutationLoading,
    error,
    setPage,
    setPageSize: (value: number) => {
      setPageSize(value);
      setPage(DEFAULT_PAGE);
    },
    setKeyword,
    setStatus,
    setBotId,
    setTemplateId,
    setRelatedUserId,
    refresh,
    create,
  };
}
