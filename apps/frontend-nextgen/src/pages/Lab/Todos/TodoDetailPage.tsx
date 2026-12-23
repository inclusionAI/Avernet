import { Button, Card, Empty, Spin } from '@/components/ui';
import type { TodoAcceptanceTarget, TodoStageProgress } from '@/domain/todos/models';
import { createProductInteractionClientRequestId } from '@/domain/todos/productInteractionDrafts';
import { canInteractWithTodo } from '@/domain/todos/status';
import { notifySuccess } from '@/components/ui/notify';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import { useSpaceContext } from '@/hooks/useSpaceContext';
import { useTodoDetail } from '@/hooks/useTodoDetail';
import { useLocation, useParams } from '@umijs/max';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { TodoAcceptanceActions } from './components/TodoAcceptanceActions';
import { TodoArtifactList } from './components/TodoArtifactList';
import { TodoDetailHeader } from './components/TodoDetailHeader';
import { TodoDetailTab } from './components/TodoDetailPrimitives';
import { TodoDetailSidebar } from './components/TodoDetailSidebar';
import { TodoDescription } from './components/TodoDescription';
import { TodoInteractionPanel } from './components/TodoInteractionPanel';
import {
  TodoProductInteractionComposer,
  TodoProductInteractionPanel,
  type ProductInterventionState,
  type ProductReworkTransition,
  productReviewStageMatchesTransition,
} from './components/TodoProductInteractionPanel';
import { TodoProgressPanel } from './components/TodoProgressPanel';
import { useTodoDetailParticipants } from './components/useTodoDetailParticipants';
import { useTodoNotificationOpen } from './components/useTodoNotificationOpen';
import { followTodo, unfollowTodo } from '@/services/todos/todoService';
import { safeReportError } from '@/utils/errorToast';
import { readTodoListRouteState, todoListRouteSearch } from './todoListQuery';

type DetailView = 'progress' | 'interactions' | 'artifacts';

