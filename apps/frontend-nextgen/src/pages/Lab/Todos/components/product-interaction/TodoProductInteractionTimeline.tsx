import { Button, Card } from '@/components/ui';
import type {
  TodoArtifact,
  TodoProductInteraction,
  TodoProductInteractionTimeline,
} from '@/domain/todos/models';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { InteractionMessage } from './InteractionMessage';
import { TODO_ASSISTANT_NAME } from './interactionConversation';
import { buildProductInteractionSessionViews } from './productInteractionSessions';
import { TodoFilePreviewModal } from '../TodoFilePreviewModal';
import {
  isTodoFileArtifactUnavailable,
  sameTodoFileArtifact,
  type TodoFileArtifact,
} from '../useTodoFilePreview';
import {
  assistantIntro,
  AssistantIntroMessage,
  buildExecutionBlocks,
  buildSessionContent,
  ExecutionSection,
} from './TodoProductInteractionExecution';

const EMPTY_MESSAGE = '该会话还没有可展示的待办进展。';

interface TodoProductInteractionTimelineViewProps {
  timeline: TodoProductInteractionTimeline;
  interactions: TodoProductInteraction[];
  artifacts?: TodoArtifact[];
  onReadArtifact?: (
    artifactId: string,
    disposition: 'inline' | 'attachment',
  ) => Promise<Blob>;
  blockingInteractionId?: string;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  renderReply?: (interaction?: TodoProductInteraction) => ReactNode;
}

export function TodoProductInteractionTimelineView({
  timeline,
  interactions,
  artifacts = [],
  onReadArtifact,
  blockingInteractionId,
  onCancel,
  renderReply,
}: TodoProductInteractionTimelineViewProps) {
  const sessions = useMemo(
    () => buildProductInteractionSessionViews(timeline, interactions),
    [timeline, interactions],
  );
  const sessionViews = useMemo(
    () =>
      sessions.map((session) => {
        const intro = assistantIntro(session);
        const executions = buildExecutionBlocks(session, intro?.eventId);
        return {
          session,
          intro,
          executions,
          content: buildSessionContent(session, executions),
        };
      }),
    [sessions],
  );
  const executionIds = useMemo(
    () =>
      sessionViews.flatMap((view) =>
        view.content.flatMap((block) =>
          block.kind === 'execution' ? [block.execution.id] : [],
        ),
      ),
    [sessionViews],
  );
  const latestExecutionId = executionIds.at(-1);
  const manuallyToggled = useRef(new Set<string>());
  const [expandedExecutions, setExpandedExecutions] = useState<Record<string, boolean>>({});
  const [collapsedAssistantSessions, setCollapsedAssistantSessions] = useState<
    Record<string, boolean>
  >({});
  const [previewArtifact, setPreviewArtifact] = useState<TodoFileArtifact | null>(null);
  const [downloadingArtifactId, setDownloadingArtifactId] = useState<string | null>(null);
  const artifactById = useMemo(
    () => new Map(artifacts.map((artifact) => [artifact.artifactId, artifact])),
    [artifacts],
  );
  const latestPreviewArtifact = previewArtifact ? artifactById.get(previewArtifact.artifactId) : undefined;
  const previewUnavailable =
    previewArtifact !== null &&
    (!latestPreviewArtifact ||
      latestPreviewArtifact.kind !== 'file' ||
      isTodoFileArtifactUnavailable(latestPreviewArtifact));

  useEffect(() => {
    if (!previewArtifact) return;
    const latest = artifactById.get(previewArtifact.artifactId);
    if (!latest || latest.kind !== 'file') return;
    setPreviewArtifact((current) =>
      current && sameTodoFileArtifact(current, latest) ? current : latest,
    );
  }, [artifactById, previewArtifact]);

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
    setExpandedExecutions((current) => {
      let changed = Object.keys(current).length !== executionIds.length;
      const next: Record<string, boolean> = {};

      executionIds.forEach((executionId) => {
        const shouldExpand = manuallyToggled.current.has(executionId)
          ? Boolean(current[executionId])
          : executionId === latestExecutionId;
        next[executionId] = shouldExpand;
        if (current[executionId] !== shouldExpand) changed = true;
      });

      return changed ? next : current;
    });
  }, [executionIds, latestExecutionId]);

  if (!sessions.length) return null;

  return (
    <ol
      className="m-0 list-none space-y-3 p-0"
      aria-label={`${TODO_ASSISTANT_NAME}互动会话`}
    >
      {sessionViews.map(({ session, intro, content }, sessionIndex) => {
        const latestInteraction = session.interactions.at(-1);
        const hasVisibleContent =
          session.speaker === 'todo_assistant' || content.length > 0;
        const sessionContentId = `todo-product-session-${session.sessionId}-content`;
        const isAssistantSession = session.speaker === 'todo_assistant';
        const isSessionExpanded =
          !isAssistantSession || !collapsedAssistantSessions[session.sessionId];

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
                            onCancel={onCancel}
                          />
                        );
                      }

                      const isExpanded =
                        expandedExecutions[block.execution.id] ??
                        block.execution.id === latestExecutionId;
                      return (
                        <ExecutionSection
                          key={block.execution.id}
                          execution={block.execution}
                          artifactById={artifactById}
                          onPreviewFile={setPreviewArtifact}
                          onDownloadFile={(artifact) => void downloadArtifact(artifact)}
                          previewArtifactId={previewArtifact?.artifactId ?? null}
                          busyAction={
                            downloadingArtifactId ? `${downloadingArtifactId}:attachment` : null
                          }
                          expanded={isExpanded}
                          onToggle={() => {
                            manuallyToggled.current.add(block.execution.id);
                            setExpandedExecutions((current) => ({
                              ...current,
                              [block.execution.id]: !isExpanded,
                            }));
                          }}
                        />
                      );
                    })}
                    {!hasVisibleContent ? (
                      <p className="m-0 text-sm text-muted-foreground">{EMPTY_MESSAGE}</p>
                    ) : null}
                    {timeline.errorCode && session.speaker === 'todo_assistant' ? (
                      <p className="m-0 text-xs text-warning">
                        部分运行历史暂不可用，已展示待办本地事实。
                      </p>
                    ) : null}
                    {sessionIndex === sessionViews.length - 1 && renderReply
                      ? renderReply(latestInteraction)
                      : null}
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
          unavailable={previewUnavailable}
          onOpenChange={setPreviewArtifact}
          onDownload={(artifact) => void downloadArtifact(artifact)}
          readArtifact={onReadArtifact}
        />
      ) : null}
    </ol>
  );
}
