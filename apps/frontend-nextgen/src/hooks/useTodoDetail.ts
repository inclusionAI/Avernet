import type { TodoProductInteractionResponseType } from '@/domain/todos/models';
import {
  loadTodo,
  loadTodoInteractions,
  reportTodoUserActionInBackground,
} from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useTodoDetailActions } from './useTodoDetailActions';
import { useTodoDetailResources } from './useTodoDetailResources';
import { useTodoMentionBots } from './useTodoMentionBots';
import { useTodoProductRuntime } from './useTodoProductRuntime';

const RUNNING_POLL_INTERVAL_MS = 5_000;

interface RolloutTransition {
  id: number;
  previousRolloutRevision?: number;
}

function sortEvents<T extends { eventSeq: number }>(events: T[]): T[] {
  return [...events].sort((left, right) => left.eventSeq - right.eventSeq);
}

export function useTodoDetail(todoId: string | null, onListRefresh?: () => Promise<void> | void) {
  const storedSelectedTodo = useTodoStore((state) => state.selectedTodo);
  const storedInteractions = useTodoStore((state) => state.interactions);
  const detailLoading = useTodoStore((state) => state.detailLoading);
  const mutationLoading = useTodoStore((state) => state.mutationLoading);
  const storedError = useTodoStore((state) => state.detailError);
  const setSelectedTodo = useTodoStore((state) => state.setSelectedTodo);
  const setInteractions = useTodoStore((state) => state.setInteractions);
  const setProgress = useTodoStore((state) => state.setProgress);
  const setLoading = useTodoStore((state) => state.setDetailLoading);
  const setError = useTodoStore((state) => state.setDetailError);
  const resetDetail = useTodoStore((state) => state.resetDetail);
  const requestRef = useRef(0);
  const loadedTodoIdRef = useRef<string | null>(null);
  const detailEventTodoIdRef = useRef<string | null>(null);
  const transitionSequenceRef = useRef(0);
  const settlingTransitionRef = useRef<number | null>(null);
  const [rolloutTransition, setRolloutTransition] = useState<RolloutTransition | null>(null);

  // Store 是全局详情缓存；换 ID 时先按当前 ID 派生空数据，避免路由先渲染上一个 Todo。
  const selectedTodo = storedSelectedTodo?.todoId === todoId ? storedSelectedTodo : null;
  const hasCurrentDetail = selectedTodo !== null;
  const interactions = hasCurrentDetail ? storedInteractions : [];
  const error = hasCurrentDetail || detailLoading || loadedTodoIdRef.current === todoId ? storedError : null;
  const loading = detailLoading || Boolean(todoId && !hasCurrentDetail && !error);
  const mentionBots = useTodoMentionBots(selectedTodo?.spaceId);
  const resources = useTodoDetailResources(todoId, hasCurrentDetail);

  const refreshDetailRecord = useCallback(async () => {
    if (!todoId) {
      requestRef.current += 1;
      resetDetail();
      return;
    }
    const requestId = ++requestRef.current;
    setLoading(true);
    setError(null);
    try {
      const [todo, todoInteractions] = await Promise.all([loadTodo(todoId), loadTodoInteractions(todoId)]);
      if (requestId !== requestRef.current) return;
      setSelectedTodo(todo);
      setInteractions(sortEvents(todoInteractions));
      if (detailEventTodoIdRef.current !== todoId) {
        detailEventTodoIdRef.current = todoId;
        reportTodoUserActionInBackground({
          eventName: 'todo_detail_view',
          spaceId: todo.spaceId,
          todoId,
        });
      }
    } catch (cause) {
      if (requestId !== requestRef.current) return;
      setError(cause instanceof Error ? cause.message : '待办详情加载失败');
      safeReportError(cause, { title: '待办详情加载失败' });
    } finally {
      if (requestId === requestRef.current) setLoading(false);
    }
  }, [resetDetail, setError, setInteractions, setLoading, setSelectedTodo, todoId]);

  const beginExecutionRefresh = useCallback(
    async ({
      previousRolloutRevision,
    }: {
      previousRolloutRevision?: number;
      responseType: TodoProductInteractionResponseType;
    }) => {
      transitionSequenceRef.current += 1;
      setRolloutTransition({
        id: transitionSequenceRef.current,
        previousRolloutRevision,
      });
      setProgress(null);
      resources.invalidateArtifacts();
      await Promise.all([refreshDetailRecord(), resources.refreshEvents(), resources.refreshArtifacts()]);
    },
    [
      refreshDetailRecord,
      resources.invalidateArtifacts,
      resources.refreshArtifacts,
      resources.refreshEvents,
      setProgress,
    ],
  );

  const productRuntime = useTodoProductRuntime({
    todoId,
    selectedTodo,
    hasCurrentDetail,
    onListRefresh,
    onDetailRefresh: refreshDetailRecord,
    onExecutionRefreshRequested: beginExecutionRefresh,
  });

  const refresh = useCallback(async () => {
    if (!todoId) {
      await refreshDetailRecord();
      return;
    }
    void resources.refreshEvents();
    void resources.refreshArtifacts();
    void productRuntime.refreshProgress();
    await refreshDetailRecord();
  }, [
    productRuntime.refreshProgress,
    refreshDetailRecord,
    resources.refreshArtifacts,
    resources.refreshEvents,
    todoId,
  ]);

  const actions = useTodoDetailActions({ todoId, selectedTodo, refresh, onListRefresh });

  useEffect(() => {
    if (loadedTodoIdRef.current !== todoId) {
      loadedTodoIdRef.current = todoId;
      settlingTransitionRef.current = null;
      setRolloutTransition(null);
      resetDetail();
    }
    void refresh();
    return () => {
      requestRef.current += 1;
    };
  }, [refresh, resetDetail, todoId]);

  const executionIsRunning =
    selectedTodo?.status === 'in_progress' ||
    productRuntime.progress?.status === 'in_progress' ||
    productRuntime.productInteractionPage?.items.some((interaction) =>
      ['sending', 'delivery_unknown', 'cancel_requested'].includes(interaction.deliveryState),
    ) === true ||
    rolloutTransition !== null;

  useEffect(() => {
    if (!todoId || !executionIsRunning) return;
    const timer = setInterval(() => {
      void refresh();
    }, RUNNING_POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [executionIsRunning, refresh, todoId]);

  useEffect(() => {
    if (!rolloutTransition) return;
    const revision = productRuntime.progress?.rolloutRevision;
    const revisionAdvanced =
      revision !== undefined &&
      (rolloutTransition.previousRolloutRevision === undefined || revision > rolloutTransition.previousRolloutRevision);
    if (!revisionAdvanced || settlingTransitionRef.current === rolloutTransition.id) return;

    settlingTransitionRef.current = rolloutTransition.id;
    const transitionId = rolloutTransition.id;
    void Promise.all([
      refreshDetailRecord(),
      resources.refreshEvents(),
      resources.refreshArtifacts(),
      productRuntime.refreshProductInteractions(),
    ]).finally(() => {
      settlingTransitionRef.current = null;
      setRolloutTransition((current) => (current?.id === transitionId ? null : current));
    });
  }, [
    productRuntime.progress?.rolloutRevision,
    productRuntime.refreshProductInteractions,
    refreshDetailRecord,
    resources.refreshArtifacts,
    resources.refreshEvents,
    rolloutTransition,
  ]);

  const rolloutTransitionPending = rolloutTransition !== null;

  return {
    selectedTodo,
    interactions,
    events: resources.events,
    artifacts: rolloutTransitionPending ? [] : resources.artifacts,
    loading,
    eventsLoading: resources.eventsLoading,
    artifactsLoading: resources.artifactsLoading || rolloutTransitionPending,
    mutationLoading,
    error,
    eventsError: resources.eventsError,
    artifactsError: resources.artifactsError,
    progress: rolloutTransitionPending ? null : productRuntime.progress,
    progressLoading: productRuntime.progressLoading || rolloutTransitionPending,
    progressError: productRuntime.progressError,
    productInteractionPage: productRuntime.productInteractionPage,
    productInteractionLoading: productRuntime.productInteractionLoading,
    productInteractionError: productRuntime.productInteractionError,
    isProductInteractionRuntime: productRuntime.isProductInteractionRuntime,
    mentionBots: mentionBots.bots,
    mentionBotsLoading: mentionBots.loading,
    mentionBotsError: mentionBots.error,
    refresh,
    refreshEvents: resources.refreshEvents,
    refreshArtifacts: resources.refreshArtifacts,
    refreshProgress: productRuntime.refreshProgress,
    refreshProductInteractions: productRuntime.refreshProductInteractions,
    readArtifactContent: resources.readArtifactContent,
    interact: actions.interact,
    productInteract: productRuntime.productInteract,
    productStopInteraction: productRuntime.productStopInteraction,
    cancelTodo: productRuntime.cancelTodo,
    approveStageReview: productRuntime.approveStageReview,
    rejectStageReview: productRuntime.rejectStageReview,
    accept: actions.accept,
    cancel: actions.cancel,
  };
}