function createDecisionId(): string {
  const randomUuid = globalThis.crypto?.randomUUID?.();
  if (randomUuid) return `decision_${randomUuid.replaceAll('-', '')}`;
  return `decision_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
}

/** 独立待办详情页：围绕阶段进度、互动和产物呈现执行过程。 */
export default function TodoDetailPage() {
  const { todoId } = useParams<{ todoId: string }>();
  const location = useLocation();
  const currentSpace = useSpaceContext((state) => state.currentSpace);
  const { identity: humanIdentity } = useHumanIdentity();
  const [view, setView] = useState<DetailView>('progress');
  const [rejectionMode, setRejectionMode] = useState(false);
  const [rejectionMessage, setRejectionMessage] = useState('');
  const [descriptionExpanded, setDescriptionExpanded] = useState(false);
  const [selectedTargets, setSelectedTargets] = useState<TodoAcceptanceTarget[]>([]);
  const [rejectionDecisionId, setRejectionDecisionId] = useState<string | null>(null);
  const approvalDecisionId = useRef<string | null>(null);
  const [reworkTransition, setReworkTransition] = useState<ProductReworkTransition | null>(null);
  const [interactionFocusRequest, setInteractionFocusRequest] = useState(0);
  const [interactionHighlight, setInteractionHighlight] = useState<'composer' | 'intervention' | null>(null);
  const [followLoading, setFollowLoading] = useState(false);
  const composerTargetRef = useRef<HTMLElement | null>(null);
  const composerTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const interventionTargetRef = useRef<HTMLElement | null>(null);
  const interactionHighlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const detail = useTodoDetail(todoId || null);
  useTodoNotificationOpen(todoId, location.search);
  const { owners, ownerBotUserIdMap, botNameMap } = useTodoDetailParticipants(
    detail.selectedTodo?.spaceId,
  );
  const returnSearch = todoListRouteSearch(readTodoListRouteState(location.search));

  const openInteractions = useCallback(() => {
    setView('interactions');
    setInteractionFocusRequest((current) => current + 1);
  }, []);

  const todo = useMemo(() => {
    const selectedTodo = detail.selectedTodo;
    if (!selectedTodo) return null;
    const ownerName =
      selectedTodo.ownerName ||
      (selectedTodo.ownerId ? owners.find((owner) => owner.userId === selectedTodo.ownerId)?.userName : undefined);
    return ownerName ? { ...selectedTodo, ownerName } : selectedTodo;
  }, [detail.selectedTodo, owners]);

  const toggleFollow = useCallback(async () => {
    if (!todo) return;
    setFollowLoading(true);
    try {
      const state = todo.isFollowing
        ? await unfollowTodo(todo.todoId)
        : await followTodo(todo.todoId);
      notifySuccess(state.isFollowing ? '已关注该待办' : '已取消关注');
      await detail.refresh();
    } catch (cause) {
      safeReportError(cause, { title: '关注操作失败' });
    } finally {
      setFollowLoading(false);
    }
  }, [detail, todo]);


  // Todo 状态是异步投影；人工介入操作还必须与最新 Rollout 的 current stage 事实一致。
  const productIntervention = useMemo<ProductInterventionState>(() => {
    if (!todo || todo.status !== 'pending_action') return { kind: 'none' };
    if (!detail.progress) {
      return detail.progressLoading ? { kind: 'loading' } : { kind: 'unavailable' };
    }
    if (detail.progress.runtimeUnavailable) return { kind: 'unavailable' };

    const currentStageCode = detail.progress.currentStageCode;
    const currentStage = currentStageCode
      ? detail.progress.stages.find((stage) => stage.code === currentStageCode)
      : undefined;
    if (!currentStage || !['pending_action', 'reviewing'].includes(currentStage.status)) {
      // 例如退回修改后，新 Rollout 已进入 CREATE/RUNNING，而 Todo 尚未异步恢复为 in_progress。
      return { kind: 'none' };
    }
    if (todo.pendingActionKind === 'requirement_confirmation') {
      return { kind: 'requirement_confirmation', stage: currentStage };
    }
    if (!currentStage.reviewStageInstanceId) return { kind: 'none' };
    return { kind: 'review', stage: currentStage };
  }, [detail.progress, detail.progressError, detail.progressLoading, todo]);

  const canCancel = Boolean(todo?.canCancel);

  const productInteractionHint = useMemo(() => {
    if (!todo || !detail.progress) return undefined;
    const currentStageCode = detail.progress.currentStageCode;
    const currentStage = currentStageCode
      ? detail.progress.stages.find((stage) => stage.code === currentStageCode)
      : undefined;
    if (todo.pendingActionKind === 'requirement_confirmation') {
      const events = detail.productInteractionPage?.timeline.events ?? [];
      const question = events
        .filter((event) => event.eventType === 'clarification_required')
        .filter((event) => event.stageCode?.trim() === currentStage?.code.trim())
        .reverse()
        .find((event) => Boolean(event.clarificationQuestion?.trim()))
        ?.clarificationQuestion
        ?.trim();
      return question ?? currentStage?.blocker?.reason ?? '请确认待办助手的问题后继续互动。';
    }
    if (currentStage?.status !== 'pending_action') return undefined;
    const blocker = currentStage.blocker;
    return (
      blocker?.requestedAction?.trim() ||
      blocker?.reason?.trim() ||
      blocker?.errorCode?.trim()
    );
  }, [detail.productInteractionPage?.timeline, detail.progress, todo]);

  useEffect(() => {
    setRejectionMode(false);
    setRejectionMessage('');
    setDescriptionExpanded(false);
    setSelectedTargets([]);
    setRejectionDecisionId(null);
    setReworkTransition(null);
    setInteractionHighlight(null);
  }, [todoId]);

  useEffect(() => {
    const focus = new URLSearchParams(location.search).get('focus');
    if (focus === 'interaction') openInteractions();
  }, [location.search, openInteractions]);

  useEffect(() => {
    if (view !== 'interactions' || !detail.isProductInteractionRuntime || interactionFocusRequest === 0) return;
    const targetKind = productIntervention.kind === 'review' ? 'intervention' : 'composer';
    const target = targetKind === 'intervention' ? interventionTargetRef.current : composerTargetRef.current;
    if (!target) return;

    target.scrollIntoView?.({
      behavior: globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      block: 'center',
    });
    if (targetKind === 'composer') composerTextareaRef.current?.focus({ preventScroll: true });
    setInteractionHighlight(targetKind);
    if (interactionHighlightTimerRef.current) clearTimeout(interactionHighlightTimerRef.current);
    interactionHighlightTimerRef.current = setTimeout(() => {
      setInteractionHighlight(null);
      interactionHighlightTimerRef.current = null;
    }, 5_000);
  }, [detail.isProductInteractionRuntime, interactionFocusRequest, productIntervention.kind, view]);

  useEffect(
    () => () => {
      if (interactionHighlightTimerRef.current) clearTimeout(interactionHighlightTimerRef.current);
    },
    [],
  );

  useEffect(() => {
    if (!reworkTransition) return;

    const interaction = detail.productInteractionPage?.items.find(
      (item) => item.clientRequestId === reworkTransition.clientRequestId,
    );
    const sourceRolloutRevision = interaction?.expectedRevision ?? reworkTransition.sourceRolloutRevision;
    const currentRolloutRevision = detail.progress?.rolloutRevision;
    const rolloutAdvanced =
      sourceRolloutRevision !== undefined &&
      currentRolloutRevision !== undefined &&
      currentRolloutRevision > sourceRolloutRevision;

    if (productIntervention.kind === 'review') {
      const sameReview = productReviewStageMatchesTransition(reworkTransition, productIntervention.stage);
      if (rolloutAdvanced || !sameReview) {
        setReworkTransition(null);
        return;
      }
    } else if (
      detail.progress &&
      !detail.progress.runtimeUnavailable &&
      (productIntervention.kind === 'none' || productIntervention.kind === 'requirement_confirmation')
    ) {
      setReworkTransition(null);
      return;
    }

    if (!interaction) return;
    const nextStatus =
      interaction.deliveryState === 'failed' || interaction.deliveryState === 'cancelled'
        ? 'failed'
        : interaction.deliveryState !== 'succeeded' || !interaction.response
          ? 'processing'
          : interaction.response.type === 'DO_NOTHING'
            ? 'not_applied'
            : 'settled';
    if (
      nextStatus !== reworkTransition.status ||
      sourceRolloutRevision !== reworkTransition.sourceRolloutRevision
    ) {
      setReworkTransition((current) =>
        current?.clientRequestId === reworkTransition.clientRequestId
          ? { ...current, status: nextStatus, sourceRolloutRevision }
          : current,
      );
    }
  }, [detail.productInteractionPage?.items, detail.progress, productIntervention, reworkTransition]);

  const submitRework = async (stage: TodoStageProgress, message: string) => {
    const clientRequestId = createProductInteractionClientRequestId();
    const transition: ProductReworkTransition = {
      stageCode: stage.code,
      stageInstanceId: stage.stageInstanceId,
      stageRolloutId: stage.stageRolloutId,
      reviewStageInstanceId: stage.reviewStageInstanceId,
      sourceRolloutRevision: detail.progress?.rolloutRevision,
      clientRequestId,
      message,
      status: 'submitting',
    };
    setReworkTransition(transition);
    const accepted = await detail.productInteract({ clientRequestId, message });
    setReworkTransition((current) => {
      if (current?.clientRequestId !== clientRequestId) return current;
      if (!accepted) return { ...current, status: 'failed' };
      return current.status === 'submitting' ? { ...current, status: 'processing' } : current;
    });
    return accepted;
  };

  const beginRejection = () => {
    setRejectionMode(true);
    setRejectionDecisionId((current) => current || createDecisionId());
    setView('interactions');
  };
  const cancelRejection = () => {
    setRejectionMode(false);
    setRejectionMessage('');
    setSelectedTargets([]);
    setRejectionDecisionId(null);
  };
  const toggleRejectionTarget = (target: TodoAcceptanceTarget) => {
    setSelectedTargets((current) => {
      const existing = current.findIndex((item) => item.kind === target.kind && item.id === target.id);
      if (existing >= 0) return current.filter((_, index) => index !== existing);
      return [...current, target];
    });
  };
  const submitRejection = async () => {
    const decisionId = rejectionDecisionId || createDecisionId();
    if (!rejectionDecisionId) setRejectionDecisionId(decisionId);
    const success = await detail.accept({
      decisionId,
      verdict: 'rejected',
      message: rejectionMessage,
      targets: selectedTargets,
    });
    if (success) cancelRejection();
  };
  const approve = async () => {
    const decisionId = approvalDecisionId.current || createDecisionId();
    approvalDecisionId.current = decisionId;
    const success = await detail.accept({ decisionId, verdict: 'approved', targets: [] });
    if (success) approvalDecisionId.current = null;
  };

  // 仅 Context 待办使用旧验收语义；Product 待办的审核入口由互动页的 review 卡片处理。
  const isLegacyAcceptanceRuntime = detail.progress?.runtimeKind === 'legacy_context';

  return (
    <main className="app-scrollbar h-full min-h-0 overflow-y-auto bg-background">
      {detail.loading && !todo ? (
        <Spin tip="加载待办详情中…" className="py-24" />
      ) : detail.error && !todo ? (
        <div className="mx-auto w-full max-w-6xl px-5 py-16">
          <Empty
            title="待办详情加载失败"
            description={detail.error}
            action={
              <Button variant="secondary" onClick={() => void detail.refresh()}>
                重试
              </Button>
            }
          />
        </div>
      ) : todo ? (
        <>
          <TodoDetailHeader
            todo={todo}
            returnSearch={returnSearch}
            canCancel={canCancel}
            cancelling={detail.mutationLoading}
            onCancel={detail.cancel}
            isFollowing={Boolean(todo.isFollowing)}
            followLoading={followLoading}
            onToggleFollow={toggleFollow}
          />

          <div className="mx-auto flex w-full max-w-[1200px] flex-col items-start gap-6 px-4 py-6 sm:px-6 lg:flex-row lg:px-10">
            <div className="min-w-0 flex-1 space-y-5">
              <section aria-label="待办概要">
                <TodoDescription
                  content={todo.description}
                  clamped={!descriptionExpanded && todo.description.length > 240}
                />
                {todo.description.length > 240 ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mt-1 h-auto px-0 text-xs text-primary hover:bg-transparent"
                    onClick={() => setDescriptionExpanded((expanded) => !expanded)}
                  >
                    {descriptionExpanded ? '收起详情' : '展开详情'}
                  </Button>
                ) : null}
              </section>

              <Card className="overflow-hidden rounded-xl border-border shadow-none">
                <div role="group" aria-label="待办详情视图" className="flex items-center border-b border-divider px-5">
                  <TodoDetailTab active={view === 'progress'} onClick={() => setView('progress')}>
                    进度
                  </TodoDetailTab>
                  <TodoDetailTab active={view === 'interactions'} onClick={openInteractions}>
                    互动
                  </TodoDetailTab>
                  <TodoDetailTab active={view === 'artifacts'} onClick={() => setView('artifacts')}>
                    产物 {detail.artifacts.length > 0 ? detail.artifacts.length : ''}
                  </TodoDetailTab>
                </div>

                <div className="px-5 py-4">
                  {view === 'progress' ? (
                    <div className="space-y-5">
                      <TodoProgressPanel
                        progress={detail.progress}
                        ownerBotUserIdMap={ownerBotUserIdMap}
                        botNameMap={botNameMap}
                        loading={detail.progressLoading}
                        error={detail.progressError}
                        onRetry={() => void detail.refreshProgress()}
                        onExpandStage={(stageCode) => detail.refreshProgress(stageCode)}
                      />
                      {todo.status === 'pending_action' && isLegacyAcceptanceRuntime ? (
                        <TodoAcceptanceActions
                          loading={detail.mutationLoading}
                          rejecting={rejectionMode}
                          targets={selectedTargets}
                          onBeginReject={beginRejection}
                          onContinueReject={() => setView('interactions')}
                          onCancelReject={cancelRejection}
                          onApprove={approve}
                        />
                      ) : null}
                    </div>
                  ) : null}

                  {view === 'interactions' && detail.isProductInteractionRuntime ? (
                    <TodoProductInteractionPanel
                      todoId={todoId || ''}
                      interactions={detail.productInteractionPage?.items ?? []}
                      artifacts={detail.productInteractionPage?.artifacts ?? []}
                      blockingInteractionId={detail.productInteractionPage?.blockingInteractionId}
                      loading={detail.mutationLoading}
                      timelineLoading={detail.productInteractionLoading}
                      error={detail.productInteractionError}
                      timeline={detail.productInteractionPage?.timeline}
                      canStop={canCancel}
                      onCancel={detail.productStopInteraction}
                      onCancelTodo={detail.cancelTodo}
                      onReadArtifact={detail.readArtifactContent}
                      onRetry={() => void detail.refreshProductInteractions()}
                      intervention={productIntervention}
                      onApproveReview={detail.approveStageReview}
                      onSubmitRework={submitRework}
                      reworkTransition={reworkTransition}
                      interventionTargetRef={interventionTargetRef}
                      interventionHighlighted={interactionHighlight === 'intervention'}
                    />
                  ) : null}

                  {view === 'interactions' && !detail.isProductInteractionRuntime ? (
                    <TodoInteractionPanel
                      interactions={detail.interactions}
                      events={detail.events}
                      artifacts={detail.artifacts}
                      botId={todo.botId}
                      botName={todo.templateId ? todo.templateName || todo.templateId : todo.botName || todo.botId}
                      humanName={humanIdentity?.displayName || '我'}
                      humanAvatarUrl={humanIdentity?.avatarUrl}
                      enabled={canInteractWithTodo(todo.status)}
                      loading={detail.mutationLoading}
                      mentionBots={detail.mentionBots}
                      mentionBotsLoading={detail.mentionBotsLoading}
                      mentionBotsError={detail.mentionBotsError}
                      rejectionMode={rejectionMode}
                      selectedTargets={selectedTargets}
                      rejectionMessage={rejectionMessage}
                      onToggleTarget={toggleRejectionTarget}
                      onRejectionMessageChange={setRejectionMessage}
                      onCancelRejection={cancelRejection}
                      onSubmitRejection={submitRejection}
                      onReadArtifact={detail.readArtifactContent}
                      onSubmit={detail.interact}
                    />
                  ) : null}

                  {view === 'artifacts' ? (
                    <TodoArtifactList
                      artifacts={detail.artifacts}
                      stages={detail.progress?.stages ?? []}
                      loading={detail.artifactsLoading}
                      error={detail.artifactsError}
                      onRetry={detail.refreshArtifacts}
                      onReadFile={detail.readArtifactContent}
                    />
                  ) : null}
                </div>
              </Card>

              {view === 'interactions' &&
              detail.isProductInteractionRuntime &&
              productIntervention.kind !== 'review' ? (
                <TodoProductInteractionComposer
                  todoId={todoId || ''}
                  canSend={detail.productInteractionPage?.canSend ?? false}
                  todoStatus={todo.status}
                  loading={detail.mutationLoading}
                  onSubmit={detail.productInteract}
                  targetRef={composerTargetRef}
                  textareaRef={composerTextareaRef}
                  highlighted={interactionHighlight === 'composer'}
                  interactionHint={productInteractionHint}
                  interactionHintTone={
                    productInteractionHint && todo.pendingActionKind !== 'requirement_confirmation'
                      ? 'destructive'
                      : 'warning'
                  }
                />
              ) : null}

              {detail.error ? (
                <p className="m-0 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
                  {detail.error}
                </p>
              ) : null}
            </div>

            <TodoDetailSidebar todo={todo} currentSpaceName={currentSpace?.spaceName} />
          </div>
        </>
      ) : null}
    </main>
  );
}
