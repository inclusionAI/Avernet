import { Button, Card } from '@/components/ui';
import type {
  CreateTodoProductInteractionInput,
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
  canSend: boolean;
  blockingInteractionId?: string;
  todoStatus: TodoStatus;
  loading: boolean;
  error: string | null;
  humanName: string;
  timeline?: TodoProductInteractionTimelineModel;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  onRetry: () => Promise<void> | void;
  onSubmit: (input: CreateTodoProductInteractionInput) => Promise<boolean> | boolean;
  reviewStage?: TodoStageProgress;
  onApproveReview: (stage: TodoStageProgress) => Promise<boolean> | void;
}

export function TodoProductInteractionPanel({
  todoId,
  interactions,
  canSend,
  blockingInteractionId,
  todoStatus,
  loading,
  error,
  humanName,
  timeline,
  onCancel,
  onRetry,
  onSubmit,
  reviewStage,
  onApproveReview,
}: TodoProductInteractionPanelProps) {
  const [replyMessage, setReplyMessage] = useState('');
  const latestInteraction = interactions.at(-1);
  const sendDisabled = loading || !canSend || !canInteractWithProductTodo(todoStatus);

  useEffect(() => {
    setReplyMessage('');
  }, [todoId]);

  const submitReply = async () => {
    const text = replyMessage.trim();
    if (!text || !latestInteraction || sendDisabled) return;

    const submission = onSubmit({
      message: text,
      replyToInteractionId: latestInteraction.interactionId,
    });
    // 乐观提交：输入立即清空，失败后再恢复原文本供用户重试。
    setReplyMessage('');
    const accepted = await submission;
    if (!accepted) setReplyMessage(text);
  };

  return (
    <section role="region" aria-label="Product 待办互动" className="flex flex-col gap-3">
      <TodoProductInteractionTimelineView
        timeline={timeline ?? { events: [], sessions: [] }}
        interactions={interactions}
        blockingInteractionId={blockingInteractionId}
        loading={loading}
        humanName={humanName}
        onCancel={onCancel}
        renderReply={(interaction) =>
          interaction ? (
            <ConversationReply
              value={replyMessage}
              disabled={sendDisabled}
              loading={loading}
              onChange={setReplyMessage}
              onSend={() => void submitReply()}
            />
          ) : null
        }
      />

      {reviewStage?.status === 'reviewing' && reviewStage.reviewStageInstanceId ? (
        <Card className="rounded-xl border-warning/40 bg-warning/5 p-4 shadow-none">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="min-w-0 flex-1 space-y-1">
              <div className="text-sm font-medium text-foreground">
                {reviewStage.name}已完成，等待审核
              </div>
              <div className="text-xs text-muted-foreground">
                {reviewStage.outputs.at(0)?.summary || '请查看阶段产物后确认审核结果。'}
              </div>
            </div>
            <Button
              type="button"
              disabled={loading}
              onClick={() => void onApproveReview(reviewStage)}
            >
              {loading ? '提交中...' : '确认通过'}
            </Button>
          </div>
        </Card>
      ) : null}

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
