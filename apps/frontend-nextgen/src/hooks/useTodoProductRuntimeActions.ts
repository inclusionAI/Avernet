import { notifySuccess } from '@/components/ui/notify';
import type {
  CompleteTodoStageReviewInput,
  CreateTodoProductInteractionInput,
  TodoProductInteraction,
  TodoRecord,
  TodoStageProgress,
} from '@/domain/todos/models';
import {
  buildSendingInteraction,
  createProductInteractionClientRequestId,
  replaceFailedDraftWithSending,
} from '@/domain/todos/productInteractionDrafts';
import { canInteractWithProductTodo } from '@/domain/todos/status';
import {
  addTodoProductInteraction,
  cancelTodo as cancelTodoRequest,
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
  refreshTodoDetail: () => Promise<void> | void;
  refreshProgress: (expandedStageCode?: string) => Promise<void>;
  refreshProductInteractions: () => Promise<void>;
}

export function useTodoProductRuntimeActions({
  todoId,
  selectedTodo,
  isProductInteractionRuntime,
  onListRefresh,
  refreshTodoDetail,
  refreshProgress,
  refreshProductInteractions,
}: TodoProductRuntimeActionsOptions) {
  const setMutationLoading = useTodoStore((state) => state.setMutationLoading);
  const draftInteractionSeqRef = useRef(0);
  const reviewKeysRef = useRef<Record<string, string>>({});
  const [draftInteractions, setDraftInteractions] = useState<TodoProductInteraction[]>([]);

  useEffect(() => {
    setDraftInteractions([]);
  }, [todoId]);

  const completeStageReview = useCallback(
    async (stage: TodoStageProgress, input: CompleteTodoStageReviewInput) => {
      const stageInstanceId = stage.reviewStageInstanceId ?? stage.stageInstanceId;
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
        await refreshTodoDetail();
        await onListRefresh?.();
        return true;
      } catch (cause) {
        safeReportError(cause, { title: '审核提交失败' });
        await refreshProgress();
        await refreshTodoDetail();
        return false;
      } finally {
        setMutationLoading(false);
      }
    },
    [isProductInteractionRuntime, onListRefresh, refreshTodoDetail, refreshProgress, setMutationLoading, todoId],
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

      const failedDraft = draftInteractions.find(
        (interaction) =>
          interaction.deliveryState === 'failed' &&
          interaction.requestMessage === text &&
          interaction.targetInteractionId === input.replyToInteractionId,
      );
      const clientRequestId =
        input.clientRequestId ?? failedDraft?.clientRequestId ?? createProductInteractionClientRequestId();

      draftInteractionSeqRef.current += 1;
      const draftId = `local-interaction-${draftInteractionSeqRef.current}`;
      const optimisticInteraction = buildSendingInteraction({
        draftId,
        clientRequestId,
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
          clientRequestId,
          message: text,
          replyToInteractionId: input.replyToInteractionId,
        });
        setDraftInteractions((current) => current.map((item) => (item.interactionId === draftId ? interaction : item)));
        notifySuccess('互动已提交');
        setMutationLoading(false);
        void Promise.allSettled([
          Promise.resolve().then(() => refreshTodoDetail()),
          Promise.resolve().then(() => refreshProductInteractions()),
        ]);
        return true;
      } catch (cause) {
        safeReportError(cause, { title: '提交互动失败' });
        setDraftInteractions((current) =>
          current.map((item) =>
            item.interactionId === draftId ? { ...item, deliveryState: 'failed', failureCode: 'submit_failed' } : item,
          ),
        );
        setMutationLoading(false);
        void Promise.resolve().then(() => refreshProductInteractions());
        return false;
      }
    },
    [
      draftInteractions,
      isProductInteractionRuntime,
      refreshTodoDetail,
      refreshProductInteractions,
      selectedTodo,
      setMutationLoading,
      todoId,
    ],
  );

  const cancelTodo = useCallback(async () => {
    if (!todoId || !isProductInteractionRuntime) {
      safeReportError(new Error('当前待办不支持取消'), { title: '取消失败' });
      return false;
    }
    setMutationLoading(true);
    try {
      await cancelTodoRequest(todoId, '人工介入取消');
      notifySuccess('待办已取消');
      await refreshProgress();
      await refreshTodoDetail();
      await onListRefresh?.();
      return true;
    } catch (cause) {
      safeReportError(cause, { title: '取消失败' });
      await refreshProgress();
      await refreshTodoDetail();
      return false;
    } finally {
      setMutationLoading(false);
    }
  }, [isProductInteractionRuntime, onListRefresh, refreshProgress, refreshTodoDetail, setMutationLoading, todoId]);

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
    [isProductInteractionRuntime, onListRefresh, refreshProductInteractions, setMutationLoading, todoId],
  );

  return {
    draftInteractions,
    productInteract,
    productStopInteraction,
    cancelTodo,
    approveStageReview,
    rejectStageReview,
  };
}
