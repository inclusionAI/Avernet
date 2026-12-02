import type {
  TodoProductInteractionResponseType,
  TodoRecord,
} from '@/domain/todos/models';
import { mergeTodoProgressDetails } from '@/domain/todos/progressMerge';
import { EMPTY_PRODUCT_INTERACTION_PAGE } from '@/domain/todos/productInteractionDrafts';
import {
  loadTodoProductInteractionPage,
  loadTodoProgress,
} from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useTodoProductRuntimeActions } from './useTodoProductRuntimeActions';

interface TodoProductRuntimeOptions {
  todoId: string | null;
  selectedTodo: TodoRecord | null;
  hasCurrentDetail: boolean;
  onListRefresh?: () => Promise<void> | void;
  onExecutionRefreshRequested?: (input: {
    previousRolloutRevision?: number;
    responseType: TodoProductInteractionResponseType;
  }) => Promise<void> | void;
}

export function useTodoProductRuntime({
  todoId,
  selectedTodo,
  hasCurrentDetail,
  onListRefresh,
  onExecutionRefreshRequested,
}: TodoProductRuntimeOptions) {
  const storedProgress = useTodoStore((state) => state.progress);
  const storedPage = useTodoStore((state) => state.productInteractionPage);
  const progressLoading = useTodoStore((state) => state.progressLoading);
  const productInteractionLoading = useTodoStore((state) => state.productInteractionLoading);
  const progressError = useTodoStore((state) => state.progressError);
  const setProgressError = useTodoStore((state) => state.setProgressError);
  const productInteractionError = useTodoStore((state) => state.productInteractionError);
  const setProgress = useTodoStore((state) => state.setProgress);
  const setPage = useTodoStore((state) => state.setProductInteractionPage);
  const setProgressLoading = useTodoStore((state) => state.setProgressLoading);
  const setProductInteractionLoading = useTodoStore((state) => state.setProductInteractionLoading);
  const setProductInteractionError = useTodoStore((state) => state.setProductInteractionError);

  const progressRequestRef = useRef(0);
  const progressInFlightRef = useRef<Promise<void> | null>(null);
  const selectedRolloutRef = useRef<number | undefined>(undefined);
  const interactionRequestRef = useRef(0);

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
    (expandedStageCode?: string, rolloutId?: number): Promise<void> => {
      if (!todoId) return Promise.resolve();
      if (rolloutId !== undefined) selectedRolloutRef.current = rolloutId;
      if (!expandedStageCode && rolloutId === undefined && progressInFlightRef.current) {
        return progressInFlightRef.current;
      }

      const requestId = ++progressRequestRef.current;
      const request = (async () => {
        setProgressLoading(true);
        setProgressError(null);
        try {
          const todoProgress = await loadTodoProgress(todoId, {
            expandedStageCode,
            messageLimit: expandedStageCode ? 200 : 50,
            rolloutId: selectedRolloutRef.current,
          });
          if (requestId !== progressRequestRef.current) return;

          const previousProgress = useTodoStore.getState().progress;
          setProgress(mergeTodoProgressDetails(previousProgress, todoProgress));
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
      })();

      progressInFlightRef.current = request;
      void request.finally(() => {
        if (progressInFlightRef.current === request) progressInFlightRef.current = null;
      });
      return request;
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

  const progress = hasCurrentDetail && storedProgress?.todoId === todoId ? storedProgress : null;
  const baseProductInteractionPage = hasCurrentDetail ? storedPage : null;
  const isProductInteractionRuntime =
    progress?.runtimeKind === 'product_collet' || baseProductInteractionPage !== null;

  const actions = useTodoProductRuntimeActions({
    todoId,
    selectedTodo,
    isProductInteractionRuntime,
    onListRefresh,
    rolloutRevision: progress?.rolloutRevision,
    onExecutionRefreshRequested,
    refreshProgress,
    refreshProductInteractions,
  });

  const productInteractionPage = useMemo(() => {
    if (actions.draftInteractions.length === 0) return baseProductInteractionPage;
    const basePage = baseProductInteractionPage ?? EMPTY_PRODUCT_INTERACTION_PAGE;
    const blockingDraft = [...actions.draftInteractions]
      .reverse()
      .find((interaction) =>
        ['sending', 'delivery_unknown', 'cancel_requested'].includes(
          interaction.deliveryState,
        ),
      );
    return {
      ...basePage,
      items: [...basePage.items, ...actions.draftInteractions],
      canSend: blockingDraft ? false : basePage.canSend,
      blockingInteractionId:
        blockingDraft?.interactionId ?? basePage.blockingInteractionId,
    };
  }, [actions.draftInteractions, baseProductInteractionPage]);

  useEffect(
    () => () => {
      progressRequestRef.current += 1;
      progressInFlightRef.current = null;
      selectedRolloutRef.current = undefined;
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
    productInteract: actions.productInteract,
    productStopInteraction: actions.productStopInteraction,
    approveStageReview: actions.approveStageReview,
    rejectStageReview: actions.rejectStageReview,
  };
}
