import { Button, Card } from '@/components/ui';
import type {
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionTimeline,
  TodoStageProgress,
} from '@/domain/todos/models';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { TodoFilePreviewModal } from '../TodoFilePreviewModal';
import type { TodoFileArtifact } from '../useTodoFilePreview';
import { InteractionMessage } from './InteractionMessage';
import {
  assistantIntro,
  AssistantIntroMessage,
  buildSessionContent,
  buildStageExecutionBlocks,
  StageExecutionSection,
} from './TodoProductInteractionExecution';
import { TODO_ASSISTANT_NAME } from './interactionConversation';
import { buildProductInteractionSessionViews } from './productInteractionSessions';

const EMPTY_MESSAGE = '该会话还没有可展示的待办进展。';

interface TodoProductInteractionTimelineViewProps {
  timeline: TodoProductInteractionTimeline;
  interactions: TodoProductInteraction[];
  artifacts?: TodoArtifact[];
  onReadArtifact?: (artifactId: string, disposition: 'inline' | 'attachment') => Promise<Blob>;
  blockingInteractionId?: string;
  canStop?: boolean;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  activeStage?: TodoStageProgress;
  renderActiveStageFooter?: ReactNode;
  renderReply?: (interaction?: TodoProductInteraction) => ReactNode;
}

