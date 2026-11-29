import { Button, Card, Empty, Spin } from '@/components/ui';
import type { BotDomain } from '@/domain/botWorkshop';
import type { TodoAcceptanceTarget, TodoOwner } from '@/domain/todos/models';
import { canInteractWithTodo } from '@/domain/todos/status';
import { useHumanIdentity } from '@/hooks/useHumanIdentity';
import { useSpaceContext } from '@/hooks/useSpaceContext';
import { useTodoDetail } from '@/hooks/useTodoDetail';
import { loadTodoBots, loadTodoOwners } from '@/services/todos/todoService';
import { safeReportError } from '@/utils/errorToast';
import { useLocation, useParams } from '@umijs/max';
import { useEffect, useMemo, useRef, useState } from 'react';
import { TodoAcceptanceActions } from './components/TodoAcceptanceActions';
import { TodoArtifactList } from './components/TodoArtifactList';
import { TodoDetailTab } from './components/TodoDetailPrimitives';
import { TodoDetailHeader } from './components/TodoDetailHeader';
import { TodoDetailSidebar } from './components/TodoDetailSidebar';
import { TodoInteractionPanel } from './components/TodoInteractionPanel';
import { TodoProductInteractionComposer, TodoProductInteractionPanel } from './components/TodoProductInteractionPanel';
import { TodoProgressPanel } from './components/TodoProgressPanel';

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
  const [selectedTargets, setSelectedTargets] = useState<TodoAcceptanceTarget[]>([]);
  const [rejectionDecisionId, setRejectionDecisionId] = useState<string | null>(null);
  const approvalDecisionId = useRef<string | null>(null);
  const detail = useTodoDetail(todoId || null);
  const [owners, setOwners] = useState<TodoOwner[]>([]);
  const [bots, setBots] = useState<BotDomain[]>([]);

  useEffect(() => {
    const spaceId = detail.selectedTodo?.spaceId;
    if (!spaceId) {
      setOwners([]);
      return;
    }
    let aborted = false;
    void loadTodoOwners(spaceId)
      .then((members) => {
        if (!aborted) setOwners(members);
      })
      .catch((cause) => {
        if (!aborted) {
          setOwners([]);
          safeReportError(cause, { title: '空间成员加载失败' });
        }
      });
    return () => {
      aborted = true;
    };
  }, [detail.selectedTodo?.spaceId]);

  useEffect(() => {
    const spaceId = detail.selectedTodo?.spaceId;
    if (!spaceId) {
      setBots([]);
      return;
    }
    let aborted = false;
    void loadTodoBots(spaceId)
      .then((inventory) => {
        if (!aborted) setBots(inventory);
      })
      .catch((cause) => {
        if (!aborted) {
          setBots([]);
          safeReportError(cause, { title: 'Bot 目录加载失败' });
        }
      });
    return () => {
      aborted = true;
    };
  }, [detail.selectedTodo?.spaceId]);

  const ownerBotUserIdMap = useMemo(() => {
    const map: Record<string, string> = {};
    bots.forEach((bot) => {
      const ownerId = bot.ownerId?.trim();
      if (!ownerId) return;
      [bot.id, bot.entityId?.trim()].forEach((botId) => {
        if (botId) map[botId.toLowerCase()] = ownerId;
      });
    });
    return map;
  }, [bots]);

  const todo = useMemo(() => {
    const selectedTodo = detail.selectedTodo;
    if (!selectedTodo) return null;
    const ownerName = selectedTodo.ownerName
      || (selectedTodo.ownerId
        ? owners.find((owner) => owner.userId === selectedTodo.ownerId)?.userName
        : undefined);
    return ownerName ? { ...selectedTodo, ownerName } : selectedTodo;
  }, [detail.selectedTodo, owners]);

  useEffect(() => {
    setRejectionMode(false);
    setRejectionMessage('');
    setSelectedTargets([]);
    setRejectionDecisionId(null);
    approvalDecisionId.current = null;
  }, [todoId]);

  useEffect(() => {
    const focus = new URLSearchParams(location.search).get('focus');
    if (focus === 'interaction') setView('interactions');
  }, [location.search]);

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
  const readProgressArtifact = async (
    artifactId: string,
    disposition: 'inline' | 'attachment'
  ): Promise<Blob> => {
    const blob = await detail.readArtifactContent(artifactId, disposition);
    if (disposition === 'attachment') {
      const artifact = detail.artifacts.find((item) => item.artifactId === artifactId);
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download =
        artifact?.kind === 'file'
          ? artifact.content.fileName || artifact.artifactName
          : artifact?.artifactName || artifactId;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    }
    return blob;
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
          <TodoDetailHeader todo={todo} />

          <div className="mx-auto flex w-full max-w-[1200px] flex-col items-start gap-6 px-4 py-6 sm:px-6 lg:flex-row lg:px-10">
            <div className="min-w-0 flex-1 space-y-5">
              <section aria-label="待办概要">
                <p className="m-0 whitespace-pre-wrap text-sm leading-relaxed text-foreground">
                  {todo.description || '暂无描述'}
                </p>
              </section>

              <Card className="overflow-hidden rounded-xl border-border shadow-none">
                <div
                  role="group"
                  aria-label="待办详情视图"
                  className="flex items-center border-b border-divider px-5"
                >
                  <TodoDetailTab active={view === 'progress'} onClick={() => setView('progress')}>
                    进度
                  </TodoDetailTab>
                  <TodoDetailTab active={view === 'interactions'} onClick={() => setView('interactions')}>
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
                        artifacts={detail.artifacts}
                        loading={detail.progressLoading}
                        error={detail.progressError}
                        onRetry={() => void detail.refreshProgress()}
                        onExpandStage={(stageCode) => void detail.refreshProgress(stageCode)}
                        onReadArtifact={readProgressArtifact}
                      />
                      {todo.status === 'pending_action' ? (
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
                      canSend={detail.productInteractionPage?.canSend ?? false}
                      blockingInteractionId={detail.productInteractionPage?.blockingInteractionId}
                      todoStatus={todo.status}
                      loading={detail.productInteractionLoading || detail.mutationLoading}
                      error={detail.productInteractionError}
                      humanName={humanIdentity?.displayName || '我'}
                      botName={todo.templateId ? todo.templateName || todo.templateId : todo.botName || todo.botId}
                      onCancel={detail.productStopInteraction}
                      onRetry={() => void detail.refreshProductInteractions()}
                      onSubmit={detail.productInteract}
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
                      loading={detail.artifactsLoading}
                      error={detail.artifactsError}
                      onRetry={detail.refreshArtifacts}
                      onReadFile={detail.readArtifactContent}
                    />
                  ) : null}
                </div>
              </Card>

              {view === 'interactions' && detail.isProductInteractionRuntime ? (
                <TodoProductInteractionComposer
                  todoId={todoId || ''}
                  canSend={detail.productInteractionPage?.canSend ?? false}
                  todoStatus={todo.status}
                  loading={detail.productInteractionLoading || detail.mutationLoading}
                  onSubmit={detail.productInteract}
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
