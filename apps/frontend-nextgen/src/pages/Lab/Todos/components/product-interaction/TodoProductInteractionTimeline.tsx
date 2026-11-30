import { Card } from '@/components/ui';
import type {
  TodoProductInteraction,
  TodoProductInteractionTimeline,
} from '@/domain/todos/models';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { InteractionMessage } from './InteractionMessage';
import { TODO_ASSISTANT_NAME } from './interactionConversation';
import { buildProductInteractionSessionViews } from './productInteractionSessions';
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
  blockingInteractionId?: string;
  loading: boolean;
  humanName: string;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  renderReply?: (interaction?: TodoProductInteraction) => ReactNode;
}

export function TodoProductInteractionTimelineView({
  timeline,
  interactions,
  blockingInteractionId,
  loading,
  humanName,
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

        return (
          <li key={session.sessionId}>
            <Card className="rounded-xl border-border bg-background p-3 shadow-none">
              <div className="space-y-4">
                {session.speaker === 'todo_assistant' ? (
                  <AssistantIntroMessage event={intro} startedAt={session.startedAt} />
                ) : null}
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
                        loading={loading}
                        humanName={humanName}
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
            </Card>
          </li>
        );
      })}
    </ol>
  );
}