export function TodoProductInteractionTimelineView({
  timeline,
  interactions,
  artifacts = [],
  onReadArtifact,
  blockingInteractionId,
  canStop = false,
  onCancel,
  activeStage,
  renderActiveStageFooter,
  renderReply,
}: TodoProductInteractionTimelineViewProps) {
  const sessions = useMemo(() => buildProductInteractionSessionViews(timeline, interactions), [timeline, interactions]);
  const sessionViews = useMemo(
    () =>
      sessions.map((session) => {
        const intro = assistantIntro(session);
        const stages = buildStageExecutionBlocks(session, intro?.eventId);
        return {
          session,
          intro,
          stages,
          content: buildSessionContent(session, stages),
        };
      }),
    [sessions],
  );
  const matchedActiveStage = useMemo(() => {
    if (!activeStage) return undefined;
    let matched: { blockId: string; sessionId: string } | undefined;
    sessionViews.forEach((view) => {
      view.content.forEach((block) => {
        if (block.kind !== 'stage') return;
        const codeMatches =
          Boolean(block.stage.stageCode) && block.stage.stageCode?.trim() === activeStage.code.trim();
        const nameMatches = block.stage.stageName.trim() === activeStage.name.trim();
        if (codeMatches || nameMatches) {
          matched = { blockId: block.stage.id, sessionId: view.session.sessionId };
        }
      });
    });
    return matched;
  }, [activeStage, sessionViews]);
  const syntheticActiveStageSessionId = useMemo(() => {
    if (!activeStage || matchedActiveStage) return undefined;
    const stageSession = activeStage.sessionId
      ? sessionViews.find((view) => view.session.sessionId === activeStage.sessionId)
      : undefined;
    return (
      stageSession?.session.sessionId ??
      sessionViews.findLast((view) => view.session.speaker === 'todo_assistant')?.session.sessionId ??
      sessionViews.at(-1)?.session.sessionId
    );
  }, [activeStage, matchedActiveStage, sessionViews]);
  const syntheticActiveStageId =
    activeStage && syntheticActiveStageSessionId
      ? `${syntheticActiveStageSessionId}:stage:active:${activeStage.code}`
      : undefined;
  const activeStageBlockId = matchedActiveStage?.blockId ?? syntheticActiveStageId;
  const activeStageSessionId = matchedActiveStage?.sessionId ?? syntheticActiveStageSessionId;
  const renderedSessionViews = useMemo(
    () =>
      sessionViews.map((view) => {
        if (
          !activeStage ||
          !syntheticActiveStageId ||
          view.session.sessionId !== syntheticActiveStageSessionId
        ) {
          return view;
        }
        return {
          ...view,
          content: [
            ...view.content,
            {
              kind: 'stage' as const,
              stage: {
                id: syntheticActiveStageId,
                stageCode: activeStage.code,
                stageName: activeStage.name,
                events: [],
              },
            },
          ],
        };
      }),
    [activeStage, sessionViews, syntheticActiveStageId, syntheticActiveStageSessionId],
  );
  const stageIds = useMemo(
    () =>
      renderedSessionViews.flatMap((view) =>
        view.content.flatMap((block) => (block.kind === 'stage' ? [block.stage.id] : [])),
      ),
    [renderedSessionViews],
  );
  const latestStageId = stageIds.at(-1);
  const preferredExpandedStageId = activeStageBlockId ?? latestStageId;
  const manuallyToggled = useRef(new Set<string>());
  const [expandedStages, setExpandedStages] = useState<Record<string, boolean>>({});
  const [collapsedAssistantSessions, setCollapsedAssistantSessions] = useState<Record<string, boolean>>({});
  const [previewArtifact, setPreviewArtifact] = useState<TodoFileArtifact | null>(null);
  const [downloadingArtifactId, setDownloadingArtifactId] = useState<string | null>(null);
  const artifactById = useMemo(
    () => new Map(artifacts.map((artifact) => [artifact.artifactId, artifact])),
    [artifacts],
  );

  useEffect(() => {
    if (!activeStageSessionId) return;
    setCollapsedAssistantSessions((current) =>
      current[activeStageSessionId] ? { ...current, [activeStageSessionId]: false } : current,
    );
  }, [activeStageSessionId]);

  const downloadArtifact = async (artifact: TodoFileArtifact) => {
    if (!onReadArtifact) return;
    setDownloadingArtifactId(artifact.artifactId);
    try {
      const blob = await onReadArtifact(artifact.artifactId, 'attachment');
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = artifact.content.fileName || artifact.artifactName;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } finally {
      setDownloadingArtifactId(null);
    }
  };

  useEffect(() => {
    setExpandedStages((current) => {
      let changed = Object.keys(current).length !== stageIds.length;
      const next: Record<string, boolean> = {};

      stageIds.forEach((stageId) => {
        const shouldExpand = manuallyToggled.current.has(stageId)
          ? Boolean(current[stageId])
          : stageId === preferredExpandedStageId;
        next[stageId] = shouldExpand;
        if (current[stageId] !== shouldExpand) changed = true;
      });

      return changed ? next : current;
    });
  }, [preferredExpandedStageId, stageIds]);

  if (!sessions.length) return null;

  return (
    <ol className="m-0 list-none space-y-3 p-0" aria-label={`${TODO_ASSISTANT_NAME}互动会话`}>
      {renderedSessionViews.map(({ session, intro, content }, sessionIndex) => {
        const latestInteraction = session.interactions.at(-1);
        const hasVisibleContent = session.speaker === 'todo_assistant' || content.length > 0;
        const sessionContentId = `todo-product-session-${session.sessionId}-content`;
        const isAssistantSession = session.speaker === 'todo_assistant';
        const isSessionExpanded = !isAssistantSession || !collapsedAssistantSessions[session.sessionId];

        return (
          <li key={session.sessionId}>
            <Card className="rounded-xl border-border bg-background p-3 shadow-none">
              <div className="space-y-4">
                {isAssistantSession ? (
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <AssistantIntroMessage event={intro} startedAt={session.startedAt} />
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="size-7 shrink-0 rounded-md text-muted-foreground"
                      aria-label={`${isSessionExpanded ? '收起' : '展开'}${TODO_ASSISTANT_NAME}会话`}
                      aria-expanded={isSessionExpanded}
                      aria-controls={sessionContentId}
                      onClick={() =>
                        setCollapsedAssistantSessions((current) => ({
                          ...current,
                          [session.sessionId]: isSessionExpanded,
                        }))
                      }
                    >
                      {isSessionExpanded ? (
                        <ChevronDown className="size-4" aria-hidden />
                      ) : (
                        <ChevronRight className="size-4" aria-hidden />
                      )}
                    </Button>
                  </div>
                ) : null}
                {isSessionExpanded ? (
                  <div id={sessionContentId} className="space-y-4">
                    {content.map((block) => {
                      if (block.kind === 'interaction') {
                        return (
                          <InteractionMessage
                            key={`interaction-${block.interaction.interactionId}`}
                            interaction={block.interaction}
                            blocking={
                              block.interaction.kind === 'human_message' &&
                              block.interaction.interactionId === blockingInteractionId
                            }
                            canStop={canStop}
                            onCancel={onCancel}
                          />
                        );
                      }

                      const isExpanded =
                        expandedStages[block.stage.id] ?? block.stage.id === preferredExpandedStageId;
                      return (
                        <StageExecutionSection
                          key={block.stage.id}
                          stage={block.stage}
                          artifactById={artifactById}
                          onPreviewFile={setPreviewArtifact}
                          onDownloadFile={(artifact) => void downloadArtifact(artifact)}
                          previewArtifactId={previewArtifact?.artifactId ?? null}
                          busyAction={downloadingArtifactId ? `${downloadingArtifactId}:attachment` : null}
                          footer={block.stage.id === activeStageBlockId ? renderActiveStageFooter : undefined}
                          expanded={isExpanded}
                          onToggle={() => {
                            manuallyToggled.current.add(block.stage.id);
                            setExpandedStages((current) => ({
                              ...current,
                              [block.stage.id]: !isExpanded,
                            }));
                          }}
                        />
                      );
                    })}
                    {!hasVisibleContent ? <p className="m-0 text-sm text-muted-foreground">{EMPTY_MESSAGE}</p> : null}
                    {timeline.errorCode && session.speaker === 'todo_assistant' ? (
                      <p className="m-0 text-xs text-warning">部分运行历史暂不可用，已展示待办本地事实。</p>
                    ) : null}
                    {sessionIndex === renderedSessionViews.length - 1 && renderReply ? renderReply(latestInteraction) : null}
                  </div>
                ) : null}
              </div>
            </Card>
          </li>
        );
      })}
      {onReadArtifact ? (
        <TodoFilePreviewModal
          artifact={previewArtifact}
          onOpenChange={setPreviewArtifact}
          onDownload={(artifact) => void downloadArtifact(artifact)}
          readArtifact={onReadArtifact}
        />
      ) : null}
    </ol>
  );
}
