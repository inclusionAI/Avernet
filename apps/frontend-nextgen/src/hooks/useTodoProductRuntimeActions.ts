import { notifySuccess, notifyWarning } from '@/components/ui/notify';
import type {
  CompleteTodoStageReviewInput,
  CreateTodoProductInteractionInput,
  TodoProductInteraction,
  TodoProductInteractionResponseType,
  TodoRecord,
  TodoStageProgress,
} from '@/domain/todos/models';
import {
  buildSendingInteraction,
  replaceFailedDraftWithSending,
} from '@/domain/todos/productInteractionDrafts';
import { canInteractWithProductTodo } from '@/domain/todos/status';
import {
  addTodoProductInteraction,
  completeTodoStageReview,
  stopTodoProductInteraction,
} from '@/services/todos/todoService';
import { useTodoStore } from '@/stores/todoStore';
import { safeReportError } from '@/utils/errorToast';
import { useCallback, useEffect, useRef, useState } from 'react';

interface TodoProductRuntimeActionsOptions {
  todoId: string | null;
  selectedTodo: TodoRecord | null;
  isProductInteractionRuntime: boolean;
  onListRefresh?: () => Promise<void> | void;
  rolloutRevision?: number;
  onExecutionRefreshRequested?: (input: {
    previousRolloutRevision?: number;
    responseType: TodoProductInteractionResponseType;
  }) => Promise<void> | void;
  refreshProgress: (expandedStageCode?: string) => Promise<void>;
  refreshProductInteractions: () => Promise<void>;
}

export function useTodoProductRuntimeActions({
  todoId,
  selectedTodo,
  isProductInteractionRuntime,
  onListRefresh,
  rolloutRevision,
  onExecutionRefreshRequested,
  refreshProgress,
  refreshProductInteractions,
}: TodoProductRuntimeActionsOptions) {
  const setMutationLoading = useTodoStore((state) => state.setMutationLoading);
  const draftInteractionSeqRef = useRef(0);
  const reviewKeysRef = useRef<Record<string, string>>({});
  const [draftInteractions, setDraftInteractions] = useState<TodoProductInteraction[]>([]);

  const isUncertainSubmitError = (cause: unknown): boolean => {
    if (!(cause instanceof Error)) return true;
    const message = cause.message.toLowerCase();
    if (/timeout|timed out|network|failed to fetch|abort/.test(message)) return true;
    const status = (cause as Error & { status?: number; statusCode?: number }).status
      ?? (cause as Error & { statusCode?: number }).statusCode;
    return typeof status === 'number' ? status >= 500 : false;
  };

  useEffect(() => {
    setDraftInteractions([]);
  }, [todoId]);

  const completeStageReview = useCallback(
    async (stage: TodoStageProgress, input: CompleteTodoStageReviewInput) => {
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
        await completeTodoStageReview(todoId, stageInstanceId, idempotencyKey, input);
        delete reviewKeysRef.current[stageKey];
        notifySuccess(input.approved ? '审核已通过' : '审核不通过已提交');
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

  const approveStageReview = useCallback(
    async (stage: TodoStageProgress) => completeStageReview(stage, { approved: true }),
    [completeStageReview],
  );
  const rejectStageReview = useCallback(
    async (stage: TodoStageProgress) => completeStageReview(stage, { approved: false }),
    [completeStageReview],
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
      const optimisticInteraction = buildSendingInteraction({
        draftId,
        todoId,
        actorId: selectedTodo.ownerId || '',
        message: text,
        replyToInteractionId: input.replyToInteractionId,
        createdAt: new Date().toISOString(),
      });
      setDraftInteractions((current) => replaceFailedDraftWithSending(current, optimisticInteraction));

      setMutationLoading(true);
      try {
        const interaction = await addTodoProductInteraction(todoId, {
          message: text,
          replyToInteractionId: input.replyToInteractionId,
        });
        setDraftInteractions((current) => current.filter((item) => item.interactionId !== draftId));
        notifySuccess('互动已提交');
        const responseType = interaction.response?.type;
        const executionRefresh =
          responseType === 'OPTIMIZE' || responseType === 'RE_DO'
            ? onExecutionRefreshRequested?.({
                previousRolloutRevision: rolloutRevision,
                responseType,
              })
            : undefined;
        await Promise.all([
          refreshProductInteractions(),
          refreshProgress(),
          executionRefresh,
        ]);
        await onListRefresh?.();
        return true;
      } catch (cause) {
        if (!isUncertainSubmitError(cause)) {
          safeReportError(cause, { title: '提交互动失败' });
          setDraftInteractions((current) =>
            current.map((item) =>
              item.interactionId === draftId
                ? {
                    ...item,
                    deliveryState: 'failed',
                    failureCode: 'submit_rejected',
                    failureReason:
                      cause instanceof Error ? cause.message : '互动提交失败，请稍后重试。',
                  }
                : item,
            ),
          );
          await refreshProductInteractions();
          return false;
        }

        // A network timeout is not an interaction failure: the record may
        // already exist on the server. Keep the draft in an in-flight state so
        // polling can recover the authoritative state from the persisted page.
        notifyWarning('网络异常，正在确认互动状态');
        await refreshProductInteractions();
        const recovered = useTodoStore
          .getState()
          .productInteractionPage?.items.find(
            (item) =>
              item.interactionId !== draftId &&
              item.requestMessage === text &&
              item.createdAt >= optimisticInteraction.createdAt,
          );
        setDraftInteractions((current) =>
          recovered
            ? current.filter((item) => item.interactionId !== draftId)
            : current.map((item) =>
                item.interactionId === draftId
                  ? { ...item, deliveryState: 'delivery_unknown' }
                  : item,
              ),
        );
        return true;
      } finally {
        setMutationLoading(false);
      }
    },
    [
      isProductInteractionRuntime,
      onExecutionRefreshRequested,
      onListRefresh,
      refreshProductInteractions,
      refreshProgress,
      rolloutRevision,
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

  return {
    draftInteractions,
    productInteract,
    productStopInteraction,
    approveStageReview,
    rejectStageReview,
  };
}
