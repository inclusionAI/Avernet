import { Button, Card } from '@/components/ui';
import type {
  CreateTodoProductInteractionInput,
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionTimeline as TodoProductInteractionTimelineModel,
  TodoStageProgress,
  TodoStatus,
} from '@/domain/todos/models';
import { canInteractWithProductTodo } from '@/domain/todos/status';
import { useEffect, useState } from 'react';
import { ConversationReply } from './product-interaction/ConversationReply';
import { TodoProductInteractionTimelineView } from './product-interaction/TodoProductInteractionTimeline';

interface TodoProductInteractionPanelProps {
  todoId: string;
  interactions: TodoProductInteraction[];
  artifacts: TodoArtifact[];
  canSend: boolean;
  blockingInteractionId?: string;
  todoStatus: TodoStatus;
  loading: boolean;
  error: string | null;
  timeline?: TodoProductInteractionTimelineModel;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  onReadArtifact: (
    artifactId: string,
    disposition: 'inline' | 'attachment',
  ) => Promise<Blob>;
  onRetry: () => Promise<void> | void;
  onSubmit: (input: CreateTodoProductInteractionInput) => Promise<boolean> | boolean;
  reviewStage?: TodoStageProgress;
  onApproveReview: (stage: TodoStageProgress) => Promise<boolean> | void;
  onRejectReview: (stage: TodoStageProgress) => Promise<boolean> | void;
}

export function TodoProductInteractionPanel({
  todoId,
  interactions,
  artifacts,
  canSend,
  blockingInteractionId,
  todoStatus,
  loading,
  error,
  timeline,
  onCancel,
  onReadArtifact,
  onRetry,
  onSubmit,
  reviewStage,
  onApproveReview,
  onRejectReview,
}: TodoProductInteractionPanelProps) {
  const [replyMessage, setReplyMessage] = useState('');
  const [reviewAction, setReviewAction] = useState<'approve' | 'reject' | null>(null);
  const latestHumanInteraction = interactions
    .filter((interaction) => interaction.kind === 'human_message')
    .at(-1);
  const sendDisabled = loading || !canSend || !canInteractWithProductTodo(todoStatus);
  const reviewPendingStage =
    reviewStage?.reviewStageInstanceId && reviewStage.status === 'pending_action'
      ? reviewStage
      : undefined;

  useEffect(() => {
    setReplyMessage('');
    setReviewAction(null);
  }, [todoId]);

  const submitReview = async (action: 'approve' | 'reject', stage: TodoStageProgress) => {
    if (reviewAction) return;
    setReviewAction(action);
    try {
      if (action === 'approve') {
        await onApproveReview(stage);
      } else {
        await onRejectReview(stage);
      }
    } finally {
      setReviewAction(null);
    }
  };

  const submitReply = async () => {
    const text = replyMessage.trim();
    if (!text || sendDisabled) return;

    // 乐观提交：先清空输入，避免新互动轮次同步挂载时带回旧文本；失败后恢复供重试。
    // Assistant-only session has no root human interaction yet: submit a first
    // human message instead of silently dropping it for lack of a reply target.
    setReplyMessage('');
    const accepted = await onSubmit(
      latestHumanInteraction
        ? { message: text, replyToInteractionId: latestHumanInteraction.interactionId }
        : { message: text },
    );
    if (!accepted) setReplyMessage(text);
  };

  return (
    <section role="region" aria-label="Product 待办互动" className="flex flex-col gap-3">
      {reviewPendingStage ? (
        <Card className="rounded-xl border-warning/40 bg-warning/5 p-4 shadow-none">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="min-w-0 flex-1 space-y-1">
              <div className="text-sm font-medium text-foreground">
                {reviewPendingStage.name}已完成，等待审核
              </div>
              <div className="text-xs text-muted-foreground">
                {reviewPendingStage.outputs.at(0)?.summary || '请查看阶段产物后确认审核结果。'}
              </div>
            </div>
            <div className="flex shrink-0 gap-2">
              <Button
                type="button"
                variant="secondary"
                loading={reviewAction === 'reject'}
                disabled={reviewAction !== null}
                onClick={() => void submitReview('reject', reviewPendingStage)}
              >
                审核不通过
              </Button>
              <Button
                type="button"
                loading={reviewAction === 'approve'}
                disabled={reviewAction !== null}
                onClick={() => void submitReview('approve', reviewPendingStage)}
              >
                {reviewAction === 'approve' ? '提交中...' : '确认通过'}
              </Button>
            </div>
          </div>
        </Card>
      ) : null}

      <TodoProductInteractionTimelineView
        timeline={timeline ?? { events: [], sessions: [] }}
        interactions={interactions}
        artifacts={artifacts}
        onReadArtifact={onReadArtifact}
        blockingInteractionId={blockingInteractionId}
        onCancel={onCancel}
        renderReply={() => (
          <ConversationReply
            value={replyMessage}
            disabled={sendDisabled}
            loading={loading}
            onChange={setReplyMessage}
            onSend={() => void submitReply()}
          />
        )}
      />

      {error ? (
        <p className="m-0 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
          {error}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="ml-2 h-auto p-0 font-semibold text-destructive underline hover:bg-transparent hover:text-destructive"
            onClick={() => void onRetry()}
          >
            重试
          </Button>
        </p>
      ) : null}
    </section>
  );
}

export { TodoProductInteractionComposer } from './TodoProductInteractionComposer';
