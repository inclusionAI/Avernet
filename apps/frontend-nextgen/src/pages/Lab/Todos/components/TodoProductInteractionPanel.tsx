import { Button, Textarea } from '@/components/ui';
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

export type ProductInterventionState =
  | { kind: 'none' | 'loading' | 'unavailable' }
  | { kind: 'review' | 'requirement_confirmation'; stage: TodoStageProgress };

interface TodoProductInteractionPanelProps {
  todoId: string;
  interactions: TodoProductInteraction[];
  artifacts: TodoArtifact[];
  canSend: boolean;
  blockingInteractionId?: string;
  canStop?: boolean;
  todoStatus: TodoStatus;
  loading: boolean;
  error: string | null;
  timeline?: TodoProductInteractionTimelineModel;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  onCancelTodo: () => Promise<boolean> | boolean;
  onReadArtifact: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
  onRetry: () => Promise<void> | void;
  onSubmit: (input: CreateTodoProductInteractionInput) => Promise<boolean> | boolean;
  intervention: ProductInterventionState;
  onApproveReview: (stage: TodoStageProgress) => Promise<boolean> | void;
}

type ManualAction = 'cancel' | 'approve';

export function TodoProductInteractionPanel({
  todoId,
  interactions,
  artifacts,
  canSend,
  blockingInteractionId,
  canStop = false,
  todoStatus,
  loading,
  error,
  timeline,
  onCancel,
  onCancelTodo,
  onReadArtifact,
  onRetry,
  onSubmit,
  intervention,
  onApproveReview,
}: TodoProductInteractionPanelProps) {
  const [replyMessage, setReplyMessage] = useState('');
  const [manualAction, setManualAction] = useState<ManualAction | null>(null);
  const [reworkOpen, setReworkOpen] = useState(false);
  const [reworkMessage, setReworkMessage] = useState('');
  const [reworkSubmitting, setReworkSubmitting] = useState(false);
  const latestHumanInteraction = interactions.filter((interaction) => interaction.kind === 'human_message').at(-1);
  const sendDisabled = loading || !canSend || !canInteractWithProductTodo(todoStatus);
  const manualIntervention = intervention.kind === 'review';
  const reviewStage = manualIntervention ? intervention.stage : undefined;
  const manualBusy = loading || manualAction !== null || reworkSubmitting;

  useEffect(() => {
    setReplyMessage('');
    setManualAction(null);
    setReworkOpen(false);
    setReworkMessage('');
  }, [todoId]);

  const submitCancel = async () => {
    if (manualBusy) return;
    setManualAction('cancel');
    try {
      await onCancelTodo();
    } finally {
      setManualAction(null);
    }
  };

  const submitApprove = async () => {
    if (manualBusy || !reviewStage) return;
    setManualAction('approve');
    try {
      await onApproveReview(reviewStage);
    } finally {
      setManualAction(null);
    }
  };

  const submitRework = async () => {
    const text = reworkMessage.trim();
    if (!text || manualBusy) return;
    setReworkSubmitting(true);
    try {
      const accepted = await onSubmit({
        message: text,
        ...(latestHumanInteraction ? { replyToInteractionId: latestHumanInteraction.interactionId } : {}),
      });
      if (accepted) {
        setReworkOpen(false);
        setReworkMessage('');
      }
    } finally {
      setReworkSubmitting(false);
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
      <TodoProductInteractionTimelineView
        timeline={timeline ?? { events: [], sessions: [] }}
        interactions={interactions}
        artifacts={artifacts}
        onReadArtifact={onReadArtifact}
        blockingInteractionId={blockingInteractionId}
        canStop={canStop}
        onCancel={onCancel}
        activeStage={reviewStage}
        renderActiveStageFooter={
          manualIntervention ? (
            <section
              role="region"
              aria-label="人工介入操作"
              className="border-t border-warning/30 bg-warning/5 p-3"
            >
              <div className="flex flex-col gap-3">
                <div className="min-w-0 space-y-1">
                  <div className="text-sm font-medium text-foreground">当前阶段等待人工介入</div>
                  <div className="text-xs text-muted-foreground">
                    请查看本阶段的执行轨迹与产物后，选择取消、通过或退回修改。
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  {canStop ? (
                    <Button
                      type="button"
                      variant="secondary"
                      loading={manualAction === 'cancel'}
                      disabled={manualBusy}
                      onClick={() => void submitCancel()}
                    >
                      取消
                    </Button>
                  ) : null}
                  <Button
                    type="button"
                    loading={manualAction === 'approve'}
                    disabled={manualBusy || !reviewStage}
                    onClick={() => void submitApprove()}
                  >
                    通过
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={manualBusy}
                    aria-expanded={reworkOpen}
                    onClick={() => setReworkOpen((open) => !open)}
                  >
                    退回修改
                  </Button>
                </div>
                {reworkOpen ? (
                  <div className="space-y-2 border-t border-warning/30 pt-3">
                    <Textarea
                      value={reworkMessage}
                      onChange={(event) => setReworkMessage(event.target.value)}
                      placeholder="请填写返工原因，提交后将作为互动消息发送给待办助手"
                      rows={3}
                      disabled={manualBusy}
                      aria-label="返工原因"
                      autoFocus
                    />
                    <div className="flex justify-end">
                      <Button
                        type="button"
                        loading={reworkSubmitting}
                        disabled={manualBusy || !reworkMessage.trim()}
                        onClick={() => void submitRework()}
                      >
                        提交退回
                      </Button>
                    </div>
                  </div>
                ) : null}
              </div>
            </section>
          ) : undefined
        }
        renderReply={
          manualIntervention
            ? undefined
            : () => (
                <ConversationReply
                  value={replyMessage}
                  disabled={sendDisabled}
                  loading={loading}
                  onChange={setReplyMessage}
                  onSend={() => void submitReply()}
                />
              )
        }
      />

      {intervention.kind === 'loading' ? (
        <p className="m-0 rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
          正在确认最新执行状态，暂不展示人工操作。
        </p>
      ) : null}
      {intervention.kind === 'unavailable' ? (
        <p className="m-0 rounded-md border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-warning">
          当前执行状态暂不可用，请重试。
        </p>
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
