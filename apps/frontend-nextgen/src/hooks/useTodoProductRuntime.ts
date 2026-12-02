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
import { IN_FLIGHT_INTERACTION_STATES } from '@/pages/Lab/Todos/components/product-interaction/interactionConversation';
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
  const interactionRequestRef = useRef(0);
  const wasPollingInteractionsRef = useRef(false);

  const refreshProductInteractions = useCallback(async (options?: { silent?: boolean }) => {
    if (!todoId) return;
    const silent = options?.silent ?? false;
    const requestId = ++interactionRequestRef.current;
    if (!silent) {
      setProductInteractionLoading(true);
      setProductInteractionError(null);
    }
    try {
      const page = await loadTodoProductInteractionPage(todoId);
      if (requestId === interactionRequestRef.current) setPage(page);
    } catch (cause) {
      if (requestId !== interactionRequestRef.current) return;
      if (silent) return;
      setPage(null);
      setProductInteractionError(cause instanceof Error ? cause.message : '互动加载失败');
    } finally {
      if (requestId === interactionRequestRef.current) setProductInteractionLoading(false);
    }
  }, [setPage, setProductInteractionError, setProductInteractionLoading, todoId]);

  const refreshProgress = useCallback(
    (expandedStageCode?: string): Promise<void> => {
      if (!todoId) return Promise.resolve();
      if (!expandedStageCode && progressInFlightRef.current) {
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

  const hasInFlightInteraction = useMemo(() => {
    const items = baseProductInteractionPage?.items ?? [];
    return (
      items.some((interaction) =>
        IN_FLIGHT_INTERACTION_STATES.has(interaction.deliveryState),
      ) ||
      actions.draftInteractions.some((interaction) =>
        IN_FLIGHT_INTERACTION_STATES.has(interaction.deliveryState),
      )
    );
  }, [actions.draftInteractions, baseProductInteractionPage]);

  useEffect(() => {
    if (!todoId || !hasInFlightInteraction) return undefined;
    // The record, not the original HTTP request, is authoritative. Poll the
    // persisted interaction page until every in-flight row reaches a terminal
    // state; a failed poll keeps the last known state untouched.
    const timer = window.setInterval(() => {
      void refreshProductInteractions({ silent: true });
    }, 2000);
    return () => window.clearInterval(timer);
  }, [hasInFlightInteraction, refreshProductInteractions, todoId]);

  useEffect(() => {
    if (hasInFlightInteraction) {
      wasPollingInteractionsRef.current = true;
      return;
    }
    if (!wasPollingInteractionsRef.current) return;
    wasPollingInteractionsRef.current = false;
    void refreshProgress();
    void onListRefresh?.();
  }, [hasInFlightInteraction, onListRefresh, refreshProgress]);

  useEffect(
    () => () => {
      progressRequestRef.current += 1;
      progressInFlightRef.current = null;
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
