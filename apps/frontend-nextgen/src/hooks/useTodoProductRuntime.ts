import { notifySuccess } from '@/components/ui/notify';
import type {
  CreateTodoProductInteractionInput,
  TodoProductInteraction,
  TodoRecord,
  TodoStageProgress,
} from '@/domain/todos/models';
import {
  EMPTY_PRODUCT_INTERACTION_PAGE,
  buildSendingInteraction,
  replaceFailedDraftWithSending,
} from "@/domain/todos/productInteractionDrafts";
import { canInteractWithProductTodo } from "@/domain/todos/status";
import {
  addTodoProductInteraction,
  completeTodoStageReview,
  loadTodoProductInteractionPage,
  loadTodoProgress,
  stopTodoProductInteraction,
} from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

interface TodoProductRuntimeOptions {
  todoId: string | null;
  selectedTodo: TodoRecord | null;
  hasCurrentDetail: boolean;
  onListRefresh?: () => Promise<void> | void;
}

export function useTodoProductRuntime({
  todoId,
  selectedTodo,
  hasCurrentDetail,
  onListRefresh,
}: TodoProductRuntimeOptions) {
  const storedProgress = useTodoStore((state) => state.progress);
  const storedPage = useTodoStore((state) => state.productInteractionPage);
  const progressLoading = useTodoStore((state) => state.progressLoading);
  const productInteractionLoading = useTodoStore((state) => state.productInteractionLoading);
  const progressError = useTodoStore((state) => state.progressError);
  const productInteractionError = useTodoStore((state) => state.productInteractionError);
  const setProgress = useTodoStore((state) => state.setProgress);
  const setPage = useTodoStore((state) => state.setProductInteractionPage);
  const setProgressLoading = useTodoStore((state) => state.setProgressLoading);
  const setProductInteractionLoading = useTodoStore((state) => state.setProductInteractionLoading);
  const setProgressError = useTodoStore((state) => state.setProgressError);
  const setProductInteractionError = useTodoStore((state) => state.setProductInteractionError);
  const setMutationLoading = useTodoStore((state) => state.setMutationLoading);
  const progressRequestRef = useRef(0);
  const interactionRequestRef = useRef(0);
  const draftInteractionSeqRef = useRef(0);
  const reviewKeysRef = useRef<Record<string, string>>({});
  const [draftInteractions, setDraftInteractions] = useState<TodoProductInteraction[]>([]);

  const progress = hasCurrentDetail && storedProgress?.todoId === todoId ? storedProgress : null;
  const baseProductInteractionPage = hasCurrentDetail ? storedPage : null;
  const productInteractionPage = useMemo(() => {
    if (draftInteractions.length === 0) return baseProductInteractionPage;
    const basePage = baseProductInteractionPage ?? EMPTY_PRODUCT_INTERACTION_PAGE;
    return {
      ...basePage,
      items: [...basePage.items, ...draftInteractions],
    };
  }, [baseProductInteractionPage, draftInteractions]);
  const isProductInteractionRuntime = progress?.runtimeKind === 'product_collet';

  useEffect(() => {
    setDraftInteractions([]);
  }, [todoId]);

  const refreshProductInteractions = useCallback(async () => {
    if (!todoId) return;
    const requestId = ++interactionRequestRef.current;
    setProductInteractionLoading(true);
    setProductInteractionError(null);
    try {
      const page = await loadTodoProductInteractionPage(todoId);
      if (requestId === interactionRequestRef.current) setPage(page);
    } catch (cause) {
      if (requestId !== interactionRequestRef.current) return;
      setPage(null);
      setProductInteractionError(cause instanceof Error ? cause.message : '互动加载失败');
    } finally {
      if (requestId === interactionRequestRef.current) setProductInteractionLoading(false);
    }
  }, [setPage, setProductInteractionError, setProductInteractionLoading, todoId]);

  const refreshProgress = useCallback(
    async (expandedStageCode?: string) => {
      if (!todoId) return;
      const requestId = ++progressRequestRef.current;
      setProgressLoading(true);
      setProgressError(null);
      try {
        const todoProgress = await loadTodoProgress(todoId, {
          expandedStageCode,
          messageLimit: expandedStageCode ? 200 : 50,
        });
        if (requestId === progressRequestRef.current) setProgress(todoProgress);
        if (
          todoProgress.runtimeKind === 'product_collet' ||
          todoProgress.runtimeKind === 'product_runtime_pending'
        ) {
          await refreshProductInteractions();
        } else {
          setPage(null);
          setProductInteractionError(null);
        }
      } catch (cause) {
        if (requestId !== progressRequestRef.current) return;
        setProgress(null);
        setProgressError(cause instanceof Error ? cause.message : '执行进度加载失败');
      } finally {
        if (requestId === progressRequestRef.current) setProgressLoading(false);
      }
    },
    [
      refreshProductInteractions,
      setPage,
      setProductInteractionError,
      setProgress,
      setProgressError,
      setProgressLoading,
      todoId,
    ],
  );

  const approveStageReview = useCallback(
    async (stage: TodoStageProgress) => {
      const stageInstanceId = stage.reviewStageInstanceId;
      if (!todoId || !isProductInteractionRuntime || !stageInstanceId) {
        safeReportError(new Error('当前阶段不支持人工审核'), { title: '审核失败' });
        return false;
      }
      const stageKey = `${stage.code}:${stageInstanceId}`;
      const idempotencyKey = reviewKeysRef.current[stageKey] ?? crypto.randomUUID();
      reviewKeysRef.current[stageKey] = idempotencyKey;
      setMutationLoading(true);
      try {
        await completeTodoStageReview(todoId, stageInstanceId, idempotencyKey);
        delete reviewKeysRef.current[stageKey];
        notifySuccess('审核已通过');
        await refreshProgress();
        await onListRefresh?.();
        return true;
      } catch (cause) {
        safeReportError(cause, { title: '审核提交失败' });
        await refreshProgress();
        return false;
      } finally {
        setMutationLoading(false);
      }
    },
    [
      isProductInteractionRuntime,
      onListRefresh,
      refreshProgress,
      setMutationLoading,
      todoId,
    ],
  );

  const productInteract = useCallback(
    async (input: CreateTodoProductInteractionInput) => {
      if (
        !todoId ||
        !selectedTodo ||
        !isProductInteractionRuntime ||
        !canInteractWithProductTodo(selectedTodo.status)
      ) {
        safeReportError(new Error('当前待办不支持 Product 互动'), { title: '互动失败' });
        return false;
      }
      const text = input.message.trim();
      if (!text) {
        safeReportError(new Error('请输入互动内容'), { title: '互动失败' });
        return false;
      }

      draftInteractionSeqRef.current += 1;
      const draftId = `local-interaction-${draftInteractionSeqRef.current}`;
      const now = new Date().toISOString();
      const optimisticInteraction = buildSendingInteraction({
        draftId,
        todoId,
        actorId: selectedTodo.ownerId || "",
        message: text,
        replyToInteractionId: input.replyToInteractionId,
        createdAt: now,
      });
      setDraftInteractions((current) => replaceFailedDraftWithSending(current, optimisticInteraction));

      setMutationLoading(true);
      try {
        await addTodoProductInteraction(todoId, {
          message: text,
          replyToInteractionId: input.replyToInteractionId,
        });
        // Persistence succeeded; the authoritative interaction list replaces the local bubble.
        setDraftInteractions((current) => current.filter((item) => item.interactionId !== draftId));
        notifySuccess('互动已提交');
        await refreshProductInteractions();
        void refreshProgress();
        await onListRefresh?.();
        return true;
      } catch (cause) {
        safeReportError(cause, { title: '提交互动失败' });
        setDraftInteractions((current) =>
          current.map((item) =>
            item.interactionId === draftId
              ? { ...item, deliveryState: 'failed', failureCode: 'submit_failed' }
              : item,
          ),
        );
        await refreshProductInteractions();
        return false;
      } finally {
        setMutationLoading(false);
      }
    },
    [
      isProductInteractionRuntime,
      onListRefresh,
      refreshProductInteractions,
      refreshProgress,
      selectedTodo,
      setMutationLoading,
      todoId,
    ],
  );

  const productStopInteraction = useCallback(
    async (interactionId: string) => {
      if (!todoId || !isProductInteractionRuntime) {
        safeReportError(new Error('当前待办不支持停止'), { title: '停止失败' });
        return false;
      }
      setMutationLoading(true);
      try {
        await stopTodoProductInteraction(todoId, interactionId);
        notifySuccess('停止请求已提交');
        await refreshProductInteractions();
        await onListRefresh?.();
        return true;
      } catch (cause) {
        safeReportError(cause, { title: '停止失败' });
        await refreshProductInteractions();
        return false;
      } finally {
        setMutationLoading(false);
      }
    },
    [
      isProductInteractionRuntime,
      onListRefresh,
      refreshProductInteractions,
      setMutationLoading,
      todoId,
    ],
  );

  useEffect(
    () => () => {
      progressRequestRef.current += 1;
      interactionRequestRef.current += 1;
    },
    [todoId],
  );

  return {
    progress,
    progressLoading,
    progressError,
    productInteractionPage,
    productInteractionLoading,
    productInteractionError,
    isProductInteractionRuntime,
    refreshProgress,
    refreshProductInteractions,
    productInteract,
    productStopInteraction,
    approveStageReview,
  };
}
