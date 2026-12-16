import { Button, Spin, Textarea } from '@/components/ui';
import type {
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionTimeline as TodoProductInteractionTimelineModel,
  TodoStageProgress,
} from '@/domain/todos/models';
import { cn } from '@/utils/cn';
import type { Ref } from 'react';
import { useEffect, useState } from 'react';
import { TodoProductInteractionTimelineView } from './product-interaction/TodoProductInteractionTimeline';

export type ProductInterventionState =
  | { kind: 'none' | 'loading' | 'unavailable' }
  | { kind: 'review' | 'requirement_confirmation'; stage: TodoStageProgress };

export type ProductReworkTransitionStatus = 'submitting' | 'processing' | 'failed' | 'not_applied' | 'settled';

export interface ProductReworkTransition {
  stageCode: string;
  stageInstanceId: string;
  stageRolloutId?: number;
  reviewStageInstanceId?: string;
  sourceRolloutRevision?: number;
  clientRequestId: string;
  message: string;
  status: ProductReworkTransitionStatus;
}

export function productReviewStageMatchesTransition(
  transition: ProductReworkTransition,
  stage: TodoStageProgress,
): boolean {
  if (transition.stageCode !== stage.code || transition.stageInstanceId !== stage.stageInstanceId) return false;
  if (
    transition.stageRolloutId !== undefined &&
    stage.stageRolloutId !== undefined &&
    transition.stageRolloutId !== stage.stageRolloutId
  ) {
    return false;
  }
  if (
    transition.reviewStageInstanceId !== undefined &&
    stage.reviewStageInstanceId !== undefined &&
    transition.reviewStageInstanceId !== stage.reviewStageInstanceId
  ) {
    return false;
  }
  return true;
}

interface TodoProductInteractionPanelProps {
  todoId: string;
  interactions: TodoProductInteraction[];
  artifacts: TodoArtifact[];
  blockingInteractionId?: string;
  canStop?: boolean;
  loading: boolean;
  timelineLoading: boolean;
  error: string | null;
  timeline?: TodoProductInteractionTimelineModel;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  onCancelTodo: () => Promise<boolean> | boolean;
  onReadArtifact: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
  onRetry: () => Promise<void> | void;
  intervention: ProductInterventionState;
  onApproveReview: (stage: TodoStageProgress) => Promise<boolean> | void;
  onSubmitRework: (stage: TodoStageProgress, message: string) => Promise<boolean> | boolean;
  reworkTransition?: ProductReworkTransition | null;
  interventionTargetRef?: Ref<HTMLElement>;
  interventionHighlighted?: boolean;
}

type ManualAction = 'cancel' | 'approve';

export function TodoProductInteractionPanel({
  todoId,
  interactions,
  artifacts,
  blockingInteractionId,
  canStop = false,
  loading,
  timelineLoading,
  error,
  timeline,
  onCancel,
  onCancelTodo,
  onReadArtifact,
  onRetry,
  intervention,
  onApproveReview,
  onSubmitRework,
  reworkTransition,
  interventionTargetRef,
  interventionHighlighted = false,
}: TodoProductInteractionPanelProps) {
  const [manualAction, setManualAction] = useState<ManualAction | null>(null);
  const [reworkOpen, setReworkOpen] = useState(false);
  const [reworkMessage, setReworkMessage] = useState('');
  const [reworkSubmitting, setReworkSubmitting] = useState(false);
  const manualIntervention = intervention.kind === 'review';
  const reviewStage = manualIntervention ? intervention.stage : undefined;
  const activeReworkTransition =
    reviewStage && reworkTransition && productReviewStageMatchesTransition(reworkTransition, reviewStage)
      ? reworkTransition
      : undefined;
  const transitionBusy =
    activeReworkTransition !== undefined &&
    activeReworkTransition.status !== 'failed' &&
    activeReworkTransition.status !== 'not_applied';
  const manualBusy = loading || manualAction !== null || reworkSubmitting || transitionBusy;
  const timelineHasHistory = Boolean(timeline?.events.length || interactions.length);
  const initialTimelineLoading = timelineLoading && !timeline && interactions.length === 0;
  const showTimeline = !initialTimelineLoading && (timelineHasHistory || Boolean(reviewStage));
  const showEmptyTimeline = !initialTimelineLoading && !showTimeline && !error;

  useEffect(() => {
    setManualAction(null);
    setReworkOpen(false);
    setReworkMessage('');
  }, [todoId]);

  useEffect(() => {
    if (!activeReworkTransition) return;
    if (activeReworkTransition.status === 'failed') {
      setReworkOpen(true);
      setReworkMessage(activeReworkTransition.message);
      return;
    }
    if (activeReworkTransition.status === 'not_applied') {
      setReworkOpen(false);
      setReworkMessage('');
    }
  }, [activeReworkTransition]);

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
    if (!text || manualBusy || !reviewStage) return;
    setReworkSubmitting(true);
    try {
      await onSubmitRework(reviewStage, text);
    } finally {
      setReworkSubmitting(false);
    }
  };

  const renderManualIntervention = (notApplied = false) => (
    <section
      ref={interventionTargetRef}
      role="region"
      aria-label="人工介入操作"
      className={cn(
        'border-t p-3 transition-shadow duration-300',
        notApplied ? 'border-destructive/30 bg-destructive/5' : 'border-warning/30 bg-warning/5',
        interventionHighlighted && 'ring-2 ring-primary/40 ring-inset',
      )}
    >
      {activeReworkTransition && transitionBusy ? (
        <div className="space-y-1">
          <div className="text-sm font-medium text-foreground">
            {activeReworkTransition.status === 'submitting'
              ? '正在提交退回修改…'
              : activeReworkTransition.status === 'processing'
                ? '退回修改已提交，正在确认执行结果…'
                : '退回修改已生效，正在切换到新一轮执行…'}
          </div>
          <p className="m-0 text-xs text-muted-foreground">旧介入操作已停用，请勿重复提交。</p>
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="min-w-0 space-y-1">
            <div className="text-sm font-medium text-foreground">当前阶段等待人工介入</div>
            <div className={cn('text-xs', notApplied ? 'text-destructive' : 'text-muted-foreground')}>
              {notApplied
                ? '待办助手已回复：保持当前方案。当前仍在等待人工处理，可继续选择取消、通过或退回修改。'
                : '请查看本阶段的执行轨迹与产物后，选择取消、通过或退回修改。'}
            </div>
            {activeReworkTransition?.status === 'failed' ? (
              <div className="text-xs text-destructive">退回修改提交失败，已保留填写内容，请重试。</div>
            ) : null}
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
      )}
    </section>
  );

  return (
    <section role="region" aria-label="Product 待办互动" className="flex flex-col gap-3">
      {initialTimelineLoading ? <Spin tip="正在加载互动记录…" className="py-8" /> : null}

      {showTimeline ? (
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
            manualIntervention && activeReworkTransition?.status !== 'not_applied'
              ? renderManualIntervention()
              : undefined
          }
          renderInteractionFooter={(interaction) =>
            manualIntervention &&
            activeReworkTransition?.status === 'not_applied' &&
            interaction.clientRequestId === activeReworkTransition.clientRequestId &&
            interaction.deliveryState === 'succeeded' &&
            interaction.response?.type === 'DO_NOTHING'
              ? renderManualIntervention(true)
              : undefined
          }
        />
      ) : null}

      {showEmptyTimeline ? (
        <p className="m-0 rounded-lg border border-dashed border-border bg-muted/20 px-4 py-8 text-center text-sm text-muted-foreground">
          暂无互动记录，任务执行动态将在这里展示。
        </p>
      ) : null}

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
